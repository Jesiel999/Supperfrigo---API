"""Set up the planning demo identity for the integrated CORUJA login.

Only targets coruja_bi_test. Reuses the generated local demo password and
stores a normal password hash so the shared login can authenticate the test accounts.
"""
from __future__ import annotations

import os
from pathlib import Path

import mysql.connector
import requests
from dotenv import dotenv_values
from passlib.context import CryptContext


ROOT = Path(__file__).resolve().parent
DEMO_ENV = ROOT / ".env.demo"
pwd_context = CryptContext(schemes=["bcrypt", "pbkdf2_sha256"], deprecated="auto")


def main() -> None:
    if os.getenv("DB_NAME") != "coruja_bi_test":
        raise SystemExit("Safety stop: DB_NAME must be coruja_bi_test")

    demo_password = dotenv_values(DEMO_ENV).get("DEMO_PASSWORD")
    if not demo_password:
        raise SystemExit("Local demo password is missing; run bootstrap_demo.py first")

    db = mysql.connector.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "3309")),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        database="coruja_bi_test",
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        cur = db.cursor(dictionary=True)
        cur.execute(
            """SELECT u.id, u.username, u.perfil_id, p.tenant_id, p.is_admin
               FROM usuarios u
               JOIN perfil p ON p.id=u.perfil_id
               JOIN tenant t ON t.id=p.tenant_id
               WHERE t.slug='demo-planejamento-local' AND t.ativo=1
                 AND u.username IN ('demo-admin', 'demo-supervisor')
                 AND u.ativo=1 AND p.ativo=1"""
        )
        users = {row["username"]: row for row in cur.fetchall()}
        if not users.get("demo-admin", {}).get("is_admin"):
            raise SystemExit("Expected local demo-admin with admin profile was not found")
        if "demo-supervisor" not in users or users["demo-supervisor"]["is_admin"]:
            raise SystemExit("Expected local demo-supervisor with restricted profile was not found")

        for user in users.values():
            cur.execute(
                "SELECT usuario_id FROM usuario_tenant WHERE usuario_id=%s AND tenant_id=%s AND ativo=1 LIMIT 1",
                (user["id"], user["tenant_id"]),
            )
            if not cur.fetchone():
                raise SystemExit(f"{user['username']} has no active membership in the test tenant")

        cur.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_schema=DATABASE() AND table_name='dim_empresa'"
        )
        if not cur.fetchone():
            cur.execute(
                """CREATE ALGORITHM=UNDEFINED SQL SECURITY INVOKER VIEW dim_empresa AS
                   SELECT codigo_empresa, nome_empresa, razao_social, nome_fantasia,
                          cnpj, ie, endereco, bairro, cidade, uf, cep, telefone
                   FROM slv_empresa"""
            )

        for user in users.values():
            cur.execute(
                "UPDATE usuarios SET hashed_password=%s WHERE id=%s",
                (pwd_context.hash(demo_password, scheme="pbkdf2_sha256"), user["id"]),
            )
            cur.execute("""INSERT IGNORE INTO perfil_permissao (perfil_id, permissao_id)
                   SELECT %s, p.id FROM permissao p JOIN modulo m ON m.id=p.modulo_id
                    WHERE m.codigo='planejamento_anual' AND p.codigo='visualizar'""", (user["perfil_id"],))
        db.commit()
        cur.close()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    origin = os.getenv("PLANEJAMENTO_API", "http://127.0.0.1:8000").rstrip("/")
    for username, expected in users.items():
        response = requests.post(f"{origin}/auth/login",
                                 data={"username": username, "password": demo_password}, timeout=10)
        if response.status_code != 200:
            raise SystemExit(f"Integrated CORUJA login failed for {username} (HTTP {response.status_code})")
        user = response.json().get("usuario", {})
        if user.get("username") != username or user.get("tenant_id") != expected["tenant_id"]:
            raise SystemExit("Integrated login returned an unexpected demo identity")
    print("Login do CORUJA validado para as contas de coruja_bi_test.")


if __name__ == "__main__":
    main()
