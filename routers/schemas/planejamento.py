from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints


class PlanCreate(BaseModel):
    escopo_id: int
    ano: int = Field(ge=2000, le=2200)
    titulo: str = Field(min_length=3, max_length=180)


class GoalCreate(BaseModel):
    nome: str = Field(min_length=3, max_length=180)
    descricao: str | None = None
    peso: Decimal = Field(default=Decimal("1"), gt=0)


class TaskCreate(BaseModel):
    nome: str = Field(min_length=2, max_length=180)
    vencimento: date | None = None


class KpiCreate(BaseModel):
    nome: str = Field(min_length=2, max_length=150)
    unidade: str = Field(min_length=1, max_length=40)
    periodicidade: Literal["semanal", "mensal", "trimestral", "anual"]
    direcao: Literal["maior_melhor", "menor_melhor", "faixa"] = "maior_melhor"
    valor_meta: Decimal
    peso: Decimal = Field(default=Decimal("1"), gt=0)
    origem_progresso: Literal["medicao", "execucao"] = "medicao"


class ActionCreate(BaseModel):
    kpi_id: int | None = None
    o_que: str = Field(min_length=2)
    por_que: str = Field(min_length=2)
    onde: str = Field(min_length=1, max_length=255)
    quando_inicio: date
    quando_fim: date
    responsavel_texto: str = Field(min_length=1, max_length=255)
    como: str = Field(min_length=2)
    custo_previsto: Decimal = Field(default=Decimal("0"), ge=0)
    despesa_prevista: Decimal = Field(default=Decimal("0"), ge=0)


class ActionActualUpdate(BaseModel):
    custo_realizado: Decimal | None = Field(default=None, ge=0)
    despesa_realizada: Decimal | None = Field(default=None, ge=0)


class ActionExtension(BaseModel):
    prazo_anterior: date
    novo_prazo: date
    motivo: str = Field(min_length=2, max_length=1000)


class KpiMeasurement(BaseModel):
    periodo_inicio: date
    periodo_fim: date
    valor_realizado: Decimal
    observacao: str | None = None


class TargetCreate(BaseModel):
    nome: str = Field(min_length=2, max_length=160)
    tipo: Literal["receita", "operacional", "outro"]
    unidade: str = Field(min_length=1, max_length=40)
    valor_anual: Decimal
    trimestres: list[Decimal] = Field(min_length=4, max_length=4)


class TargetActual(BaseModel):
    valor_realizado: Decimal


class TargetMonthActual(TargetActual):
    substituir_trimestre_anterior: bool = False


class GoalQuarterUpdate(BaseModel):
    progresso_pct: Decimal = Field(ge=0, le=100)
    descricao_entrega: str | None = None


class GoalTargetLink(BaseModel):
    peso_contribuicao: Decimal = Field(default=Decimal("1"), gt=0)


class SwotCreate(BaseModel):
    quadrante: Literal["forca", "fraqueza", "oportunidade", "ameaca"]
    descricao: str = Field(min_length=2)
    categoria: str | None = None
    impacto: int | None = Field(default=None, ge=1, le=5)


class RetrospectiveUpdate(BaseModel):
    tipo: Literal["falha", "sucesso", "em_andamento"]
    descricao: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2)]


class RetrospectiveCreate(RetrospectiveUpdate):
    indicador: str | None = None
    valor: Decimal | None = None
    unidade: str | None = None


class TaskUpdate(BaseModel):
    status: Literal["a_fazer", "em_andamento", "bloqueada", "concluida", "cancelada"] | None = None
    progresso_pct: Decimal | None = Field(default=None, ge=0, le=100)


class GoalResponse(BaseModel):
    objetivo_id: int
    nome: str
    descricao: str | None
    progresso_pct: Decimal
    status: str
