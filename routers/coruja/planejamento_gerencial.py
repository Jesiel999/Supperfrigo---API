from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo


FUSO_PLANEJAMENTO = ZoneInfo("America/Sao_Paulo")


def intervalos(inicio, fim, granularidade):
    while inicio <= fim:
        if granularidade == "semana":
            limite = inicio + timedelta(days=6 - inicio.weekday())
        elif granularidade == "mes":
            limite = inicio.replace(day=monthrange(inicio.year, inicio.month)[1])
        elif granularidade == "trimestre":
            mes = ((inicio.month - 1) // 3 + 1) * 3
            limite = date(inicio.year, mes, monthrange(inicio.year, mes)[1])
        elif granularidade == "ano":
            limite = date(inicio.year, 12, 31)
        else:
            limite = inicio
        limite = min(limite, fim)
        yield inicio, limite
        inicio = limite + timedelta(days=1)


def limite_utc(dia):
    local = datetime.combine(dia + timedelta(days=1), time.min, FUSO_PLANEJAMENTO)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def registrar_avanco(cur, *, acao_id=None, objetivo_id=None, removida=False):
    campo, valor = ("a.acao_id", acao_id) if acao_id is not None else ("a.objetivo_id", objetivo_id)
    cur.execute(
        f"""INSERT INTO pln_acao_avanco
                 (planejamento_id,acao_id,responsavel,progresso_pct,removida,registrado_em)
             SELECT o.planejamento_id,a.acao_id,COALESCE(NULLIF(TRIM(a.responsavel_texto),''),'A definir'),
                    a.progresso_pct,%s,UTC_TIMESTAMP(6)
               FROM pln_acao_5w2h a JOIN pln_objetivo o USING (objetivo_id) WHERE {campo}=%s""",
        (removida, valor),
    )


def registrar_avanco_objetivo(cur, objetivo_id, kpi_id=None):
    if kpi_id is None:
        cur.execute("SELECT progresso_pct, NULL AS valor_atual FROM pln_objetivo WHERE objetivo_id=%s", (objetivo_id,))
    else:
        cur.execute("SELECT progresso_pct,valor_atual FROM pln_kpi WHERE objetivo_id=%s AND kpi_id=%s", (objetivo_id, kpi_id))
    atual = cur.fetchone()
    if atual is None:
        return
    cur.execute(
        """SELECT progresso_pct,valor_atual FROM pln_objetivo_kpi_avanco
           WHERE objetivo_id=%s AND kpi_id <=> %s AND origem='registro'
           ORDER BY evento_id DESC LIMIT 1""", (objetivo_id, kpi_id),
    )
    if cur.fetchone() != atual:
        cur.execute(
            """INSERT INTO pln_objetivo_kpi_avanco (objetivo_id,kpi_id,progresso_pct,valor_atual,registrado_em)
               VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
            (objetivo_id, kpi_id, atual["progresso_pct"], atual["valor_atual"]),
        )


def calcular_serie(eventos, inicio, fim, granularidade, filtros, agrupar):
    eventos = iter(eventos)
    evento = next(eventos, None)
    atuais = {}
    serie = []
    grupos = {}
    for primeiro, ultimo in intervalos(inicio, fim, granularidade):
        limite = limite_utc(ultimo)
        while evento and evento["registrado_em"] < limite:
            if evento["removida"]:
                atuais.pop(evento["acao_id"], None)
            else:
                atuais[evento["acao_id"]] = evento
            evento = next(eventos, None)

        grupos = defaultdict(list)
        valores = []
        for acao in atuais.values():
            if any(acao.get(campo) != valor for campo, valor in filtros.items()):
                continue
            grupo = acao.get(agrupar) or "Sem classificação"
            valores.append(acao["progresso_pct"])
            grupos[grupo].append(acao["progresso_pct"])
        serie.append({"inicio": primeiro, "fim": ultimo, **resumir_avanco(valores)})

    return serie, [{"nome": grupo, **resumir_avanco(valores)} for grupo, valores in sorted(grupos.items())]


def resumir_avanco(valores):
    return {"acoes": len(valores), "concluidas": sum(v >= 100 for v in valores),
            "progresso_pct": round(sum(valores) / len(valores), 2) if valores else None}


def periodos_meta(ano, meta_anual, trimestres, realizados, granularidade):
    metas = {linha["trimestre"]: linha["valor_meta"] for linha in trimestres}
    anteriores = {linha["trimestre"]: linha["valor_realizado"] for linha in trimestres}
    lancamentos = {date(ano, mes, monthrange(ano, mes)[1]): valor for mes, valor in realizados.items()}
    trimestres_com_mes = {(dia.month - 1) // 3 + 1 for dia in lancamentos}
    legados = {
        date(ano, q * 3, monthrange(ano, q * 3)[1]): valor for q, valor in anteriores.items()
        if valor is not None and q not in trimestres_com_mes
    }

    # Distribui com precisão acumulada para os períodos menores somarem o valor do trimestre.
    diaria = {}
    for q, valor in metas.items():
        comeco = date(ano, q * 3 - 2, 1)
        fim = date(ano, q * 3, monthrange(ano, q * 3)[1])
        dias = (fim - comeco).days + 1
        anterior = Decimal(0)
        for indice in range(dias):
            atual = (valor * (indice + 1) / dias).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            diaria[comeco + timedelta(days=indice)] = atual - anterior
            anterior = atual

    resultado = []
    for inicio, fim in intervalos(date(ano, 1, 1), date(ano, 12, 31), granularidade):
        previsto = meta_anual if granularidade == "ano" else sum(
            diaria.get(inicio + timedelta(days=i), Decimal(0)) for i in range((fim - inicio).days + 1)
        )
        valores = [valor for dia, valor in lancamentos.items() if inicio <= dia <= fim]
        valores_legados = [valor for dia, valor in legados.items() if inicio <= dia <= fim]
        if granularidade in {"trimestre", "ano"}:
            valores.extend(valores_legados)
        legado_no_mes = granularidade == "mes" and any(
            (dia.month - 1) // 3 == (inicio.month - 1) // 3 for dia in legados
        )
        resultado.append({"inicio": inicio, "fim": fim, "valor_meta": previsto,
                          "valor_realizado": sum(valores) if valores else None,
                          "realizado_trimestral_anterior": bool(valores_legados) or legado_no_mes})
    return resultado
