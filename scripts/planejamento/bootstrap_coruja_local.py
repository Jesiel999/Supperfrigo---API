"""Prepare o schema local coruja_bi_local a partir das definições do repositório."""

import argparse
import base64
import json
import os
import re
from pathlib import Path

import mysql.connector
from passlib.hash import pbkdf2_sha256

from configurar_estrutura_grupo import configure


ROOT = Path(__file__).resolve().parents[3]
SCHEMA = "coruja_bi_local"


def run_sql(cur, source):
    cur.execute(source)
    while True:
        if cur.with_rows:
            cur.fetchall()
        if not cur.nextset():
            break


def apply_sql(cur, path):
    run_sql(cur, path.read_text(encoding="utf-8-sig"))


def create_views(cur, path):
    source = path.read_text(encoding="utf-8-sig").replace("FROM plt_tenant;", "FROM tenant;")
    source = source.replace("q.empresa_id as id_empresa", "q.codigo_empresa AS id_empresa")
    pending = {}
    for statement, name in re.findall(
        r"(?ims)^(CREATE OR REPLACE[^\n]+ VIEW `?(\w+)`?\s+AS\b.*?;)[ \t]*$", source
    ):
        # The repository includes a second, incomplete definition of the receipts fact.
        pending.setdefault(name, statement)
    while pending:
        waiting = {}
        for name, statement in pending.items():
            try:
                cur.execute(statement)
            except mysql.connector.Error as err:
                if err.errno == 1146:
                    waiting[name] = statement
                else:
                    if name in {"dim_empresa", "dim_tenant"}:
                        raise
                    print(f"Visão de BI indisponível no schema local: {name} ({err.msg})")
        if len(waiting) == len(pending):
            print(f"Visões de BI com dependências ausentes: {', '.join(waiting)}")
            return
        pending = waiting


def restore_ti(cur, snapshot):
    cur.execute("""SELECT p.planejamento_id,p.criado_por FROM pln_planejamento p
                 JOIN pln_escopo t USING (escopo_id) JOIN pln_escopo c ON c.escopo_id=t.pai_escopo_id
                WHERE p.tenant_id=1 AND p.ano=2027 AND t.nome='TI' AND c.nome='Corporativo'""")
    plan = cur.fetchone()
    plan_id, actor = plan["planejamento_id"], plan["criado_por"]
    cur.execute("SELECT 1 FROM pln_objetivo WHERE planejamento_id=%s LIMIT 1", (plan_id,))
    if cur.fetchone():
        return None
    data = json.loads(snapshot.read_text(encoding="utf-8-sig"))
    if data["ano"] != 2027 or " de ti " not in data["titulo"].casefold() or data["metas"]:
        raise ValueError("Selecione a cópia local do plano de TI 2027 sem metas financeiras.")
    cur.execute("UPDATE pln_planejamento SET titulo=%s,status=%s WHERE planejamento_id=%s",
                (data["titulo"], data["status"], plan_id))

    def insert(table, parent, row, fields):
        values = {**parent, **{field: row[field] for field in fields.split()}, "criado_por": actor}
        markers = ",".join(["%s"] * len(values))
        cur.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({markers})", tuple(values.values()))
        return cur.lastrowid

    for factor in data["swot"]:
        insert("pln_swot", {"planejamento_id": plan_id}, factor, "quadrante categoria descricao impacto")
    for retro in data["retrospectiva"]:
        insert("pln_retrospectiva", {"planejamento_id": plan_id}, retro, "tipo descricao indicador valor unidade")
    for goal in data["objetivos"]:
        goal_id = insert("pln_objetivo", {"planejamento_id": plan_id}, goal, "nome descricao peso status")
        kpi_ids = {}
        for kpi in goal["kpis"]:
            kpi_ids[kpi["kpi_id"]] = insert("pln_kpi", {"objetivo_id": goal_id}, kpi,
                "nome unidade periodicidade direcao valor_meta valor_atual progresso_pct origem_progresso")
        cur.execute("""UPDATE pln_objetivo SET progresso_pct=(
            SELECT COALESCE(AVG(progresso_pct),0) FROM pln_kpi WHERE objetivo_id=%s
            ) WHERE objetivo_id=%s""", (goal_id, goal_id))
        for action in goal["acoes"]:
            action_id = insert("pln_acao_5w2h", {"objetivo_id": goal_id, "kpi_id": kpi_ids.get(action["kpi_id"])},
                action, "o_que por_que onde quando_inicio quando_fim responsavel_texto como status progresso_pct "
                        "custo_previsto custo_realizado despesa_prevista despesa_realizada")
            for order, task in enumerate(action["tarefas"], start=1):
                insert("pln_tarefa", {"acao_id": action_id, "ordem": order}, task, "nome status progresso_pct vencimento")
    cover = data.get("capa")
    return (plan_id, base64.b64decode(cover.split(",", 1)[1], validate=True)) if cover else None


def bootstrap(cur):
    cur.execute(f"CREATE DATABASE IF NOT EXISTS {SCHEMA} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    cur.execute(f"USE {SCHEMA}")
    cur.execute("SELECT 1 FROM information_schema.tables WHERE table_schema=%s AND table_name='coruja_local_instalacao'", (SCHEMA,))
    if cur.fetchone():
        cur.execute("SELECT id FROM coruja_local_instalacao WHERE id=1")
        if cur.fetchone():
            return False
    bd = ROOT / "BD" / "database"
    cur.execute("SET SESSION foreign_key_checks=0")
    tables = [*sorted((bd / "tenant").glob("*.sql")), bd / "bi" / "001 - bronze - silver .sql"]
    for path in tables:
        definitions = re.findall(r"(?ims)^CREATE TABLE\b.*?;[ \t]*$", path.read_text(encoding="utf-8-sig"))
        if not definitions:
            raise ValueError(f"Definição de tabela ausente em {path.name}")
        for ddl in definitions:
            cur.execute(re.sub(r"(?i)^CREATE TABLE\s+(?!IF NOT EXISTS)", "CREATE TABLE IF NOT EXISTS ", ddl))
    cur.execute("SET SESSION foreign_key_checks=1")
    create_views(cur, bd / "bi" / "002 - gold.sql")

    planning = bd / "planejamento"
    ddl = re.sub(r"(?im)^CREATE TABLE (?!IF NOT EXISTS)", "CREATE TABLE IF NOT EXISTS ",
                 (planning / "001_planejamento.sql").read_text(encoding="utf-8-sig"))
    run_sql(cur, ddl)
    for name in ("004_demo_ready.sql", "005_coruja_menu.sql", "008_retrospectiva_em_andamento.sql",
                 "009_estrutura_planejamento.sql"):
        apply_sql(cur, planning / name)
    cur.execute("INSERT IGNORE INTO tenant (id,nome,slug) VALUES (1,'CORUJA Local','coruja-local')")
    for user_id, username, name, admin, env in (
        (1, "admin.local", "Administrador Local", 1, "CORUJA_LOCAL_ADMIN_PASSWORD"),
        (2, "filial.local", "Teste Giiro TRA", 0, "CORUJA_LOCAL_BRANCH_PASSWORD"),
    ):
        cur.execute("INSERT IGNORE INTO perfil (id,tenant_id,nome,is_admin) VALUES (%s,1,%s,%s)",
                    (user_id, "Administrador local" if admin else "Filial local", admin))
        cur.execute("""INSERT IGNORE INTO usuarios (id,username,nome,email,hashed_password,perfil_id)
                    VALUES (%s,%s,%s,%s,%s,%s)""",
                    (user_id, username, name, f"{username}@coruja.local", pbkdf2_sha256.hash(os.environ[env]), user_id))
        cur.execute("""INSERT INTO usuario_tenant (usuario_id,tenant_id,perfil_id)
                    SELECT %s,1,%s WHERE NOT EXISTS (SELECT 1 FROM usuario_tenant WHERE usuario_id=%s AND tenant_id=1)""",
                    (user_id, user_id, user_id))
        cur.execute("""INSERT IGNORE INTO perfil_permissao (perfil_id,permissao_id)
            SELECT %s,p.id FROM permissao p JOIN modulo m ON m.id=p.modulo_id
            WHERE m.codigo='planejamento_anual' AND p.codigo IN ('visualizar','criar','editar')""", (user_id,))
    configure(cur, 1, 1, 2027)
    cur.execute("""INSERT IGNORE INTO pln_usuario_escopo (usuario_id,escopo_id,pode_editar,criado_por)
                   SELECT 2,escopo_id,1,1 FROM pln_escopo WHERE tenant_id=1 AND nome='Giiro TRA'""")
    cur.execute("""INSERT IGNORE INTO slv_empresa (codigo_empresa,nome_empresa,nome_fantasia)
                   SELECT escopo_id,nome,nome FROM pln_escopo WHERE tenant_id=1 AND tipo='filial'""")
    cur.execute("""INSERT INTO usuario_empresa (usuario_id,tenant_id,codigo_empresa,nome_empresa)
        SELECT 1,1,codigo_empresa,nome_empresa FROM slv_empresa e WHERE NOT EXISTS (
            SELECT 1 FROM usuario_empresa ue WHERE ue.usuario_id=1 AND ue.codigo_empresa=e.codigo_empresa)
        UNION ALL
        SELECT 2,1,codigo_empresa,nome_empresa FROM slv_empresa e WHERE e.nome_empresa='Giiro TRA' AND NOT EXISTS (
            SELECT 1 FROM usuario_empresa ue WHERE ue.usuario_id=2 AND ue.codigo_empresa=e.codigo_empresa)""")
    cur.execute("CREATE TABLE IF NOT EXISTS coruja_local_instalacao (id TINYINT PRIMARY KEY)")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copia-ti", type=Path)
    args = parser.parse_args()
    with mysql.connector.connect(host="127.0.0.1", port=3309, user="root",
                                 password=os.environ["CORUJA_LOCAL_ROOT_PASSWORD"], charset="utf8mb4") as conn:
        with conn.cursor(dictionary=True) as cur:
            first_run = bootstrap(cur)
            cur.execute("CREATE USER IF NOT EXISTS 'coruja_local'@'127.0.0.1' IDENTIFIED BY %s", (os.environ["DB_PASSWORD"],))
            cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.* TO 'coruja_local'@'127.0.0.1'")
            cover = restore_ti(cur, args.copia_ti) if first_run and args.copia_ti else None
            if cover:
                plan_id, content = cover
                folder = Path(os.environ["CORUJA_PLANEJAMENTO_STORAGE"]) / "covers" / "1"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"{plan_id}.jpg").write_bytes(content)
            if first_run:
                cur.execute("INSERT IGNORE INTO coruja_local_instalacao VALUES (1)")
        conn.commit()
    print(f"Base {SCHEMA} pronta em 127.0.0.1:3309.")


if __name__ == "__main__":
    main()
