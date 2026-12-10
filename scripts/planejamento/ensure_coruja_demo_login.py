"""Set up the planning demo identity for the integrated CORUJA login.

Only targets coruja_bi_test. Reuses the generated local demo password and
stores a normal password hash so API/auth/login can authenticate demo-admin.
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
            """SELECT u.id, u.perfil_id, p.tenant_id, p.is_admin, t.slug
               FROM usuarios u
               JOIN perfil p ON p.id=u.perfil_id
               JOIN tenant t ON t.id=p.tenant_id
               WHERE u.username='demo-admin'"""
        )
        user = cur.fetchone()
        if not user or user["slug"] != "demo-planejamento-local" or not user["is_admin"]:
            raise SystemExit("Expected local demo-admin with admin profile was not found")

        cur.execute(
            "SELECT usuario_id FROM usuario_tenant WHERE usuario_id=%s AND tenant_id=%s AND ativo=1",
            (user["id"], user["tenant_id"]),
        )
        if not cur.fetchone():
            raise SystemExit("Local demo-admin has no active tenant membership")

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

        cur.execute(
            "UPDATE usuarios SET hashed_password=%s WHERE id=%s",
            (pwd_context.hash(demo_password), user["id"]),
        )
        db.commit()
        cur.close()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    response = requests.post(
        "http://127.0.0.1:8000/auth/login",
        data={"username": "demo-admin", "password": demo_password},
        timeout=10,
    )
    if response.status_code != 200:
        raise SystemExit(f"Integrated CORUJA login validation failed (HTTP {response.status_code})")
    user = response.json().get("usuario", {})
    if user.get("username") != "demo-admin" or not user.get("is_admin"):
        raise SystemExit("Integrated login returned an unexpected demo identity")
    print("Local integrated login validated: demo-admin / coruja_bi_test")


if __name__ == "__main__":
    main()
