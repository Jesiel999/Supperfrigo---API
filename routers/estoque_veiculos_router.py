import logging
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder

from auth.router import get_current_user
from database.mysql_connection import connection_mysql

router = APIRouter()
logger = logging.getLogger(__name__)

_COLUNAS_FILTRO = {
    "situacao": "situacao",
    "disponibilidade": "disponibilidade",
    "modelo": "modelo",
    "ano": "ano_modelo",
    "reservado": "reservado",
    "consignado": "consignado",
}


def _filtros(
    current_user: dict,
    id_empresa: Optional[list[int]],
    sem_empresas: bool,
    busca: Optional[str],
    situacao: Optional[str],
    disponibilidade: Optional[str],
    modelo: Optional[str],
    ano: Optional[int],
    reservado: Optional[bool],
    consignado: Optional[bool],
) -> tuple[str, list]:
    tenant_id = current_user.get("tenant_id")
    if tenant_id is None:
        raise HTTPException(status_code=403, detail="Usuário sem tenant ativo")
    try:
        tenant_id = int(tenant_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=403, detail="Tenant do usuário inválido")

    empresas_do_usuario = current_user.get("empresas")
    permitidas: set[int] = set()
    for empresa in empresas_do_usuario or []:
        try:
            permitidas.add(int(empresa["codigo"]))
        except (KeyError, TypeError, ValueError):
            continue

    # Esta API representa posição atual; veículos fora do estoque são excluídos.
    where = ["tenant_id = %s", "ativo_no_estoque = 1"]
    params: list = [tenant_id]
    escolhidas = set(id_empresa) if id_empresa is not None else None
    if sem_empresas:
        escolhidas = set()
    elif empresas_do_usuario == []:
        # No cadastro do Coruja, uma lista vazia indica acesso sem
        # restrição por empresa dentro de um tenant autorizado.
        tenants = current_user.get("tenants") or []
        permissoes = current_user.get("permissoes") or {}
        pode_visualizar = current_user.get("is_admin") or (
            "visualizar" in permissoes.get("estoque_veiculos", [])
        )
        if not any(tenant.get("id") == tenant_id for tenant in tenants) or not pode_visualizar:
            raise HTTPException(status_code=403, detail="Sem acesso ao estoque de veículos neste tenant")
    elif not permitidas:
        escolhidas = set()
    elif escolhidas is None:
        escolhidas = permitidas
    elif not escolhidas.issubset(permitidas):
        raise HTTPException(status_code=403, detail="Sem acesso a uma ou mais empresas")

    if escolhidas:
        codigos = sorted(escolhidas)
        where.append(f"id_empresa IN ({','.join(['%s'] * len(codigos))})")
        params.extend(codigos)
    elif escolhidas is not None:
        where.append("1 = 0")

    if busca and busca.strip():
        termo = f"%{busca.strip()}%"
        where.append("(CAST(codigo AS CHAR) LIKE %s OR COALESCE(placa, '') LIKE %s "
                     "OR COALESCE(chassi, '') LIKE %s OR COALESCE(modelo, '') LIKE %s)")
        params.extend([termo] * 4)

    for campo, valor in (("situacao", situacao), ("disponibilidade", disponibilidade), ("modelo", modelo), ("ano", ano)):
        if valor is not None and (not isinstance(valor, str) or valor.strip()):
            if campo == "modelo":
                where.append("COALESCE(modelo, '') LIKE %s")
                params.append(f"%{valor.strip()}%")
            else:
                where.append(f"{_COLUNAS_FILTRO[campo]} = %s")
                params.append(valor.strip() if isinstance(valor, str) else valor)

    if reservado is not None:
        where.append("reservado = %s")
        params.append(1 if reservado else 0)
    if consignado is not None:
        where.append("consignado = %s")
        params.append(1 if consignado else 0)

    return " AND ".join(where), params


def _query(sql: str, params: list, fetchall: bool = False):
    conn = cursor = None
    try:
        conn = connection_mysql()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(sql, params)
        return cursor.fetchall() if fetchall else cursor.fetchone()
    except Exception:
        logger.exception("Falha ao consultar estoque de veículos")
        raise HTTPException(status_code=503, detail="Não foi possível consultar o estoque de veículos")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            conn.close()


@router.get("/atual")
def get_estoque_veiculos(
    id_empresa: Optional[list[int]] = Query(None),
    sem_empresas: bool = Query(False),
    busca: Optional[str] = Query(None, max_length=120),
    situacao: Optional[str] = Query(None, max_length=80),
    disponibilidade: Optional[str] = Query(None, max_length=80),
    modelo: Optional[str] = Query(None, max_length=120),
    ano: Optional[int] = Query(None, ge=1900, le=2100),
    reservado: Optional[bool] = Query(None),
    consignado: Optional[bool] = Query(None),
    pagina: int = Query(1, ge=1),
    limite: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    where, params = _filtros(
        current_user, id_empresa, sem_empresas, busca, situacao, disponibilidade, modelo, ano, reservado, consignado
    )
    total_row = _query(f"SELECT COUNT(*) AS total FROM vw_bi_estoque_veiculos WHERE {where}", params) or {}
    total = int(total_row.get("total") or 0)
    rows = _query(
        f"SELECT * FROM vw_bi_estoque_veiculos WHERE {where} "
        "ORDER BY id_empresa, codigo LIMIT %s OFFSET %s",
        [*params, limite, (pagina - 1) * limite],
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
def get_resumo_estoque_veiculos(
    id_empresa: Optional[list[int]] = Query(None),
    sem_empresas: bool = Query(False),
    busca: Optional[str] = Query(None, max_length=120),
    situacao: Optional[str] = Query(None, max_length=80),
    disponibilidade: Optional[str] = Query(None, max_length=80),
    modelo: Optional[str] = Query(None, max_length=120),
    ano: Optional[int] = Query(None, ge=1900, le=2100),
    reservado: Optional[bool] = Query(None),
    consignado: Optional[bool] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    where, params = _filtros(
        current_user, id_empresa, sem_empresas, busca, situacao, disponibilidade, modelo, ano, reservado, consignado
    )
    totais = _query(
        f"""SELECT COUNT(*) AS veiculos,
                   SUM(CASE WHEN ativo_no_estoque = 1 THEN 1 ELSE 0 END) AS ativos,
                   SUM(CASE WHEN reservado = 1 THEN 1 ELSE 0 END) AS reservados,
                   SUM(CASE WHEN consignado = 1 THEN 1 ELSE 0 END) AS consignados,
                   SUM(CASE WHEN custo_total IS NOT NULL THEN custo_total ELSE 0 END) AS custo_total,
                   SUM(CASE WHEN preco_efetivo IS NOT NULL THEN preco_efetivo ELSE 0 END) AS valor_venda_potencial,
                   SUM(CASE WHEN margem_bruta IS NOT NULL THEN margem_bruta ELSE 0 END) AS margem_bruta_potencial,
                   SUM(CASE WHEN ativo_no_estoque = 1 AND dias_estoque IS NOT NULL THEN dias_estoque ELSE 0 END) AS soma_dias_estoque,
                   SUM(CASE WHEN ativo_no_estoque = 1 AND dias_estoque IS NOT NULL THEN 1 ELSE 0 END) AS veiculos_com_permanencia,
                   SUM(CASE WHEN custo_total IS NULL THEN 1 ELSE 0 END) AS sem_custo,
                   SUM(CASE WHEN preco_efetivo IS NULL THEN 1 ELSE 0 END) AS sem_preco,
                   MAX(atualizado_em) AS ultima_atualizacao
            FROM vw_bi_estoque_veiculos WHERE {where}""",
        params,
    ) or {}

    def agrupamento(coluna: str, aliases: str) -> list:
        return _query(
            f"SELECT COALESCE({coluna}, 'Não informado') AS nome, COUNT(*) AS quantidade "
            f"FROM vw_bi_estoque_veiculos WHERE {where} GROUP BY {coluna} ORDER BY quantidade DESC",
            params,
            fetchall=True,
        )

    por_situacao = agrupamento("situacao", "nome")
    por_disponibilidade = agrupamento("disponibilidade", "nome")
    por_empresa = _query(
        f"SELECT id_empresa AS codigo, COALESCE(nome_empresa, CAST(id_empresa AS CHAR)) AS nome, "
        f"COUNT(*) AS quantidade, SUM(CASE WHEN custo_total IS NOT NULL THEN custo_total ELSE 0 END) AS custo "
        f"FROM vw_bi_estoque_veiculos WHERE {where} GROUP BY id_empresa, nome_empresa ORDER BY quantidade DESC",
        params,
        fetchall=True,
    )
    por_permanencia = _query(
        f"SELECT COALESCE(faixa_estoque, 'Sem data') AS nome, COUNT(*) AS quantidade "
        f"FROM vw_bi_estoque_veiculos WHERE {where} AND ativo_no_estoque = 1 "
        "GROUP BY faixa_estoque ORDER BY MIN(dias_estoque)",
        params,
        fetchall=True,
    )

    count = int(totais.get("veiculos") or 0)
    com_permanencia = int(totais.get("veiculos_com_permanencia") or 0)
    return jsonable_encoder({
        "totais": {
            "veiculos": count,
            "ativos": int(totais.get("ativos") or 0),
            "reservados": int(totais.get("reservados") or 0),
            "consignados": int(totais.get("consignados") or 0),
            "custo_total": totais.get("custo_total") or 0,
            "valor_venda_potencial": totais.get("valor_venda_potencial") or 0,
            "margem_bruta_potencial": totais.get("margem_bruta_potencial") or 0,
            "tempo_medio_dias": (float(totais.get("soma_dias_estoque") or 0) / com_permanencia) if com_permanencia else None,
            "sem_custo": int(totais.get("sem_custo") or 0),
            "sem_preco": int(totais.get("sem_preco") or 0),
            "ultima_atualizacao": totais.get("ultima_atualizacao"),
        },
        "por_situacao": por_situacao,
        "por_disponibilidade": por_disponibilidade,
        "por_empresa": por_empresa,
        "por_permanencia": por_permanencia,
    })
