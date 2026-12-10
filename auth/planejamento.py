from fastapi import Depends, HTTPException

from auth.router import get_current_user
from database.planejamento import cursor


def current_user(user: dict = Depends(get_current_user)) -> dict:
    if not user.get("id") or not user.get("tenant_id"):
        raise HTTPException(status_code=401, detail="Sessão sem usuário ou tenant")
    permissions = (user.get("permissoes") or {}).get("planejamento_anual") or []
    if not user["is_admin"] and "visualizar" not in permissions:
        raise HTTPException(status_code=403, detail="Seu perfil não tem acesso ao Planejamento Anual.")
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
