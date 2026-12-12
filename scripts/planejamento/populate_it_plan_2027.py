from __future__ import annotations

import json
import os
import re
import sys
import argparse
from datetime import date, datetime
from decimal import Decimal
from getpass import getpass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from openpyxl import load_workbook

API = os.getenv("PLANEJAMENTO_API", "http://127.0.0.1:8011").rstrip("/")
WORKBOOK = Path(os.getenv(
    "PLANEJAMENTO_2027_XLSX",
    r"\\Supperfrigo\ti\GOVERNANÇA E GESTÃO\PLANEJAMENTO DE TI\PLANEJAMENTO 2027 - final.xlsx",
))
YEAR = 2027
PLAN_TITLE = "Planejamento Estratégico de TI — Supperfrigo — 2027 (proposta a validar)"
QUARTER_DATES = {
    "Q1": (date(2027, 1, 1), date(2027, 3, 31)),
    "Q2": (date(2027, 4, 1), date(2027, 6, 30)),
    "Q3": (date(2027, 7, 1), date(2027, 9, 30)),
    "Q4": (date(2027, 10, 1), date(2027, 12, 31)),
}

SWOT_HEADERS = {
    "FORÇA": "forca", "FORÇAS": "forca",
    "FRAQUEZA": "fraqueza", "FRAQUEZAS": "fraqueza",
    "OPORTUNIDADE": "oportunidade", "OPORTUNIDADES": "oportunidade",
    "AMEAÇA": "ameaca", "AMEAÇAS": "ameaca",
}


def api(method: str, path: str, token: str | None = None, body: dict | None = None, *, form: bool = False):
    headers = {"Accept": "application/json"}
    payload = None
    if body is not None:
        payload = (urlencode(body) if form else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json; charset=utf-8"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(API + path, data=payload, headers=headers, method=method), timeout=20) as response:
            data = response.read()
            return json.loads(data) if data else None
    except HTTPError as error:
        raise RuntimeError(f"{method} {path}: HTTP {error.code}: {error.read().decode('utf-8', 'replace')}") from error
    except URLError as error:
        raise RuntimeError(f"API de demonstração indisponível em {API}: {error}") from error


def text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def parse_brl(value) -> Decimal:
    """Parse explicit Brazilian currency text; unpriced text remains zero + source note."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    raw = text(value)
    if not raw or raw == "-":
        return Decimal("0.00")
    # Interpret a value as a cost only when the cell explicitly supplies a currency amount.
    match = re.search(r"R\$\s*([\d.]+(?:,\d{1,2})?)", raw, re.IGNORECASE)
    if not match:
        return Decimal("0.00")
    amount = match.group(1)
    if "," in amount:
        amount = amount.replace(".", "").replace(",", ".")
    elif amount.count(".") == 1 and len(amount.rsplit(".", 1)[1]) == 3:
        amount = amount.replace(".", "")
    return Decimal(amount).quantize(Decimal("0.01"))


def action_dates(quarter: str, when: str):
    exact = re.search(r"(\d{1,2})\s+a\s+(\d{1,2})/(\d{1,2})/(\d{4})", when, re.IGNORECASE)
    if exact:
        start_day, end_day, month, year = map(int, exact.groups())
        return date(year, month, start_day), date(year, month, end_day)
    if quarter not in QUARTER_DATES:
        raise ValueError(f"Trimestre inválido na planilha: {quarter!r}")
    return QUARTER_DATES[quarter]


def objective_for_action(title: str) -> int:
    key = title.lower()
    if any(term in key for term in ("estoque de veículos", "chamados no coruja", "pós-venda", "produção do junsoft",
                                   "estoque de peças", "compras no coruja", "comerciais do junsoft",
                                   "faturamento do junsoft", "indicadores prioritários", "painéis prioritários",
                                   "anfir")):
        return 0  # BI Coruja
    if any(term in key for term in ("políticas de acesso", "cadastro e desligamento")):
        return 1
    if "gestão de ativos" in key or "notebooks antigos" in key:
        return 2
    if any(term in key for term in ("status das o.s.", "colaborador para o departamento", "restauração de backups")):
        return 3
    if "segurança da infraestrutura" in key:
        return 4
    if any(term in key for term in ("atpv", "automat", "automaç", "conciliação bancária", "processos candidatos")):
        return 5
    raise ValueError(f"Não foi possível vincular a ação a um objetivo: {title}")


def read_workbook():
    if not WORKBOOK.is_file():
        raise RuntimeError(f"Planilha oficial não encontrada: {WORKBOOK}")
    workbook = load_workbook(WORKBOOK, data_only=False, read_only=True)
    required = {"RESTROPECTIVA 2026", "SWOT", "Objetivos", "5W2H", "QUARTERS"}
    if not required.issubset(workbook.sheetnames):
        raise RuntimeError(f"Abas esperadas ausentes: {sorted(required - set(workbook.sheetnames))}")

    objective_sheet = workbook["Objetivos"]
    objectives = [text(objective_sheet.cell(row, 2).value) for row in range(3, objective_sheet.max_row + 1)
                  if text(objective_sheet.cell(row, 2).value)]
    if len(objectives) != 6:
        raise RuntimeError(f"Esperados 6 objetivos na aba Objetivos; encontrados {len(objectives)}")

    actions = []
    sheet = workbook["5W2H"]
    for row in range(8, sheet.max_row + 1):
        title = text(sheet.cell(row, 3).value)
        if not title:
            continue
        quarter = text(sheet.cell(row, 2).value).upper()
        if quarter not in QUARTER_DATES:
            raise RuntimeError(f"Trimestre ausente/inválido em 5W2H!B{row}")
        cost_cell = sheet.cell(row, 9).value
        cost = parse_brl(cost_cell)
        if "notebooks antigos" in title.lower() and cost == 0:
            # The workbook documents a quoted total of R$ 44.352 in this text cell.
            cost = Decimal("44352.00")
        when = text(sheet.cell(row, 6).value)
        start, end = action_dates(quarter, when)
        how = text(sheet.cell(row, 8).value)
        cost_source = text(cost_cell)
        if cost_source and not isinstance(cost_cell, (int, float, Decimal)):
            how += f"\n\nQuanto informado na planilha: {cost_source}"
        origin = text(sheet.cell(row, 10).value)
        if origin:
            how += f"\n\nOrigem na planilha: {origin}"
        actions.append({
            "source_row": row,
            "quarter": quarter,
            "title": title,
            "why": text(sheet.cell(row, 4).value),
            "where": text(sheet.cell(row, 5).value)[:255],
            "start": start,
            "end": end,
            "owners": text(sheet.cell(row, 7).value)[:255],
            "how": how,
            "cost_text": cost_source,
            "cost": cost,
            "source": origin,
            "objective_index": objective_for_action(title),
        })
    if len(actions) != 24:
        raise RuntimeError(f"Esperadas 24 ações na aba 5W2H; encontradas {len(actions)}")

    swot = []
    sheet = workbook["SWOT"]
    for row in range(1, sheet.max_row + 1):
        for column in (2, 3):
            header = text(sheet.cell(row, column).value).upper()
            quadrant = SWOT_HEADERS.get(header)
            if not quadrant:
                continue
            for data_row in range(row + 1, sheet.max_row + 1):
                raw_value = sheet.cell(data_row, column).value
                if text(raw_value).upper() in SWOT_HEADERS:
                    break
                value = text(raw_value)
                if value and value.upper() not in SWOT_HEADERS:
                    swot.append((quadrant, value))

    retrospective = []
    sheet = workbook["RESTROPECTIVA 2026"]
    for row in range(2, sheet.max_row + 1):
        initiative = text(sheet.cell(row, 1).value)
        raw_status = sheet.cell(row, 2).value
        if not isinstance(raw_status, str):
            continue
        status = text(raw_status).upper()
        if initiative and status:
            kind = {"SUCESSO": "sucesso", "FALHA": "falha", "EM ANDAMENTO": "em_andamento"}.get(status)
            if not kind:
                raise RuntimeError(f"Status não reconhecido em retrospectiva, linha {row}: {status}")
            retrospective.append((kind, initiative, status))
    if len(retrospective) != 22:
        raise RuntimeError(f"Esperados 22 registros na retrospectiva 2026; encontrados {len(retrospective)}")
    if len(swot) != 17:
        raise RuntimeError(f"Esperados 17 fatores SWOT; encontrados {len(swot)}")
    workbook.close()
    return objectives, actions, swot, retrospective


def main(only_if_missing: bool = False):
    if os.getenv("DB_NAME") != "coruja_bi_test":
        raise SystemExit("Proteção: a sincronização só pode usar DB_NAME=coruja_bi_test")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from database.planejamento import connection
    from routers.coruja.planejamento_gerencial import registrar_avanco, registrar_avanco_objetivo
    from routers.coruja.planejamento_router import STORAGE

    username = os.environ.get("PLANEJAMENTO_USUARIO", "").strip()
    if not username:
        raise SystemExit("Informe a conta do BI em PLANEJAMENTO_USUARIO.")
    password = os.environ.get("PLANEJAMENTO_SENHA") or getpass("Senha da conta do BI: ")
    auth = api("POST", "/auth/login", body={"username": username, "password": password}, form=True)
    if not auth["usuario"].get("is_admin") or auth["usuario"].get("tenant_slug") != "demo-planejamento-local":
        raise RuntimeError("A carga exige a conta administrativa do tenant de demonstração do CORUJA.")
    token = auth["access_token"]
    user_id = int(auth["usuario"]["id"])
    scopes = api("GET", "/planejamento/scopes", token)
    corporate_ids = {scope["escopo_id"] for scope in scopes
                     if scope["nome"].casefold() == "corporativo" and scope["tipo"] == "empresa"}
    matches = [scope for scope in scopes if scope["nome"] == "TI" and scope["tipo"] == "filial"
               and scope["pai_escopo_id"] in corporate_ids]
    if not matches:
        matches = [scope for scope in scopes if scope["nome"].casefold() == "supperfrigo"
                   and scope["tipo"] == "empresa"]
    if len(matches) != 1:
        raise RuntimeError(f"Esperava um escopo para o planejamento de TI; encontrados {len(matches)}")
    scope = matches[0]
    plans = api("GET", "/planejamento/plans", token)
    matches = [plan for plan in plans if plan["ano"] == YEAR and plan["escopo_id"] == scope["escopo_id"]]
    if len(matches) > 1:
        raise RuntimeError("Há mais de um planejamento 2027 no escopo de TI; sincronização cancelada")
    if only_if_missing and matches:
        plan_id = int(matches[0]["planejamento_id"])
        detail = api("GET", f"/planejamento/plans/{plan_id}", token)
        if detail["objetivos"] or detail["swot"] or detail["retrospectiva"] or detail["metas"]:
            print(json.dumps({"planejamento_id": plan_id, "sincronizado": False,
                              "motivo": "O plano já possui registros."}, ensure_ascii=False, indent=2))
            return
    objectives, actions, swot, retrospective = read_workbook()
    if matches:
        plan_id = int(matches[0]["planejamento_id"])
    else:
        plan = api("POST", "/planejamento/plans", token, {
            "escopo_id": scope["escopo_id"], "ano": YEAR, "titulo": PLAN_TITLE,
        })
        plan_id = int(plan["planejamento_id"])

    detail = api("GET", f"/planejamento/plans/{plan_id}", token)
    if detail["escopo_id"] != scope["escopo_id"] or detail["ano"] != YEAR:
        raise RuntimeError("O planejamento selecionado não corresponde ao escopo de TI 2027")
    old_actions = [action for goal in detail["objetivos"] for action in goal["acoes"]]
    for action in old_actions:
        if action["status"] != "novo" or float(action["progresso_pct"]) != 0:
            raise RuntimeError(f"A ação '{action['o_que']}' tem andamento; sincronização cancelada para preservar o progresso")
        if any(task["status"] != "a_fazer" or float(task["progresso_pct"]) != 0 for task in action.get("tarefas", [])):
            raise RuntimeError(f"A ação '{action['o_que']}' tem tarefa atualizada; sincronização cancelada")
        if api("GET", f"/planejamento/actions/{action['acao_id']}/history", token):
            raise RuntimeError(f"A ação '{action['o_que']}' tem histórico; sincronização cancelada")

    # Save a reviewable copy of the plan before replacing the unstarted demo seed.
    backup_dir = STORAGE / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"plan_{plan_id}_before_spreadsheet_sync_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    backup_path.write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    with connection() as conn:
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("SELECT planejamento_id,status FROM pln_planejamento WHERE planejamento_id=%s FOR UPDATE", (plan_id,))
            plan_row = cur.fetchone()
            if not plan_row:
                raise RuntimeError("Planejamento não encontrado no banco local")
            cur.execute("SELECT 1 FROM pln_retrospectiva_confirmacao WHERE planejamento_id=%s", (plan_id,))
            if cur.fetchone() is not None:
                raise RuntimeError("A retrospectiva já foi confirmada. Sincronização cancelada.")
            cur.execute("SELECT objetivo_id,nome,progresso_pct FROM pln_objetivo WHERE planejamento_id=%s ORDER BY objetivo_id FOR UPDATE", (plan_id,))
            old_goals = cur.fetchall()
            if len(old_goals) not in (0, 6):
                raise RuntimeError(f"Esperava nenhum ou seis objetivos existentes; encontrados {len(old_goals)}")
            if any(float(goal["progresso_pct"]) != 0 for goal in old_goals):
                raise RuntimeError("Há objetivo com progresso registrado; sincronização cancelada")
            goal_ids = [int(goal["objetivo_id"]) for goal in old_goals]
            old_kpi_ids = [int(kpi["kpi_id"]) for goal in detail["objetivos"] for kpi in goal["kpis"]]
            if old_kpi_ids:
                placeholders = ",".join(["%s"] * len(old_kpi_ids))
                cur.execute(f"SELECT COUNT(*) AS n FROM pln_kpi_valor_periodo WHERE kpi_id IN ({placeholders})", tuple(old_kpi_ids))
                if int(cur.fetchone()["n"]) != 0:
                    raise RuntimeError("Há medições de KPI existentes; sincronização cancelada")

            if goal_ids:
                placeholders = ",".join(["%s"] * len(goal_ids))
                for goal_id in goal_ids:
                    registrar_avanco(cur, objetivo_id=goal_id, removida=True)
                cur.execute(f"DELETE FROM pln_acao_5w2h WHERE objetivo_id IN ({placeholders})", tuple(goal_ids))
                cur.execute(f"DELETE FROM pln_kpi WHERE objetivo_id IN ({placeholders})", tuple(goal_ids))
                cur.execute(f"DELETE FROM pln_objetivo_meta WHERE objetivo_id IN ({placeholders})", tuple(goal_ids))
            else:
                goal_ids = []

            for index, description in enumerate(objectives):
                name = description
                objective_description = (
                    "Objetivo importado da aba Objetivos da planilha oficial. "
                    "A planilha não define meta numérica de KPI; o indicador operacional acompanha a execução das ações."
                )
                if goal_ids:
                    goal_id = goal_ids[index]
                    cur.execute("UPDATE pln_objetivo SET nome=%s,descricao=%s WHERE objetivo_id=%s", (name, objective_description, goal_id))
                else:
                    cur.execute("INSERT INTO pln_objetivo (planejamento_id,nome,descricao,peso,criado_por) VALUES (%s,%s,%s,1,%s)",
                                (plan_id, name, objective_description, user_id))
                    goal_id = int(cur.lastrowid)
                    goal_ids.append(goal_id)

            cur.execute("UPDATE pln_planejamento SET titulo=%s WHERE planejamento_id=%s", (PLAN_TITLE, plan_id))
            cur.execute("DELETE FROM pln_swot WHERE planejamento_id=%s", (plan_id,))
            cur.execute("DELETE FROM pln_retrospectiva WHERE planejamento_id=%s", (plan_id,))

            kpi_ids = []
            for index, goal_id in enumerate(goal_ids):
                cur.execute(
                    "INSERT INTO pln_kpi (objetivo_id,nome,unidade,periodicidade,direcao,valor_meta,peso,origem_progresso,criado_por) "
                    "VALUES (%s,%s,'%', 'trimestral','maior_melhor',100,1,'execucao',%s)",
                    (goal_id, "Execução das ações — indicador operacional", user_id),
                )
                kpi_ids.append(int(cur.lastrowid))

            summaries = {goal_id: {quarter: [] for quarter in QUARTER_DATES} for goal_id in goal_ids}
            for action in actions:
                goal_id = goal_ids[action["objective_index"]]
                kpi_id = kpi_ids[action["objective_index"]]
                cur.execute(
                    "INSERT INTO pln_acao_5w2h (objetivo_id,kpi_id,o_que,por_que,onde,quando_inicio,quando_fim,responsavel_texto,como,custo_previsto,despesa_prevista,progresso_pct,status,criado_por) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,0,'novo',%s)",
                    (goal_id, kpi_id, action["title"], action["why"], action["where"], action["start"], action["end"],
                     action["owners"], action["how"], action["cost"], user_id),
                )
                registrar_avanco(cur, acao_id=cur.lastrowid)
                summaries[goal_id][action["quarter"]].append(action["title"])

            for goal_id in goal_ids:
                for quarter_num, quarter in enumerate(QUARTER_DATES, start=1):
                    content = "; ".join(summaries[goal_id][quarter])
                    if len(content) > 250:
                        content = content[:247].rsplit(" ", 1)[0] + "..."
                    cur.execute(
                        "INSERT INTO pln_objetivo_trimestre (objetivo_id,trimestre,descricao_entrega,progresso_pct,criado_por) "
                        "VALUES (%s,%s,%s,0,%s) ON DUPLICATE KEY UPDATE descricao_entrega=VALUES(descricao_entrega),progresso_pct=0",
                        (goal_id, quarter_num, content or "Sem ação trimestral cadastrada na fonte.", user_id),
                    )

            for quadrant, description in swot:
                cur.execute("INSERT INTO pln_swot (planejamento_id,quadrante,categoria,descricao,impacto,criado_por) VALUES (%s,%s,%s,%s,NULL,%s)",
                            (plan_id, quadrant, "SWOT — planilha 2027", description, user_id))
            for kind, initiative, status in retrospective:
                cur.execute("INSERT INTO pln_retrospectiva (planejamento_id,tipo,descricao,indicador,valor,unidade,criado_por) VALUES (%s,%s,%s,%s,NULL,NULL,%s)",
                            (plan_id, kind, initiative, f"Status em 2026: {status}", user_id))

            cur.execute("UPDATE pln_kpi k SET k.progresso_pct=COALESCE((SELECT AVG(a.progresso_pct) FROM pln_acao_5w2h a WHERE a.kpi_id=k.kpi_id),0) WHERE k.kpi_id IN (" + ",".join(["%s"] * len(kpi_ids)) + ")", tuple(kpi_ids))
            cur.execute("UPDATE pln_objetivo SET progresso_pct=0 WHERE planejamento_id=%s", (plan_id,))
            for goal_id, kpi_id in zip(goal_ids, kpi_ids, strict=True):
                registrar_avanco_objetivo(cur, goal_id, kpi_id)
                registrar_avanco_objetivo(cur, goal_id)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()

    final = api("GET", f"/planejamento/plans/{plan_id}", token)
    counts = {
        "planejamento_id": plan_id,
        "titulo": final["titulo"],
        "escopo": scope["nome"],
        "ano": YEAR,
        "objetivos": len(final["objetivos"]),
        "kpis": sum(len(goal["kpis"]) for goal in final["objetivos"]),
        "acoes_5w2h": sum(len(goal["acoes"]) for goal in final["objetivos"]),
        "swot": len(final["swot"]),
        "retrospectiva_2026": len(final["retrospectiva"]),
        "custo_previsto_total_brl": str(sum((action["cost"] for action in actions), Decimal("0.00"))),
        "backup_pre_sync": str(backup_path),
    }
    print(json.dumps(counts, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only-if-missing", action="store_true", help="carrega o plano apenas quando ainda não existir")
    main(only_if_missing=parser.parse_args().only_if_missing)
