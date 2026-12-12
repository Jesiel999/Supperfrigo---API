"""Apply only the planning demo migration against the test database."""
import os
import re
from pathlib import Path

import mysql.connector

if os.getenv("DB_NAME") != "coruja_bi_test":
    raise SystemExit("Safety stop: migrations require DB_NAME=coruja_bi_test")

directory = Path(__file__).resolve().parents[3] / "BD" / "database" / "planejamento"
conn = mysql.connector.connect(
    host=os.environ["DB_HOST"], port=int(os.getenv("DB_PORT", "3309")),
    user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
    database="coruja_bi_test", charset="utf8mb4", autocommit=False,
)
try:
    cur = conn.cursor()
    cur.execute("""SELECT 1 FROM information_schema.tables
                   WHERE table_schema=DATABASE() AND table_name='pln_retrospectiva_confirmacao'""")
    migrations = ["004_demo_ready.sql", "005_coruja_menu.sql"]
    if cur.fetchone() is None:
        # As cargas históricas que reescrevem retrospectivas rodam antes de habilitar a confirmação.
        migrations.extend(("006_retrospectiva_falha_sucesso.sql", "007_remover_retrospectiva_ti_2027.sql",
                           "008_retrospectiva_em_andamento.sql"))
    migrations.extend(("009_estrutura_planejamento.sql", "011_confirmacao_retrospectiva.sql",
                       "012_metas_e_historico_gerencial.sql", "013_historico_objetivos_kpis.sql"))
    for migration in migrations:
        sql_path = directory / migration
        sql = re.sub(r"(?m)^\s*--.*(?:\n|$)", "", sql_path.read_text(encoding="utf-8"))
        for statement in sql.split(";"):
            statement = statement.strip()
            if statement:
                cur.execute(statement)
    conn.commit()
    cur.close()
    print("Planejamento local: migrações aplicadas em coruja_bi_test.")
finally:
    conn.close()
