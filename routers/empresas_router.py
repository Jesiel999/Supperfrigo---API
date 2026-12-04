from fastapi import APIRouter, Depends
from database.mysql_connection import connection_mysql
from auth.router import get_current_user
from pydantic import BaseModel, ConfigDict

router = APIRouter()
api_router = APIRouter(prefix="/api")

class Empresa(BaseModel):
    codigo_empresa: int
    nome_empresa: str

class EmpresasResponse(BaseModel):
    total: int
    empresas: list[Empresa]

@router.get("", response_model=EmpresasResponse)
@router.get("/", response_model=EmpresasResponse, include_in_schema=False)
@api_router.get("/empresas-admin", response_model=EmpresasResponse)
def listar_empresas(current_user: dict = Depends(get_current_user)):
    """Todas as empresas do dim_empresa, sem filtro nenhum.
    Usado pela tela de admin para escolher o que conceder a cada usuário.
    """
    conn = connection_mysql()
    cursor = conn.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT codigo_empresa, nome_empresa FROM dim_empresa ORDER BY codigo_empresa ASC"
        )
        empresas = cursor.fetchall()
        return EmpresasResponse(total=len(empresas), empresas=empresas)
    finally:
        cursor.close()
        conn.close()


