import base64
from pathlib import Path
from tempfile import NamedTemporaryFile
from fastapi import Body, File, Form, UploadFile, APIRouter, Depends, HTTPException, Query, Request
import os
from decimal import Decimal
from datetime import date, datetime, timezone
import logging

from fastapi.responses import Response, StreamingResponse
from fastapi.routing import APIRoute
import io
import uuid
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo
from mysql.connector import Error, errorcode

from auth.planejamento import current_user, require_scope
from database.planejamento import cursor
from routers.coruja.planejamento_gerencial import (
    FUSO_PLANEJAMENTO, calcular_serie, limite_utc, periodos_meta, registrar_avanco, registrar_avanco_objetivo,
)
from routers.schemas.planejamento import (ActionActualUpdate, ActionCreate, ActionExtension, GoalCreate, KpiCreate, KpiMeasurement,
                         GoalQuarterUpdate, GoalTargetLink, PlanCreate, RetrospectiveCreate, RetrospectiveUpdate, SwotCreate, TargetActual,
                         TargetCreate, TargetMonthActual, TaskCreate, TaskUpdate)
logger = logging.getLogger(__name__)


class PlanningRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except Error as error:
                if error.errno == errorcode.ER_NO_SUCH_TABLE and "pln_objetivo_kpi_avanco" in error.msg:
                    detail = "O banco do Planejamento precisa da migração 013_historico_objetivos_kpis.sql."
                elif error.errno == errorcode.ER_NO_SUCH_TABLE and any(
                    tabela in error.msg for tabela in ("pln_meta_mes_realizado", "pln_acao_avanco")
                ):
                    detail = "O banco do Planejamento precisa da migração 012_metas_e_historico_gerencial.sql."
                elif error.errno == errorcode.ER_NO_SUCH_TABLE and "pln_retrospectiva_confirmacao" in error.msg:
                    detail = "O banco do Planejamento precisa da migração 011_confirmacao_retrospectiva.sql."
                elif error.errno == errorcode.ER_NO_SUCH_TABLE and "pln_escopo_responsavel" in error.msg:
                    detail = "O banco configurado para o Planejamento precisa da migração 009_estrutura_planejamento.sql."
                elif error.errno == errorcode.ER_NO_SUCH_TABLE and "pln_" in error.msg:
                    detail = "As tabelas do Planejamento estão incompletas no banco configurado. Confira as migrações do módulo."
                elif error.errno in (errorcode.CR_CONN_HOST_ERROR, errorcode.CR_SERVER_GONE_ERROR, errorcode.CR_SERVER_LOST):
                    detail = "A API não conseguiu acessar o banco configurado para o Planejamento."
                else:
                    raise
                logger.exception("Falha no banco do Planejamento em %s", request.url.path)
                raise HTTPException(503, detail=detail) from error

        return handle


router = APIRouter()


def _recalculate_goal(cur, goal_id: int) -> None:
    cur.execute(
        """UPDATE pln_objetivo o
              SET progresso_pct=(SELECT COALESCE(AVG(k.progresso_pct),0)
                                   FROM pln_kpi k WHERE k.objetivo_id=o.objetivo_id)
            WHERE o.objetivo_id=%s""",
        (goal_id,),
    )
    cur.execute("""UPDATE pln_objetivo_trimestre q JOIN pln_objetivo o USING(objetivo_id)
                      JOIN pln_planejamento p USING(planejamento_id)
                    SET q.progresso_pct=o.progresso_pct
                  WHERE o.objetivo_id=%s AND p.ano=YEAR(CURDATE()) AND q.trimestre=QUARTER(CURDATE())""", (goal_id,))
    cur.execute("""UPDATE pln_meta_trimestre mt
                      SET mt.progresso_objetivos_pct=COALESCE((
                        SELECT SUM(q.progresso_pct*om.peso_contribuicao)/NULLIF(SUM(om.peso_contribuicao),0)
                          FROM pln_objetivo_meta om JOIN pln_objetivo_trimestre q
                            ON q.objetivo_id=om.objetivo_id AND q.trimestre=mt.trimestre
                         WHERE om.meta_id=mt.meta_id),mt.progresso_objetivos_pct)
                    WHERE EXISTS (SELECT 1 FROM pln_objetivo_meta om WHERE om.meta_id=mt.meta_id
                      AND om.objetivo_id=%s)""", (goal_id,))
    registrar_avanco_objetivo(cur, goal_id)

def scope_access(user):
    if user["is_admin"] or user.get("is_diretor") or user.get("is_gestao_geral"):
        return (
            "acessiveis AS (SELECT escopo_id, 1 AS pode_editar FROM pln_escopo WHERE tenant_id=%s AND ativo=1)",
            (user["tenant_id"],),
        )
    return (
        """heranca AS (
               SELECT e.escopo_id, u.pode_editar FROM pln_escopo e
                 JOIN pln_usuario_escopo u USING (escopo_id)
                WHERE u.usuario_id=%s AND e.tenant_id=%s AND e.ativo=1
                UNION DISTINCT
               SELECT f.escopo_id, h.pode_editar FROM pln_escopo f
                 JOIN heranca h ON h.escopo_id=f.pai_escopo_id
                WHERE f.tenant_id=%s AND f.ativo=1
           ), acessiveis AS (
               SELECT escopo_id, MAX(pode_editar) AS pode_editar FROM heranca GROUP BY escopo_id
           )""",
        (user["id"], user["tenant_id"], user["tenant_id"]),
    )

@router.get("/scopes")
def list_scopes(user: dict = Depends(current_user)):
    access, params = scope_access(user)
    with cursor() as (_, cur):
        cur.execute("WITH RECURSIVE " + access + """
            SELECT e.escopo_id,e.pai_escopo_id,e.tipo,e.nome,a.pode_editar,r.responsavel_nome
              FROM acessiveis a JOIN pln_escopo e USING (escopo_id)
              LEFT JOIN pln_escopo_responsavel r USING (escopo_id)
             ORDER BY e.tipo,e.nome,r.responsavel_nome""", params)
        scopes = {}
        for row in cur.fetchall():
            name = row.pop("responsavel_nome")
            scope = scopes.setdefault(row["escopo_id"], {**row, "responsaveis": []})
            if name:
                scope["responsaveis"].append(name)
        return list(scopes.values())


PLAN_TOTALS = """
    arvore AS (
        SELECT escopo_id AS raiz, escopo_id AS unidade FROM acessiveis
        UNION ALL
        SELECT a.raiz, f.escopo_id FROM arvore a
          JOIN pln_escopo f ON f.pai_escopo_id=a.unidade
          JOIN acessiveis v ON v.escopo_id=f.escopo_id
    ), totais AS (
        SELECT p.escopo_id,p.ano,COUNT(o.objetivo_id) AS objetivos,
               COALESCE(SUM(o.progresso_pct),0) AS soma_progresso
          FROM pln_planejamento p JOIN acessiveis v USING (escopo_id)
          LEFT JOIN pln_objetivo o USING (planejamento_id)
         GROUP BY p.escopo_id,p.ano
    ), consolidados AS (
        SELECT a.raiz,t.ano,SUM(t.objetivos) AS objetivos,SUM(t.soma_progresso) AS soma_progresso
          FROM arvore a JOIN totais t ON t.escopo_id=a.unidade
         GROUP BY a.raiz,t.ano
    )
"""

PLAN_SUMMARY = """
    SELECT p.*,e.nome AS escopo_nome,c.objetivos,t.objetivos AS objetivos_proprios,
           t.soma_progresso AS soma_propria,
           COALESCE(c.soma_progresso / NULLIF(c.objetivos,0),0) AS progresso_pct
      FROM pln_planejamento p JOIN pln_escopo e USING (escopo_id)
      JOIN consolidados c ON c.raiz=p.escopo_id AND c.ano=p.ano
      JOIN totais t ON t.escopo_id=p.escopo_id AND t.ano=p.ano
"""

STORAGE = Path(os.getenv("CORUJA_PLANEJAMENTO_STORAGE") or Path(__file__).resolve().parents[2] / "storage" / "planejamento")
COVERS = STORAGE / "covers"
ATTACHMENTS = STORAGE / "attachments"
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
ALLOWED_ATTACHMENT_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf", "text/plain", "text/csv",
    "application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint", "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "video/mp4", "video/webm", "video/quicktime",
}


def cover_path(tenant_id, plan_id):
    return COVERS / str(int(tenant_id)) / f"{int(plan_id)}.jpg"


def attach_cover(plan, tenant_id):
    path = cover_path(tenant_id, plan["planejamento_id"])
    try:
        plan["capa"] = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    except FileNotFoundError:
        plan["capa"] = None


@router.put("/plans/{plan_id}/cover")
def save_cover(plan_id: int, data: bytes = Body(media_type="image/jpeg"), user: dict = Depends(current_user)):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    if not (4 < len(data) <= 300_000 and data.startswith(bytes.fromhex("ffd8ff")) and data.endswith(bytes.fromhex("ffd9"))):
        raise HTTPException(status_code=422, detail="Selecione uma imagem de capa válida.")
    path = cover_path(user["tenant_id"], plan_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    os.replace(tmp.name, path)
    return {"salvo": True}


@router.get("/plans")
def list_plans(ano: int | None = Query(default=None, ge=2000, le=2200), user: dict = Depends(current_user)):
    access, params = scope_access(user)
    year_filter = " AND p.ano=%s" if ano is not None else ""
    with cursor() as (_, cur):
        cur.execute(
            "WITH RECURSIVE " + access + "," + PLAN_TOTALS + PLAN_SUMMARY
            + " WHERE p.tenant_id=%s" + year_filter + " ORDER BY p.ano DESC,e.nome",
            (*params, user["tenant_id"], *((ano,) if ano is not None else ())),
        )
        plans = cur.fetchall()
        for plan in plans:
            attach_cover(plan, user["tenant_id"])
        return plans


@router.get("/management")
def management(
    ano: int = Query(ge=2000, le=2200),
    granularidade: Literal["dia", "semana", "mes", "trimestre", "ano"] = "mes",
    trimestre: int | None = Query(default=None, ge=1, le=4),
    empresa_id: int | None = None,
    escopo_id: int | None = None,
    responsavel: str | None = None,
    agrupar: Literal["empresa", "unidade", "area", "responsavel"] = "empresa",
    user: dict = Depends(current_user),
):
    inicio = date(ano, 1 if trimestre is None else trimestre * 3 - 2, 1)
    finais = {1: date(ano, 3, 31), 2: date(ano, 6, 30), 3: date(ano, 9, 30), 4: date(ano, 12, 31)}
    fim = min(finais[trimestre or 4], planning_date())
    acesso, parametros = scope_access(user)
    with cursor() as (_, cur):
        cur.execute(
            "WITH RECURSIVE " + acesso + """
            SELECT h.acao_id,h.responsavel,h.progresso_pct,h.removida,h.registrado_em,
                   e.escopo_id, CASE WHEN e.tipo='empresa' THEN e.escopo_id ELSE c.escopo_id END AS empresa_id,
                   CASE WHEN e.tipo='empresa' THEN e.nome ELSE c.nome END AS empresa,
                   CASE WHEN e.tipo='filial' AND (c.nome IS NULL OR LOWER(c.nome)<>'corporativo') THEN e.nome END AS unidade,
                   CASE WHEN (e.tipo='filial' AND LOWER(c.nome)='corporativo') OR e.tipo='corporativo' THEN e.nome END AS area
              FROM pln_acao_avanco h JOIN pln_planejamento p USING (planejamento_id)
              JOIN acessiveis a ON a.escopo_id=p.escopo_id JOIN pln_escopo e ON e.escopo_id=p.escopo_id
              LEFT JOIN pln_escopo c ON c.escopo_id=e.pai_escopo_id AND c.tipo='empresa'
             WHERE p.tenant_id=%s AND p.ano=%s AND h.registrado_em<%s
             ORDER BY h.registrado_em,h.evento_id
            """,
            (*parametros, user["tenant_id"], ano, limite_utc(fim)),
        )
        eventos = cur.fetchall()

    filtros = {campo: valor for campo, valor in {
        "empresa_id": empresa_id, "escopo_id": escopo_id, "responsavel": responsavel,
    }.items() if valor is not None}
    serie, grupos = calcular_serie(eventos, inicio, fim, granularidade, filtros, agrupar)
    responsaveis = sorted({evento["responsavel"] for evento in eventos if all(
        evento.get(campo) == valor for campo, valor in filtros.items() if campo != "responsavel"
    )})
    return {"serie": serie, "grupos": grupos, "responsaveis": responsaveis}


@router.post("/plans", status_code=201)
def create_plan(data: PlanCreate, user: dict = Depends(current_user)):
    require_scope(user, data.escopo_id, write=True)
    try:
        with cursor() as (conn, cur):
            cur.execute(
                "INSERT INTO pln_planejamento (tenant_id,escopo_id,ano,titulo,criado_por) VALUES (%s,%s,%s,%s,%s)",
                (user["tenant_id"], data.escopo_id, data.ano, data.titulo.strip(), user["id"]),
            )
            plan_id = cur.lastrowid
            conn.commit()
            return {"planejamento_id": plan_id, "ano": data.ano, "titulo": data.titulo, "status": "rascunho"}
    except Exception as exc:
        if getattr(exc, "errno", None) == 1062:
            raise HTTPException(status_code=409, detail="Já existe planejamento para este escopo e ano")
        raise


def get_plan_scope(plan_id: int, tenant_id: int):
    with cursor() as (_, cur):
        cur.execute("SELECT planejamento_id, escopo_id FROM pln_planejamento WHERE planejamento_id=%s AND tenant_id=%s", (plan_id, tenant_id))
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Planejamento não encontrado")
    return row


@router.get("/plans/{plan_id}")
def plan_detail(plan_id: int, user: dict = Depends(current_user)):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"])
    access, params = scope_access(user)
    with cursor() as (_, cur):
        cur.execute(
            "WITH RECURSIVE " + access + "," + PLAN_TOTALS + PLAN_SUMMARY + " WHERE p.planejamento_id=%s",
            (*params, plan_id),
        )
        result = cur.fetchone()
        if not result:
            raise HTTPException(404, "Planejamento não encontrado")
        result["data_referencia"] = planning_date()
        cur.execute("SELECT * FROM pln_meta WHERE planejamento_id=%s ORDER BY meta_id", (plan_id,))
        result["metas"] = cur.fetchall()
        for target in result["metas"]:
            cur.execute("SELECT trimestre,valor_meta,valor_realizado,progresso_pct,progresso_objetivos_pct FROM pln_meta_trimestre WHERE meta_id=%s ORDER BY trimestre", (target["meta_id"],))
            target["trimestres"] = cur.fetchall()
            if target["tipo"] == "receita":
                cur.execute(
                    """SELECT ((mes - 1) DIV 3) + 1 AS trimestre, SUM(valor_realizado) AS realizado
                       FROM pln_meta_mes_realizado WHERE meta_id=%s GROUP BY trimestre""",
                    (target["meta_id"],),
                )
                por_trimestre = {r["trimestre"]: r["realizado"] for r in cur.fetchall()}
                for trimestre in target["trimestres"]:
                    if trimestre["trimestre"] in por_trimestre:
                        realizado = por_trimestre[trimestre["trimestre"]]
                        meta = trimestre["valor_meta"]
                        trimestre["valor_realizado"] = realizado
                        trimestre["progresso_pct"] = min(100, max(0, realizado * 100 / meta)) if meta else 0
        cur.execute("SELECT * FROM pln_swot WHERE planejamento_id=%s ORDER BY quadrante,swot_id", (plan_id,))
        result["swot"] = cur.fetchall()
        cur.execute("SELECT * FROM pln_retrospectiva WHERE planejamento_id=%s ORDER BY retrospectiva_id", (plan_id,))
        result["retrospectiva"] = cur.fetchall()
        cur.execute("SELECT 1 FROM pln_retrospectiva_confirmacao WHERE planejamento_id=%s", (plan_id,))
        result["retrospectiva_confirmada"] = cur.fetchone() is not None
        cur.execute("SELECT objetivo_id,planejamento_id,nome,descricao,peso,progresso_pct,status,criado_em AS criado_at,atualizado_em AS updated_at,criado_por FROM pln_objetivo WHERE planejamento_id=%s ORDER BY objetivo_id", (plan_id,))
        result["objetivos"] = cur.fetchall()
        for goal in result["objetivos"]:
            cur.execute("SELECT kpi_id,nome,unidade,valor_meta,valor_atual,progresso_pct,periodicidade,direcao,origem_progresso FROM pln_kpi WHERE objetivo_id=%s ORDER BY kpi_id", (goal["objetivo_id"],))
            goal["kpis"] = cur.fetchall()
            cur.execute("SELECT acao_id,kpi_id,o_que,por_que,onde,quando_inicio,quando_fim,responsavel_texto,como,status,progresso_pct,custo_previsto,custo_realizado,despesa_prevista,despesa_realizada FROM pln_acao_5w2h WHERE objetivo_id=%s", (goal["objetivo_id"],))
            goal["acoes"] = cur.fetchall()
            for action in goal["acoes"]:
                cur.execute("SELECT tarefa_id,nome,status,progresso_pct,vencimento FROM pln_tarefa WHERE acao_id=%s ORDER BY ordem", (action["acao_id"],))
                action["tarefas"] = cur.fetchall()
    attach_cover(result, user["tenant_id"])
    return result


@router.post("/plans/{plan_id}/goals", status_code=201)
def add_goal(plan_id: int, data: GoalCreate, user: dict = Depends(current_user)):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    with cursor() as (conn, cur):
        cur.execute("INSERT INTO pln_objetivo (planejamento_id,nome,descricao,peso,criado_por) VALUES (%s,%s,%s,%s,%s)", (plan_id, data.nome.strip(), data.descricao, data.peso, user["id"]))
        goal_id = cur.lastrowid
        registrar_avanco_objetivo(cur, goal_id)
        conn.commit()
    return {"objetivo_id": goal_id, "nome": data.nome, "progresso_pct": 0, "status": "planejado"}


@router.post("/plans/{plan_id}/targets", status_code=201)
def add_target(plan_id: int, data: TargetCreate, user: dict = Depends(current_user)):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    if data.tipo == "receita" and sum(data.trimestres) != data.valor_anual:
        raise HTTPException(422, "A soma das quatro metas trimestrais deve ser igual à meta anual.")
    with cursor() as (conn, cur):
        cur.execute("INSERT INTO pln_meta (planejamento_id,nome,tipo,unidade,valor_anual,criado_por) VALUES (%s,%s,%s,%s,%s,%s)", (plan_id,data.nome,data.tipo,data.unidade,data.valor_anual,user["id"]))
        target_id = cur.lastrowid
        for quarter, value in enumerate(data.trimestres, start=1):
            cur.execute("INSERT INTO pln_meta_trimestre (meta_id,trimestre,valor_meta,criado_por) VALUES (%s,%s,%s,%s)", (target_id,quarter,value,user["id"]))
        conn.commit()
    return {"meta_id": target_id, "nome": data.nome}


def meta_do_usuario(cur, target_id, user, *, editar=False):
    consulta = """SELECT m.meta_id,m.tipo,m.valor_anual,p.ano,p.escopo_id FROM pln_meta m
                    JOIN pln_planejamento p USING (planejamento_id)
                   WHERE m.meta_id=%s AND p.tenant_id=%s"""
    cur.execute(consulta + (" FOR UPDATE" if editar else ""), (target_id, user["tenant_id"]))
    meta = cur.fetchone()
    if not meta:
        raise HTTPException(404, "Meta não encontrada")
    require_scope(user, meta["escopo_id"], write=editar)
    return meta


@router.get("/targets/{target_id}/periods")
def target_periods(
    target_id: int, granularidade: Literal["semana", "mes", "trimestre", "ano"] = "mes",
    user: dict = Depends(current_user),
):
    with cursor() as (_, cur):
        meta = meta_do_usuario(cur, target_id, user)
        cur.execute("SELECT trimestre,valor_meta,valor_realizado FROM pln_meta_trimestre WHERE meta_id=%s", (target_id,))
        trimestres = cur.fetchall()
        cur.execute("SELECT mes,valor_realizado FROM pln_meta_mes_realizado WHERE meta_id=%s", (target_id,))
        realizados = {r["mes"]: r["valor_realizado"] for r in cur.fetchall()}
    return periodos_meta(meta["ano"], meta["valor_anual"], trimestres, realizados, granularidade)


@router.put("/targets/{target_id}/months/{mes}")
def save_month_actual(target_id: int, mes: int, data: TargetMonthActual, user: dict = Depends(current_user)):
    if not 1 <= mes <= 12:
        raise HTTPException(422, "Informe um mês de 1 a 12")
    with cursor() as (conn, cur):
        meta = meta_do_usuario(cur, target_id, user, editar=True)
        if meta["tipo"] != "receita":
            raise HTTPException(422, "O fechamento mensal é destinado a metas de faturamento.")
        trimestre = (mes - 1) // 3 + 1
        cur.execute(
            """SELECT 1 FROM pln_meta_trimestre q WHERE q.meta_id=%s AND q.trimestre=%s
                 AND q.valor_realizado IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM pln_meta_mes_realizado m WHERE m.meta_id=q.meta_id
                     AND m.mes BETWEEN q.trimestre * 3 - 2 AND q.trimestre * 3
                 )""", (target_id, trimestre),
        )
        if cur.fetchone() and not data.substituir_trimestre_anterior:
            raise HTTPException(409, "Confirme a substituição do realizado trimestral pelo fechamento mensal.")
        cur.execute(
            """INSERT INTO pln_meta_mes_realizado (meta_id,mes,valor_realizado,registrado_por)
               VALUES (%s,%s,%s,%s) ON DUPLICATE KEY UPDATE
               valor_realizado=VALUES(valor_realizado),registrado_por=VALUES(registrado_por)""",
            (target_id, mes, data.valor_realizado, user["id"]),
        )
        conn.commit()
    return {"meta_id": target_id, "mes": mes, "valor_realizado": data.valor_realizado}


@router.patch("/targets/{target_id}/quarters/{quarter}")
def update_target_actual(target_id: int, quarter: int, data: TargetActual, user: dict = Depends(current_user)):
    if not 1 <= quarter <= 4:
        raise HTTPException(422, "Trimestre deve ser de 1 a 4")
    with cursor() as (conn, cur):
        meta = meta_do_usuario(cur, target_id, user, editar=True)
        if meta["tipo"] == "receita":
            cur.execute("SELECT 1 FROM pln_meta_mes_realizado WHERE meta_id=%s AND mes BETWEEN %s AND %s LIMIT 1",
                        (target_id, quarter * 3 - 2, quarter * 3))
            if cur.fetchone() is not None:
                raise HTTPException(409, "Este trimestre é consolidado pelos fechamentos mensais.")
        cur.execute("SELECT valor_meta FROM pln_meta_trimestre WHERE meta_id=%s AND trimestre=%s", (target_id, quarter))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "Meta trimestral não encontrada")
        ratio = data.valor_realizado * 100 / row["valor_meta"] if row["valor_meta"] else Decimal(0)
        progress = min(100, max(0, float(ratio)))
        cur.execute("UPDATE pln_meta_trimestre SET valor_realizado=%s,progresso_pct=%s WHERE meta_id=%s AND trimestre=%s",(data.valor_realizado,progress,target_id,quarter))
        conn.commit()
    return {"meta_id":target_id,"trimestre":quarter,"progresso_pct":progress}


@router.put("/goals/{goal_id}/quarters/{quarter}")
def update_goal_quarter(goal_id: int, quarter: int, data: GoalQuarterUpdate, user: dict = Depends(current_user)):
    if quarter not in range(1,5): raise HTTPException(status_code=422,detail="Trimestre deve ser de 1 a 4")
    with cursor() as (_,cur):
        cur.execute("SELECT p.escopo_id FROM pln_objetivo o JOIN pln_planejamento p USING(planejamento_id) WHERE o.objetivo_id=%s AND p.tenant_id=%s",(goal_id,user["tenant_id"]))
        row=cur.fetchone()
    if not row: raise HTTPException(status_code=404,detail="Objetivo não encontrado")
    require_scope(user,row["escopo_id"],write=True)
    with cursor() as (conn,cur):
        cur.execute("INSERT INTO pln_objetivo_trimestre (objetivo_id,trimestre,descricao_entrega,progresso_pct,criado_por) VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE descricao_entrega=VALUES(descricao_entrega),progresso_pct=VALUES(progresso_pct)",(goal_id,quarter,data.descricao_entrega,data.progresso_pct,user["id"]))
        cur.execute("""UPDATE pln_meta_trimestre mt SET progresso_objetivos_pct=COALESCE((
                          SELECT SUM(q.progresso_pct*om.peso_contribuicao)/NULLIF(SUM(om.peso_contribuicao),0)
                            FROM pln_objetivo_meta om JOIN pln_objetivo_trimestre q
                              ON q.objetivo_id=om.objetivo_id AND q.trimestre=mt.trimestre
                           WHERE om.meta_id=mt.meta_id),0)
                        WHERE mt.trimestre=%s AND EXISTS (SELECT 1 FROM pln_objetivo_meta om WHERE om.meta_id=mt.meta_id AND om.objetivo_id=%s)""",(quarter,goal_id))
        conn.commit()
    return {"objetivo_id":goal_id,"trimestre":quarter,"progresso_pct":data.progresso_pct}


@router.put("/goals/{goal_id}/targets/{target_id}")
def link_goal_target(goal_id: int, target_id: int, data: GoalTargetLink, user: dict = Depends(current_user)):
    with cursor() as (_,cur):
        cur.execute("""SELECT p.escopo_id,p.planejamento_id FROM pln_objetivo o JOIN pln_planejamento p USING(planejamento_id)
                        WHERE o.objetivo_id=%s AND p.tenant_id=%s""",(goal_id,user["tenant_id"]))
        goal=cur.fetchone()
        cur.execute("SELECT planejamento_id FROM pln_meta WHERE meta_id=%s",(target_id,))
        target=cur.fetchone()
    if not goal or not target or goal["planejamento_id"]!=target["planejamento_id"]:
        raise HTTPException(status_code=422,detail="Objetivo e meta devem pertencer ao mesmo planejamento")
    require_scope(user,goal["escopo_id"],write=True)
    with cursor() as (conn,cur):
        cur.execute("INSERT INTO pln_objetivo_meta (objetivo_id,meta_id,peso_contribuicao) VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE peso_contribuicao=VALUES(peso_contribuicao)",(goal_id,target_id,data.peso_contribuicao))
        _recalculate_goal(cur,goal_id)
        conn.commit()
    return {"objetivo_id":goal_id,"meta_id":target_id,"vinculado":True}


@router.post("/plans/{plan_id}/swot", status_code=201)
def add_swot(plan_id: int, data: SwotCreate, user: dict = Depends(current_user)):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    with cursor() as (conn, cur):
        cur.execute("INSERT INTO pln_swot (planejamento_id,quadrante,categoria,descricao,impacto,criado_por) VALUES (%s,%s,%s,%s,%s,%s)", (plan_id,data.quadrante,data.categoria,data.descricao,data.impacto,user["id"]))
        row_id = cur.lastrowid
        conn.commit()
    return {"swot_id": row_id}


def lock_retrospective(cur, plan_id: int, user: dict, *, allow_confirmed: bool = False) -> bool:
    # A edição e a confirmação precisam obter o mesmo bloqueio, inclusive quando não há registros.
    cur.execute(
        "SELECT escopo_id FROM pln_planejamento WHERE planejamento_id=%s AND tenant_id=%s FOR UPDATE",
        (plan_id, user["tenant_id"]),
    )
    plan = cur.fetchone()
    if not plan:
        raise HTTPException(404, "Planejamento não encontrado")
    require_scope(user, plan["escopo_id"], write=True)

    cur.execute("SELECT 1 FROM pln_retrospectiva_confirmacao WHERE planejamento_id=%s", (plan_id,))
    confirmed = cur.fetchone() is not None
    if confirmed and not allow_confirmed:
        raise HTTPException(409, "A retrospectiva já foi confirmada e está disponível apenas para consulta.")
    return confirmed


@router.post("/plans/{plan_id}/retrospective", status_code=201)
def add_retrospective(plan_id: int, data: RetrospectiveCreate, user: dict = Depends(current_user)):
    with cursor() as (conn, cur):
        lock_retrospective(cur, plan_id, user)
        cur.execute(
            """INSERT INTO pln_retrospectiva (planejamento_id,tipo,descricao,indicador,valor,unidade,criado_por)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (plan_id, data.tipo, data.descricao, data.indicador, data.valor, data.unidade, user["id"]),
        )
        row_id = cur.lastrowid
        conn.commit()
    return {"retrospectiva_id": row_id}


@router.put("/plans/{plan_id}/retrospective/confirmation")
def confirm_retrospective(plan_id: int, user: dict = Depends(current_user)):
    with cursor() as (conn, cur):
        if not lock_retrospective(cur, plan_id, user, allow_confirmed=True):
            cur.execute("SELECT 1 FROM pln_retrospectiva WHERE planejamento_id=%s LIMIT 1", (plan_id,))
            if cur.fetchone() is None:
                raise HTTPException(409, "Inclua pelo menos um registro antes de confirmar a retrospectiva.")
            cur.execute(
                """INSERT INTO pln_retrospectiva_confirmacao (planejamento_id,confirmado_em,confirmado_por)
                   VALUES (%s,UTC_TIMESTAMP(),%s)""",
                (plan_id, user["id"]),
            )
            conn.commit()
    return {"retrospectiva_confirmada": True}


@router.put("/plans/{plan_id}/retrospective/{item_id}")
def edit_retrospective(plan_id: int, item_id: int, data: RetrospectiveUpdate, user: dict = Depends(current_user)):
    with cursor() as (conn, cur):
        lock_retrospective(cur, plan_id, user)
        cur.execute(
            "SELECT 1 FROM pln_retrospectiva WHERE planejamento_id=%s AND retrospectiva_id=%s",
            (plan_id, item_id),
        )
        if cur.fetchone() is None:
            raise HTTPException(404, "Registro de retrospectiva não encontrado")
        cur.execute(
            "UPDATE pln_retrospectiva SET tipo=%s, descricao=%s WHERE planejamento_id=%s AND retrospectiva_id=%s",
            (data.tipo, data.descricao, plan_id, item_id),
        )
        conn.commit()
    return {"retrospectiva_id": item_id}


@router.delete("/plans/{plan_id}/retrospective/{item_id}", status_code=204)
def delete_retrospective(plan_id: int, item_id: int, user: dict = Depends(current_user)) -> Response:
    with cursor() as (conn, cur):
        lock_retrospective(cur, plan_id, user)
        cur.execute(
            "DELETE FROM pln_retrospectiva WHERE planejamento_id=%s AND retrospectiva_id=%s",
            (plan_id, item_id),
        )
        if not cur.rowcount:
            raise HTTPException(404, "Registro de retrospectiva não encontrado")
        conn.commit()
    return Response(status_code=204)


@router.get("/goals/{goal_id}/progress-history")
def goal_progress_history(goal_id: int, kpi_id: int | None = None, user: dict = Depends(current_user)):
    with cursor() as (_, cur):
        cur.execute(
            """SELECT p.escopo_id FROM pln_objetivo o JOIN pln_planejamento p USING (planejamento_id)
               WHERE o.objetivo_id=%s AND p.tenant_id=%s""", (goal_id, user["tenant_id"]),
        )
        scope = cur.fetchone()
        if scope is None:
            raise HTTPException(404, "Objetivo não encontrado.")
        require_scope(user, scope["escopo_id"])
        if kpi_id is not None:
            cur.execute("SELECT 1 FROM pln_kpi WHERE kpi_id=%s AND objetivo_id=%s", (kpi_id, goal_id))
            if cur.fetchone() is None:
                raise HTTPException(404, "KPI não encontrado neste objetivo.")
        cur.execute(
            """SELECT registrado_em,progresso_pct,valor_atual,origem FROM pln_objetivo_kpi_avanco
               WHERE objetivo_id=%s AND kpi_id <=> %s ORDER BY registrado_em,evento_id""",
            (goal_id, kpi_id),
        )
        historico = cur.fetchall()

    for ponto in historico:
        momento = ponto["registrado_em"].replace(tzinfo=timezone.utc).astimezone(FUSO_PLANEJAMENTO)
        ponto["registrado_em"] = momento
        ponto["dia"] = momento.date()
    return historico


@router.post("/goals/{goal_id}/kpis", status_code=201)
def add_kpi(goal_id: int, data: KpiCreate, user: dict = Depends(current_user)):
    with cursor() as (_, cur):
        cur.execute("SELECT p.escopo_id FROM pln_objetivo o JOIN pln_planejamento p USING(planejamento_id) WHERE o.objetivo_id=%s AND p.tenant_id=%s", (goal_id,user["tenant_id"]))
        scope = cur.fetchone()
    if not scope: raise HTTPException(status_code=404, detail="Objetivo não encontrado")
    require_scope(user, scope["escopo_id"], write=True)
    with cursor() as (conn, cur):
        cur.execute("SELECT objetivo_id FROM pln_objetivo WHERE objetivo_id=%s FOR UPDATE", (goal_id,))
        cur.fetchone()
        cur.execute("INSERT INTO pln_kpi (objetivo_id,nome,unidade,periodicidade,direcao,valor_meta,peso,origem_progresso,criado_por) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (goal_id,data.nome,data.unidade,data.periodicidade,data.direcao,data.valor_meta,data.peso,data.origem_progresso,user["id"]))
        kpi_id = cur.lastrowid
        registrar_avanco_objetivo(cur, goal_id, kpi_id)
        _recalculate_goal(cur, goal_id)
        conn.commit()
    return {"kpi_id": kpi_id,"nome":data.nome,"progresso_pct":0}


@router.post("/kpis/{kpi_id}/measurements", status_code=201)
def add_measurement(kpi_id: int, data: KpiMeasurement, user: dict = Depends(current_user)):
    with cursor() as (_, cur):
        cur.execute("""SELECT p.escopo_id,k.objetivo_id,k.valor_meta,k.direcao,k.origem_progresso
                         FROM pln_kpi k JOIN pln_objetivo o USING(objetivo_id)
                         JOIN pln_planejamento p USING(planejamento_id)
                        WHERE k.kpi_id=%s AND p.tenant_id=%s""", (kpi_id,user["tenant_id"]))
        kpi = cur.fetchone()
    if not kpi: raise HTTPException(status_code=404, detail="KPI não encontrado")
    require_scope(user,kpi["escopo_id"],write=True)
    if kpi["origem_progresso"] == "execucao":
        raise HTTPException(status_code=409, detail="Este KPI acompanha execução dos planos de ação")
    if data.periodo_fim < data.periodo_inicio: raise HTTPException(status_code=422, detail="Período inválido")
    target = kpi["valor_meta"]
    if kpi["direcao"] == "menor_melhor":
        ratio = (target / data.valor_realizado) if data.valor_realizado else Decimal("1")
    else:
        ratio = (data.valor_realizado / target) if target else Decimal("0")
    progress = min(100, max(0, float(ratio * 100)))
    with cursor() as (conn, cur):
        cur.execute("SELECT objetivo_id FROM pln_objetivo WHERE objetivo_id=%s FOR UPDATE", (kpi["objetivo_id"],))
        cur.fetchone()
        cur.execute("INSERT INTO pln_kpi_valor_periodo (kpi_id,periodo_inicio,periodo_fim,valor_realizado,observacao,criado_por) VALUES (%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE valor_realizado=VALUES(valor_realizado),observacao=VALUES(observacao)", (kpi_id,data.periodo_inicio,data.periodo_fim,data.valor_realizado,data.observacao,user["id"]))
        cur.execute("UPDATE pln_kpi SET valor_atual=%s,progresso_pct=%s WHERE kpi_id=%s", (data.valor_realizado,progress,kpi_id))
        registrar_avanco_objetivo(cur, kpi["objetivo_id"], kpi_id)
        _recalculate_goal(cur,kpi["objetivo_id"])
        conn.commit()
    return {"kpi_id":kpi_id,"valor_atual":data.valor_realizado,"progresso_pct":progress}


@router.post("/goals/{goal_id}/actions", status_code=201)
def add_action(goal_id: int, data: ActionCreate, user: dict = Depends(current_user)):
    with cursor() as (_, cur):
        cur.execute("SELECT p.escopo_id FROM pln_objetivo o JOIN pln_planejamento p USING(planejamento_id) WHERE o.objetivo_id=%s AND p.tenant_id=%s", (goal_id,user["tenant_id"]))
        scope = cur.fetchone()
        if data.kpi_id is not None:
            cur.execute("SELECT objetivo_id FROM pln_kpi WHERE kpi_id=%s", (data.kpi_id,))
            kpi = cur.fetchone()
            if not kpi or kpi["objetivo_id"] != goal_id: raise HTTPException(status_code=422,detail="O KPI deve pertencer ao mesmo objetivo")
    if not scope: raise HTTPException(status_code=404, detail="Objetivo não encontrado")
    require_scope(user,scope["escopo_id"],write=True)
    if data.quando_fim < data.quando_inicio: raise HTTPException(status_code=422,detail="Data final deve ser igual ou posterior à inicial")
    with cursor() as (conn,cur):
        cur.execute("INSERT INTO pln_acao_5w2h (objetivo_id,kpi_id,o_que,por_que,onde,quando_inicio,quando_fim,responsavel_texto,como,custo_previsto,despesa_prevista,status,criado_por) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'novo',%s)", (goal_id,data.kpi_id,data.o_que,data.por_que,data.onde,data.quando_inicio,data.quando_fim,data.responsavel_texto,data.como,data.custo_previsto,data.despesa_prevista,user["id"]))
        action_id=cur.lastrowid
        registrar_avanco(cur, acao_id=action_id)
        refresh_execution(cur,goal_id,data.kpi_id)
        conn.commit()
    return {"acao_id":action_id,"progresso_pct":0}


ACTION_WEIGHTS = {"novo": 0, "em_andamento": 50, "pausado": 0, "concluido": 100}


def refresh_execution(cur, goal_id, kpi_id):
    if kpi_id is None:
        return
    cur.execute("""UPDATE pln_kpi k SET progresso_pct=(
        SELECT COALESCE(AVG(a.progresso_pct),0)
        FROM pln_acao_5w2h a WHERE a.kpi_id=k.kpi_id)
        WHERE k.kpi_id=%s AND k.origem_progresso='execucao'""", (kpi_id,))
    registrar_avanco_objetivo(cur, goal_id, kpi_id)
    _recalculate_goal(cur, goal_id)


@router.patch("/actions/{action_id}/status")
def move_action(action_id: int, status: str = Body(embed=True), user: dict = Depends(current_user)):
    if status not in ACTION_WEIGHTS:
        raise HTTPException(422, "Situação inválida")
    with cursor() as (conn, cur):
        cur.execute("""SELECT a.status,a.objetivo_id,a.kpi_id,p.escopo_id FROM pln_acao_5w2h a
            JOIN pln_objetivo o USING(objetivo_id) JOIN pln_planejamento p USING(planejamento_id)
            WHERE a.acao_id=%s AND p.tenant_id=%s FOR UPDATE""",(action_id,user["tenant_id"]))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Ação não encontrada")
        require_scope(user,row["escopo_id"],write=True)
        cur.execute("UPDATE pln_acao_5w2h SET status=%s, progresso_pct=%s WHERE acao_id=%s",
                    (status,ACTION_WEIGHTS[status],action_id))
        labels = {"novo":"Novo","em_andamento":"Em andamento","pausado":"Pausado","concluido":"Concluído"}
        if row["status"] != status:
            note = f'{labels[row["status"]]} → {labels[status]} · {ACTION_WEIGHTS[status]}%'
            cur.execute("INSERT INTO pln_acao_historico(acao_id,texto,criado_por) VALUES(%s,%s,%s)",(action_id,note,user["id"]))
            registrar_avanco(cur, acao_id=action_id)
        refresh_execution(cur,row["objetivo_id"],row["kpi_id"])
        conn.commit()
    return {"status":status}


def planning_date():
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def calendar_quarter(day):
    return day.year, (day.month - 1) // 3 + 1


@router.patch("/actions/{action_id}/extension")
def extend_action(action_id: int, data: ActionExtension, user: dict = Depends(current_user)):
    scope = history_scope(action_id, user, write=True)
    today = planning_date()
    reason = data.motivo.strip()
    with cursor() as (conn, cur):
        cur.execute("""SELECT a.quando_fim,a.status,p.escopo_id FROM pln_acao_5w2h a
            JOIN pln_objetivo o USING(objetivo_id) JOIN pln_planejamento p USING(planejamento_id)
            WHERE a.acao_id=%s AND p.tenant_id=%s FOR UPDATE""", (action_id, user["tenant_id"]))
        row = cur.fetchone()
        if not row or row["escopo_id"] != scope:
            raise HTTPException(404, "Ação não encontrada")
        previous = row["quando_fim"]
        if previous != data.prazo_anterior:
            raise HTTPException(409, "O prazo mudou. Reabra o planejamento para conferir a data atual.")
        if row["status"] == "concluido" or calendar_quarter(previous) >= calendar_quarter(today):
            raise HTTPException(409, "Só é possível prorrogar ações pendentes de um trimestre encerrado.")
        if data.novo_prazo < today or len(reason) < 2:
            raise HTTPException(422, "Informe uma data a partir de hoje e o motivo da prorrogação.")
        cur.execute("UPDATE pln_acao_5w2h SET quando_fim=%s WHERE acao_id=%s", (data.novo_prazo, action_id))
        old_year, old_quarter = calendar_quarter(previous)
        new_year, new_quarter = calendar_quarter(data.novo_prazo)
        note = (f"Prorrogação de Q{old_quarter}/{old_year} ({previous:%d/%m/%Y}) "
                f"para Q{new_quarter}/{new_year} ({data.novo_prazo:%d/%m/%Y}). Motivo: {reason}")
        cur.execute("INSERT INTO pln_acao_historico(acao_id,texto,criado_por) VALUES(%s,%s,%s)",
                    (action_id, note, user["id"]))
        conn.commit()
    return {"acao_id": action_id, "quando_fim": data.novo_prazo}


@router.post("/actions/{action_id}/tasks", status_code=201)
def add_action_task(action_id: int, data: TaskCreate, user: dict = Depends(current_user)):
    with cursor() as (_,cur):
        cur.execute("""SELECT p.escopo_id FROM pln_acao_5w2h a JOIN pln_objetivo o USING(objetivo_id)
                         JOIN pln_planejamento p USING(planejamento_id)
                        WHERE a.acao_id=%s AND p.tenant_id=%s""",(action_id,user["tenant_id"]))
        scope=cur.fetchone()
    if not scope: raise HTTPException(status_code=404,detail="Plano de ação não encontrado")
    require_scope(user,scope["escopo_id"],write=True)
    with cursor() as (conn,cur):
        cur.execute("SELECT COALESCE(MAX(ordem),0)+1 AS ordem FROM pln_tarefa WHERE acao_id=%s",(action_id,))
        sequence=cur.fetchone()["ordem"]
        cur.execute("INSERT INTO pln_tarefa (acao_id,nome,ordem,vencimento,criado_por) VALUES (%s,%s,%s,%s,%s)",(action_id,data.nome,sequence,data.vencimento,user["id"]))
        task_id=cur.lastrowid
        conn.commit()
    return {"tarefa_id":task_id,"acao_id":action_id,"status":"a_fazer","progresso_pct":0}


@router.patch("/actions/{action_id}/actuals")
def update_action_actuals(action_id: int, data: ActionActualUpdate, user: dict = Depends(current_user)):
    with cursor() as (_,cur):
        cur.execute("""SELECT p.escopo_id FROM pln_acao_5w2h a JOIN pln_objetivo o USING(objetivo_id)
                         JOIN pln_planejamento p USING(planejamento_id)
                        WHERE a.acao_id=%s AND p.tenant_id=%s""",(action_id,user["tenant_id"]))
        scope=cur.fetchone()
    if not scope: raise HTTPException(status_code=404,detail="Plano de ação não encontrado")
    require_scope(user,scope["escopo_id"],write=True)
    fields=[]; values=[]
    for field in ("custo_realizado","despesa_realizada"):
        value=getattr(data,field)
        if value is not None: fields.append(f"{field}=%s"); values.append(value)
    if not fields: raise HTTPException(status_code=422,detail="Informe custo_realizado ou despesa_realizada")
    values.append(action_id)
    with cursor() as (conn,cur):
        cur.execute(f"UPDATE pln_acao_5w2h SET {','.join(fields)} WHERE acao_id=%s",tuple(values))
        conn.commit()
    return {"acao_id":action_id,"atualizado":True}


@router.patch("/tasks/{task_id}")
def update_task(task_id: int, data: TaskUpdate, user: dict = Depends(current_user)):
    with cursor() as (_, cur):
        cur.execute("""SELECT t.acao_id,a.objetivo_id,p.escopo_id FROM pln_tarefa t
                         JOIN pln_acao_5w2h a USING(acao_id) JOIN pln_objetivo o USING(objetivo_id)
                         JOIN pln_planejamento p USING(planejamento_id)
                        WHERE t.tarefa_id=%s AND p.tenant_id=%s""", (task_id, user["tenant_id"]))
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada")
    require_scope(user, row["escopo_id"], write=True)
    progress = data.progresso_pct if data.progresso_pct is not None else (100 if data.status == "concluida" else 0 if data.status == "a_fazer" else None)
    with cursor() as (conn, cur):
        cur.execute("SELECT nome,status,progresso_pct FROM pln_tarefa WHERE tarefa_id=%s FOR UPDATE",(task_id,))
        before=cur.fetchone()
        fields, values = [], []
        if data.status is not None:
            fields.append("status=%s"); values.append(data.status)
        if progress is not None:
            fields.append("progresso_pct=%s"); values.append(progress)
        if not fields:
            raise HTTPException(status_code=422, detail="Informe status ou progresso")
        values.append(task_id)
        cur.execute(f"UPDATE pln_tarefa SET {', '.join(fields)} WHERE tarefa_id=%s", tuple(values))
        cur.execute("UPDATE pln_tarefa SET concluida_em=IF(status='concluida',NOW(),NULL) WHERE tarefa_id=%s", (task_id,))
        if (data.status and data.status != before["status"]) or (progress is not None and progress != before["progresso_pct"]):
            phase = data.status or before["status"]
            message = f'Fase: {before["nome"]} · {phase.replace("_"," ")} · {progress if progress is not None else before["progresso_pct"]}%'
            cur.execute("INSERT INTO pln_acao_historico(acao_id,texto,criado_por) VALUES(%s,%s,%s)",(row["acao_id"],message,user["id"]))
        conn.commit()
    return {"tarefa_id": task_id, "progresso_pct": progress}

def history_scope(action_id, user, write=False):
    with cursor() as (_,cur):
        cur.execute("""SELECT p.escopo_id FROM pln_acao_5w2h a JOIN pln_objetivo o USING(objetivo_id)
          JOIN pln_planejamento p USING(planejamento_id) WHERE a.acao_id=%s AND p.tenant_id=%s""",(action_id,user["tenant_id"]))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404,"Ação não encontrada")
    require_scope(user,row["escopo_id"],write=write)
    return row["escopo_id"]


@router.get("/actions/{action_id}/history")
def action_history(action_id: int, user: dict = Depends(current_user)):
    history_scope(action_id,user)
    with cursor() as (_,cur):
        cur.execute("""SELECT h.historico_id,h.texto,h.criado_em,u.nome AS autor,h.imagem FROM pln_acao_historico h
          JOIN usuarios u ON u.id=h.criado_por WHERE acao_id=%s ORDER BY historico_id DESC""",(action_id,))
        rows = cur.fetchall()
        for row in rows:
            if row["imagem"]:
                row["imagem"] = "data:image/jpeg;base64," + base64.b64encode(row["imagem"]).decode()
            cur.execute("SELECT anexo_id,nome_arquivo,tipo_mime,tamanho_bytes FROM pln_acao_anexo WHERE historico_id=%s ORDER BY anexo_id",(row["historico_id"],))
            row["anexos"] = cur.fetchall()
        return rows


@router.post("/actions/{action_id}/history",status_code=201)
def comment_action(action_id: int, texto: str = Body(default="",max_length=4000), imagem: str = Body(default="",max_length=400000), user: dict = Depends(current_user)):
    history_scope(action_id,user,True)
    photo = None
    if imagem:
        try:
            photo = base64.b64decode(imagem,validate=True)
        except ValueError:
            raise HTTPException(422,"Imagem inválida")
        if not photo.startswith(bytes.fromhex("ffd8ff")) or not photo.endswith(bytes.fromhex("ffd9")):
            raise HTTPException(422,"Envie uma imagem JPEG")
    if not texto.strip() and not photo:
        raise HTTPException(422,"Inclua um comentário ou imagem")
    with cursor() as (conn,cur):
        cur.execute("INSERT INTO pln_acao_historico(acao_id,texto,imagem,criado_por) VALUES(%s,%s,%s,%s)",(action_id,texto.strip(),photo,user["id"]))
        conn.commit()
    return {"salvo":True}


@router.post("/actions/{action_id}/attachments", status_code=201)
async def upload_action_attachment(action_id: int, arquivo: UploadFile = File(...),
                                   texto: str = Form(default="", max_length=4000), user: dict = Depends(current_user)):
    history_scope(action_id,user,True)
    content_type = (arquivo.content_type or "").lower()
    if content_type not in ALLOWED_ATTACHMENT_TYPES:
        raise HTTPException(415,"Tipo de arquivo não permitido")
    filename = Path(arquivo.filename or "arquivo").name[:240]
    data = await arquivo.read(MAX_ATTACHMENT_BYTES + 1)
    if not data or len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(413,"O arquivo deve ter até 25 MB")
    signatures = {"application/pdf":b"%PDF-","image/png":bytes.fromhex("89504e470d0a1a0a"),
                  "image/jpeg":bytes.fromhex("ffd8ff"),"image/gif":b"GIF8","video/mp4":b"ftyp"}
    signature=signatures.get(content_type)
    if signature and signature not in data[:16]:
        raise HTTPException(415,"O conteúdo não corresponde ao tipo informado")
    storage_key=uuid.uuid4().hex
    ATTACHMENTS.mkdir(parents=True,exist_ok=True)
    (ATTACHMENTS/storage_key).write_bytes(data)
    try:
        with cursor() as (conn,cur):
            cur.execute("INSERT INTO pln_acao_historico(acao_id,texto,criado_por) VALUES(%s,%s,%s)",
                        (action_id,texto.strip() or f"Anexo: {filename}",user["id"]))
            history_id=cur.lastrowid
            cur.execute("INSERT INTO pln_acao_anexo(historico_id,nome_arquivo,tipo_mime,tamanho_bytes,chave_storage,criado_por) VALUES(%s,%s,%s,%s,%s,%s)",
                        (history_id,filename,content_type,len(data),storage_key,user["id"]))
            attachment_id=cur.lastrowid
            conn.commit()
    except Exception:
        (ATTACHMENTS/storage_key).unlink(missing_ok=True)
        raise
    return {"anexo_id":attachment_id,"historico_id":history_id,"nome_arquivo":filename,
            "tamanho_bytes":len(data),"tipo_mime":content_type}


@router.get("/attachments/{attachment_id}/download")
def download_action_attachment(attachment_id:int,user:dict=Depends(current_user)):
    with cursor() as (_,cur):
        cur.execute("""SELECT a.*,p.escopo_id FROM pln_acao_anexo a JOIN pln_acao_historico h USING(historico_id)
          JOIN pln_acao_5w2h x USING(acao_id) JOIN pln_objetivo o USING(objetivo_id)
          JOIN pln_planejamento p USING(planejamento_id) WHERE a.anexo_id=%s AND p.tenant_id=%s""",
                    (attachment_id,user["tenant_id"]))
        row=cur.fetchone()
    if not row: raise HTTPException(404,"Anexo não encontrado")
    require_scope(user,row["escopo_id"])
    path=ATTACHMENTS/row["chave_storage"]
    if not path.is_file(): raise HTTPException(404,"Arquivo indisponível")
    return StreamingResponse(io.BytesIO(path.read_bytes()),media_type=row["tipo_mime"],
        headers={"Content-Disposition":f"attachment; filename*=UTF-8''{quote(row['nome_arquivo'])}",
                 "X-Content-Type-Options":"nosniff"})

@router.post("/goals/{goal_id}/deploy/{plan_id}",status_code=201)
def deploy_goal(goal_id:int, plan_id:int, user:dict=Depends(current_user)):
    target=get_plan_scope(plan_id,user["tenant_id"])
    require_scope(user,target["escopo_id"],write=True)
    with cursor() as (conn,c):
        c.execute("""SELECT g.*,p.escopo_id FROM pln_objetivo g JOIN pln_planejamento p USING(planejamento_id)
          JOIN pln_planejamento d ON d.planejamento_id=%s AND d.ano=p.ano AND d.tenant_id=p.tenant_id
          JOIN pln_escopo f ON f.escopo_id=d.escopo_id AND f.pai_escopo_id=p.escopo_id AND f.tipo='filial'
          WHERE g.objetivo_id=%s AND p.tenant_id=%s FOR UPDATE""",(plan_id,goal_id,user["tenant_id"]))
        g=c.fetchone()
        if not g:
            raise HTTPException(422,"Escolha uma filial da empresa no mesmo exercício")
        require_scope(user,g["escopo_id"])
        c.execute("SELECT objetivo_id FROM pln_objetivo WHERE planejamento_id=%s AND nome=%s",(plan_id,g["nome"]))
        if c.fetchone():
            raise HTTPException(409,"Este objetivo já existe na filial")
        c.execute("INSERT INTO pln_objetivo(planejamento_id,nome,descricao,peso,criado_por) VALUES(%s,%s,%s,%s,%s)",(plan_id,g["nome"],g["descricao"],g["peso"],user["id"]))
        new_goal=c.lastrowid
        registrar_avanco_objetivo(c, new_goal)
        c.execute("""INSERT INTO pln_objetivo_trimestre(objetivo_id,trimestre,descricao_entrega,criado_por)
          SELECT %s,trimestre,descricao_entrega,%s FROM pln_objetivo_trimestre WHERE objetivo_id=%s""",(new_goal,user["id"],goal_id))
        c.execute("SELECT kpi_id FROM pln_kpi WHERE objetivo_id=%s",(goal_id,))
        mapping={}
        for k in c.fetchall():
            old=k["kpi_id"]
            cols="nome,unidade,valor_meta,periodicidade,direcao,origem_progresso,peso"
            c.execute(f"INSERT INTO pln_kpi(objetivo_id,criado_por,{cols}) SELECT %s,%s,{cols} FROM pln_kpi WHERE kpi_id=%s",(new_goal,user["id"],old))
            mapping[old]=c.lastrowid
            registrar_avanco_objetivo(c, new_goal, mapping[old])
        c.execute("SELECT acao_id,kpi_id FROM pln_acao_5w2h WHERE objetivo_id=%s",(goal_id,))
        for a in c.fetchall():
            cols="o_que,por_que,onde,quando_inicio,quando_fim,responsavel_usuario_id,responsavel_texto,como,custo_previsto,despesa_prevista"
            c.execute(f"INSERT INTO pln_acao_5w2h(objetivo_id,kpi_id,criado_por,{cols}) SELECT %s,%s,%s,{cols} FROM pln_acao_5w2h WHERE acao_id=%s",(new_goal,mapping.get(a["kpi_id"]),user["id"],a["acao_id"]))
            action=c.lastrowid
            registrar_avanco(c, acao_id=action)
            c.execute("""INSERT INTO pln_tarefa(acao_id,nome,descricao,ordem,vencimento,criado_por)
              SELECT %s,nome,descricao,ordem,vencimento,%s FROM pln_tarefa WHERE acao_id=%s""",(action,user["id"],a["acao_id"]))
        conn.commit()
    return {"objetivo_id":new_goal}

@router.put("/plans/{plan_id}/goals/{goal_id}")
def edit_goal(plan_id:int, goal_id:int, data:GoalCreate, user:dict=Depends(current_user)):
    require_scope(user,get_plan_scope(plan_id,user["tenant_id"])["escopo_id"],write=True)
    with cursor() as (conn,c):
        c.execute("SELECT objetivo_id FROM pln_objetivo WHERE planejamento_id=%s AND objetivo_id=%s FOR UPDATE",(plan_id,goal_id))
        if not c.fetchone(): raise HTTPException(404,"Objetivo não encontrado")
        c.execute("UPDATE pln_objetivo SET nome=%s,descricao=%s WHERE objetivo_id=%s",(data.nome,data.descricao,goal_id))
        conn.commit()
    return {"salvo":True}


@router.put("/plans/{plan_id}/swot/{item_id}")
def edit_swot(plan_id:int,item_id:int,data:SwotCreate,user:dict=Depends(current_user)):
    require_scope(user,get_plan_scope(plan_id,user["tenant_id"])["escopo_id"],write=True)
    with cursor() as (conn,c):
        c.execute("SELECT swot_id FROM pln_swot WHERE planejamento_id=%s AND swot_id=%s FOR UPDATE",(plan_id,item_id))
        if not c.fetchone(): raise HTTPException(404,"Fator não encontrado")
        c.execute("UPDATE pln_swot SET quadrante=%s,categoria=%s,impacto=%s,descricao=%s WHERE swot_id=%s",(data.quadrante,data.categoria,data.impacto,data.descricao,item_id))
        conn.commit()
    return {"salvo":True}


@router.delete("/plans/{plan_id}/swot/{item_id}", status_code=204)
def delete_swot(plan_id: int, item_id: int, user: dict = Depends(current_user)) -> Response:
    return delete_plan_record(plan_id, item_id, "pln_swot", "swot_id", "Fator SWOT", user)


@router.delete("/plans/{plan_id}/targets/{target_id}", status_code=204)
def delete_target(plan_id: int, target_id: int, user: dict = Depends(current_user)) -> Response:
    return delete_plan_record(plan_id, target_id, "pln_meta", "meta_id", "Meta", user)


def delete_plan_record(plan_id, item_id, table, key, label, user):
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    with cursor() as (conn, cur):
        cur.execute(f"DELETE FROM {table} WHERE planejamento_id=%s AND {key}=%s", (plan_id, item_id))
        if not cur.rowcount:
            raise HTTPException(404, f"{label} não encontrado.")
        conn.commit()
    return Response(status_code=204)


@router.delete("/plans/{plan_id}/goals/{goal_id}", status_code=204)
def delete_goal(plan_id: int, goal_id: int, user: dict = Depends(current_user)) -> Response:
    plan = get_plan_scope(plan_id, user["tenant_id"])
    require_scope(user, plan["escopo_id"], write=True)
    with cursor() as (conn, cur):
        cur.execute("SELECT objetivo_id FROM pln_objetivo WHERE planejamento_id=%s AND objetivo_id=%s FOR UPDATE",
                    (plan_id, goal_id))
        if cur.fetchone() is None:
            raise HTTPException(404, "Objetivo não encontrado.")
        registrar_avanco(cur, objetivo_id=goal_id, removida=True)
        cur.execute("DELETE FROM pln_objetivo WHERE objetivo_id=%s", (goal_id,))
        cur.execute(
            """UPDATE pln_meta_trimestre mt JOIN pln_meta m USING (meta_id)
               SET mt.progresso_objetivos_pct=COALESCE((
                   SELECT SUM(q.progresso_pct*om.peso_contribuicao)/NULLIF(SUM(om.peso_contribuicao),0)
                   FROM pln_objetivo_meta om JOIN pln_objetivo_trimestre q USING (objetivo_id)
                   WHERE om.meta_id=mt.meta_id AND q.trimestre=mt.trimestre
               ),0) WHERE m.planejamento_id=%s""",
            (plan_id,),
        )
        conn.commit()
    return Response(status_code=204)


@router.delete("/goals/{goal_id}/kpis/{kpi_id}", status_code=204)
def delete_kpi(goal_id: int, kpi_id: int, user: dict = Depends(current_user)) -> Response:
    with cursor() as (conn, cur):
        cur.execute(
            """SELECT p.escopo_id FROM pln_objetivo o JOIN pln_planejamento p USING (planejamento_id)
               WHERE o.objetivo_id=%s AND p.tenant_id=%s FOR UPDATE""",
            (goal_id, user["tenant_id"]),
        )
        scope = cur.fetchone()
        if scope is None:
            raise HTTPException(404, "Objetivo não encontrado.")
        require_scope(user, scope["escopo_id"], write=True)
        cur.execute("DELETE FROM pln_kpi WHERE objetivo_id=%s AND kpi_id=%s", (goal_id, kpi_id))
        if not cur.rowcount:
            raise HTTPException(404, "KPI não encontrado.")
        _recalculate_goal(cur, goal_id)
        conn.commit()
    return Response(status_code=204)


@router.put("/plans/{plan_id}/actions/{action_id}")
def edit_action(plan_id:int,action_id:int,data:ActionCreate,user:dict=Depends(current_user)):
    require_scope(user,get_plan_scope(plan_id,user["tenant_id"])["escopo_id"],write=True)
    if data.quando_fim < data.quando_inicio: raise HTTPException(422,"Revise o período da ação")
    with cursor() as (conn,c):
        c.execute("""SELECT a.objetivo_id,a.kpi_id,a.quando_fim FROM pln_acao_5w2h a JOIN pln_objetivo o USING(objetivo_id)
          WHERE o.planejamento_id=%s AND a.acao_id=%s FOR UPDATE""",(plan_id,action_id))
        row=c.fetchone()
        if not row: raise HTTPException(404,"Ação não encontrada")
        if data.quando_fim != row["quando_fim"] and calendar_quarter(row["quando_fim"]) < calendar_quarter(planning_date()):
            raise HTTPException(409, "Use a prorrogação para alterar o prazo de um trimestre encerrado.")
        if data.kpi_id is not None:
            c.execute("SELECT kpi_id FROM pln_kpi WHERE objetivo_id=%s AND kpi_id=%s",(row["objetivo_id"],data.kpi_id))
            if not c.fetchone(): raise HTTPException(422,"Selecione um KPI do objetivo")
        fields=data.model_dump()
        c.execute("UPDATE pln_acao_5w2h SET "+",".join(f"{key}=%s" for key in fields)+" WHERE acao_id=%s",(*fields.values(),action_id))
        c.execute("INSERT INTO pln_acao_historico(acao_id,texto,criado_por) VALUES(%s,%s,%s)",
                   (action_id,"Dados da ação atualizados",user["id"]))
        for kpi in {row["kpi_id"],data.kpi_id}:
            refresh_execution(c,row["objetivo_id"],kpi)
        registrar_avanco(c, acao_id=action_id)
        conn.commit()
    return {"salvo":True}
