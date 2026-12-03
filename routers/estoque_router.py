import logging
import math
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder

from auth.router import get_current_user
from database.mysql_connection import connection_mysql

router = APIRouter()
logger = logging.getLogger(__name__)

_FROM = """
    FROM slv_estoque_quantidade q
    LEFT JOIN slv_estoque_produto p
      ON p.tenant_id = q.tenant_id
     AND p.codigo_produto = q.codigo_produto
    LEFT JOIN slv_estoque_preco pr
      ON pr.tenant_id = q.tenant_id
     AND pr.codigo_produto = q.codigo_produto
     AND pr.codigo_empresa = q.codigo_empresa
"""

_STATUS_SQL = """
    CASE
      WHEN p.ativo = 0 THEN 'INATIVO'
      WHEN q.qtd_estoque < 0 THEN 'NEGATIVO'
      WHEN q.qtd_estoque = 0 THEN 'SEM_SALDO'
      ELSE 'COM_SALDO'
    END
"""


def _filtros(
    current_user: dict,
    id_empresa: list[int] | None,
    sem_empresas: bool,
    busca: str | None,
    categoria: str | None,
    grupo: str | None,
    status: Literal["COM_SALDO", "SEM_SALDO", "NEGATIVO", "INATIVO"] | None,
) -> tuple[str, list]:
    tenant_id = current_user.get("tenant_id")
    if tenant_id is None:
        raise HTTPException(status_code=403, detail="Usuário sem tenant ativo")

    empresas: set[int] = set()
    for empresa in current_user.get("empresas") or []:
        try:
            empresas.add(int(empresa["codigo"]))
        except (KeyError, TypeError, ValueError):
            continue

    filtros = ["q.tenant_id = %s"]
    params: list = [int(tenant_id)]

    if sem_empresas or not empresas:
        filtros.append("1 = 0")
    elif id_empresa is not None:
        solicitadas = set(id_empresa)
        if not solicitadas.issubset(empresas):
            raise HTTPException(status_code=403, detail="Sem acesso a uma ou mais empresas")
        if not solicitadas:
            filtros.append("1 = 0")
        else:
            codigos = sorted(solicitadas)
            filtros.append(f"q.codigo_empresa IN ({','.join(['%s'] * len(codigos))})")
            params.extend(codigos)
    else:
        codigos = sorted(empresas)
        filtros.append(f"q.codigo_empresa IN ({','.join(['%s'] * len(codigos))})")
        params.extend(codigos)

    if busca:
        termo = f"%{busca.strip()}%"
        filtros.append(
            "(CAST(q.codigo_produto AS CHAR) LIKE %s "
            "OR COALESCE(p.descricao, '') LIKE %s "
            "OR COALESCE(p.referencia, '') LIKE %s "
            "OR COALESCE(p.codigo_ean, '') LIKE %s "
            "OR COALESCE(q.nome_fantasia, q.nome_razao, q.apelido, '') LIKE %s)"
        )
        params.extend([termo] * 5)

    if categoria:
        filtros.append("COALESCE(p.descricao_categoria, '') LIKE %s")
        params.append(f"%{categoria.strip()}%")

    if grupo:
        filtros.append("COALESCE(p.descricao_grupo, '') LIKE %s")
        params.append(f"%{grupo.strip()}%")

    if status:
        filtros.append(f"({_STATUS_SQL}) = %s")
        params.append(status)

    return " AND ".join(filtros), params


def _executar(sql: str, params: list, *, fetchall: bool = False):
    conn = None
    cursor = None
    try:
        conn = connection_mysql()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(sql, params)
        return cursor.fetchall() if fetchall else cursor.fetchone()
    except Exception:
        logger.exception("Falha ao consultar posição de estoque")
        raise HTTPException(status_code=503, detail="Não foi possível consultar o estoque")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            conn.close()


@router.get("/atual")
def get_estoque(
    id_empresa: list[int] | None = Query(default=None),
    sem_empresas: bool = Query(default=False),
    busca: str | None = Query(default=None, max_length=120),
    categoria: str | None = Query(default=None, max_length=100),
    grupo: str | None = Query(default=None, max_length=100),
    status: Literal["COM_SALDO", "SEM_SALDO", "NEGATIVO", "INATIVO"] | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    limite: int = Query(default=50, ge=1, le=200),
    ordenar: Literal["codigo_produto", "descricao", "qtd_estoque", "valor_custo", "empresa_nome"] = Query(default="descricao"),
    direcao: Literal["asc", "desc"] = Query(default="asc"),
    current_user: dict = Depends(get_current_user),
):
    where, params = _filtros(current_user, id_empresa, sem_empresas, busca, categoria, grupo, status)
    total_row = _executar(f"SELECT COUNT(*) AS total {_FROM} WHERE {where}", params) or {"total": 0}
    total = int(total_row["total"])

    ordem_sql = {
        "codigo_produto": "q.codigo_produto",
        "descricao": "p.descricao",
        "qtd_estoque": "q.qtd_estoque",
        "valor_custo": "(q.qtd_estoque * COALESCE(pr.custo_medio, 0))",
        "empresa_nome": "COALESCE(q.nome_fantasia, q.nome_razao, q.apelido)",
    }[ordenar]
    offset = (pagina - 1) * limite
    rows = _executar(
        f"""
        SELECT q.tenant_id,
               q.codigo_empresa AS id_empresa,
               COALESCE(q.nome_fantasia, q.nome_razao, q.apelido, CAST(q.codigo_empresa AS CHAR)) AS empresa_nome,
               q.codigo_produto,
               p.descricao AS produto_descricao,
               p.descricao_categoria AS categoria,
               p.descricao_grupo AS grupo,
               p.referencia,
               p.sigla_unidade_medida,
               q.qtd_estoque,
               q.qtd_aplicadas,
               q.qtd_reservada,
               q.qtd_transito,
               q.qtd_pedido,
               q.qtd_bo,
               pr.custo_medio,
               pr.venda_varejo,
               q.qtd_estoque * COALESCE(pr.custo_medio, 0) AS valor_estoque_custo,
               q.qtd_estoque * COALESCE(pr.venda_varejo, 0) AS valor_estoque_venda,
               CASE WHEN q.qtd_estoque > 0 THEN 1 ELSE 0 END AS possui_saldo,
               ({_STATUS_SQL}) AS status_estoque,
               q.atualizado_em AS ultima_atualizacao,
               q.atualizado_em AS data_processamento
        {_FROM}
        WHERE {where}
        ORDER BY {ordem_sql} {direcao.upper()}, q.codigo_empresa, q.codigo_produto
        LIMIT %s OFFSET %s
        """,
        [*params, limite, offset],
        fetchall=True,
    )
    return jsonable_encoder({
        "total": total,
        "pagina": pagina,
        "limite": limite,
        "paginas": max(1, math.ceil(total / limite)),
        "data": rows,
    })


@router.get("/resumo")
def get_resumo_estoque(
    id_empresa: list[int] | None = Query(default=None),
    sem_empresas: bool = Query(default=False),
    busca: str | None = Query(default=None, max_length=120),
    categoria: str | None = Query(default=None, max_length=100),
    grupo: str | None = Query(default=None, max_length=100),
    status: Literal["COM_SALDO", "SEM_SALDO", "NEGATIVO", "INATIVO"] | None = Query(default=None),
    current_user: dict = Depends(get_current_user),
):
    where, params = _filtros(current_user, id_empresa, sem_empresas, busca, categoria, grupo, status)
    totais = _executar(
        f"""
        SELECT COALESCE(SUM(q.qtd_estoque), 0) AS quantidade_total,
               COUNT(DISTINCT q.codigo_produto) AS produtos,
               COALESCE(SUM(q.qtd_estoque * COALESCE(pr.custo_medio, 0)), 0) AS valor_custo,
               COALESCE(SUM(q.qtd_estoque * COALESCE(pr.venda_varejo, 0)), 0) AS valor_venda,
               SUM(CASE WHEN q.qtd_estoque > 0 THEN 1 ELSE 0 END) AS produtos_com_saldo,
               SUM(CASE WHEN q.qtd_estoque = 0 THEN 1 ELSE 0 END) AS itens_sem_saldo,
               SUM(CASE WHEN q.qtd_estoque < 0 THEN 1 ELSE 0 END) AS itens_saldo_negativo,
               SUM(CASE WHEN pr.custo_medio IS NULL THEN 1 ELSE 0 END) AS itens_sem_custo,
               SUM(CASE WHEN pr.venda_varejo IS NULL THEN 1 ELSE 0 END) AS itens_sem_preco_venda,
               MAX(q.atualizado_em) AS ultima_atualizacao
        {_FROM}
        WHERE {where}
        """,
        params,
    ) or {}
    por_empresa = _executar(
        f"""
        SELECT q.codigo_empresa AS codigo,
               COALESCE(q.nome_fantasia, q.nome_razao, q.apelido, CAST(q.codigo_empresa AS CHAR)) AS nome,
               COALESCE(SUM(q.qtd_estoque * COALESCE(pr.custo_medio, 0)), 0) AS valor
        {_FROM}
        WHERE {where}
        GROUP BY q.codigo_empresa, q.nome_fantasia, q.nome_razao, q.apelido
        ORDER BY valor DESC
        """,
        params,
        fetchall=True,
    )
    por_grupo = _executar(
        f"""
        SELECT COALESCE(p.descricao_grupo, 'Sem grupo') AS nome,
               COALESCE(SUM(q.qtd_estoque * COALESCE(pr.custo_medio, 0)), 0) AS valor
        {_FROM}
        WHERE {where}
        GROUP BY p.descricao_grupo
        ORDER BY valor DESC
        """,
        params,
        fetchall=True,
    )
    maiores_produtos = _executar(
        f"""
        SELECT CONCAT(q.codigo_produto, ' - ', COALESCE(p.descricao, 'Sem descrição')) AS nome,
               COALESCE(SUM(q.qtd_estoque * COALESCE(pr.custo_medio, 0)), 0) AS valor
        {_FROM}
        WHERE {where}
        GROUP BY q.codigo_produto, p.descricao
        ORDER BY valor DESC
        LIMIT 10
        """,
        params,
        fetchall=True,
    )
    return jsonable_encoder({
        "totais": {
            "quantidade_total": float(totais.get("quantidade_total") or 0),
            "produtos": int(totais.get("produtos") or 0),
            "valor_custo": float(totais.get("valor_custo") or 0),
            "valor_venda": float(totais.get("valor_venda") or 0),
            "produtos_com_saldo": int(totais.get("produtos_com_saldo") or 0),
            "itens_sem_saldo": int(totais.get("itens_sem_saldo") or 0),
            "itens_saldo_negativo": int(totais.get("itens_saldo_negativo") or 0),
            "itens_sem_custo": int(totais.get("itens_sem_custo") or 0),
            "itens_sem_preco_venda": int(totais.get("itens_sem_preco_venda") or 0),
            "ultima_atualizacao": totais.get("ultima_atualizacao"),
        },
        "por_empresa": por_empresa,
        "por_grupo": por_grupo,
        "maiores_produtos": maiores_produtos,
    })
