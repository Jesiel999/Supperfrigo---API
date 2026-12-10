import os

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt

from auth.router import get_current_user
from config.settings import SECRET_KEY, ALGORITHM
from database.planejamento import cursor


oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")


async def current_user(token: str = Depends(oauth2)) -> dict:
    """Use the CORUJA runtime's JWT validation and tenant-aware identity."""
    if os.getenv("DEMO_MODE", "0").lower() in {"1", "true", "yes"}:
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        except JWTError:
            raise HTTPException(status_code=401, detail="Token inválido ou expirado")
        username, tenant_id = payload.get("sub"), payload.get("tenant_id")
        with cursor() as (_, cur):
            cur.execute("""SELECT u.id,u.username,u.nome,u.ativo,p.is_admin,p.nome AS perfil_nome
                             FROM usuarios u JOIN perfil p ON p.id=u.perfil_id
                            WHERE u.username=%s AND p.tenant_id=%s AND p.ativo=1""", (username, tenant_id))
            user = cur.fetchone()
        if not user or not user["ativo"]:
            raise HTTPException(status_code=401, detail="Usuário inativo ou inexistente")
        user["tenant_id"] = int(tenant_id)
    else:
        user = await get_current_user(token)
    if not user.get("id") or not user.get("tenant_id"):
        raise HTTPException(status_code=401, detail="Sessão sem usuário ou tenant")
    perfil = (user.get("perfil_nome") or "").strip().casefold()
    return {**user, "is_diretor": perfil == "diretor", "is_gestao_geral": perfil in {"gestão geral", "gestao geral"}}


def require_scope(user: dict, scope_id: int, *, write: bool = False) -> None:
    if user["is_admin"] or user.get("is_diretor") or user.get("is_gestao_geral"):
        with cursor() as (_, cur):
            cur.execute(
                "SELECT escopo_id FROM pln_escopo WHERE escopo_id=%s AND tenant_id=%s AND ativo=1",
                (scope_id, user["tenant_id"]),
            )
            if cur.fetchone():
                return
        raise HTTPException(status_code=404, detail="Escopo não encontrado")

    with cursor() as (_, cur):
        cur.execute(
            """WITH RECURSIVE caminho AS (
                     SELECT escopo_id, pai_escopo_id FROM pln_escopo
                      WHERE escopo_id=%s AND tenant_id=%s AND ativo=1
                     UNION ALL
                     SELECT pai.escopo_id, pai.pai_escopo_id
                       FROM pln_escopo pai JOIN caminho f ON pai.escopo_id=f.pai_escopo_id
                      WHERE pai.tenant_id=%s AND pai.ativo=1
                 )
                 SELECT COUNT(*) AS vinculos, MAX(us.pode_editar) AS pode_editar
                   FROM caminho c JOIN pln_usuario_escopo us ON us.escopo_id=c.escopo_id
                  WHERE us.usuario_id=%s""",
            (scope_id, user["tenant_id"], user["tenant_id"], user["id"]),
        )
        grant = cur.fetchone()
    if not grant or not grant["vinculos"] or (write and not grant["pode_editar"]):
        raise HTTPException(status_code=403, detail="Sem acesso ao escopo solicitado")
