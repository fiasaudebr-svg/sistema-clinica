"""
Números da gestão (painel do administrador).

Cada indicador tem UMA definição, escrita em DEFINICOES e mostrada na tela,
para que todo mundo leia o mesmo número do mesmo jeito.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Count, Min, Q, Sum
from django.utils import timezone

from .models import (
    Agendamento, BloqueioAgenda, Cobranca, Convenio, Evolucao, Guia, HorarioAtendimento, ItemGuia, ListaEspera,
    PesquisaSatisfacao, Profissional,
)

ZERO = Decimal("0")

DEFINICOES = [
    ("Atendimentos", "Agendamentos com situação Atendido e data dentro do período."),
    ("Comparecimento", "Atendidos ÷ (atendidos + faltas). Cancelados não entram na conta."),
    ("Faltas", "Faltas ÷ (atendidos + faltas)."),
    ("Cancelamentos", "Cancelados ÷ todos os agendamentos do período."),
    ("Ocupação da agenda", "Minutos marcados (exceto cancelados) ÷ minutos disponíveis na grade de horários "
                           "dos profissionais no período, descontando bloqueios (férias, folgas)."),
    ("Produção", "Valor do que foi atendido no período: guias de convênio pela data do atendimento + "
                 "cobranças particulares pela data do atendimento (pagas ou não)."),
    ("Recebido", "Dinheiro que entrou no período: valor pago das guias com retorno do convênio no período + "
                 "cobranças particulares pagas no período."),
    ("Glosa", "Valor glosado ÷ valor cobrado, nas guias com retorno do convênio no período."),
    ("A receber (convênios)", "Hoje: guias já enviadas ao convênio (em lote, enviadas, em recurso) ainda sem pagamento. "
                              "Não depende do período."),
    ("Ticket médio", "Produção ÷ atendimentos."),
    ("Pacientes atendidos", "Pessoas diferentes atendidas no período."),
    ("Pacientes novos", "Pacientes cujo PRIMEIRO atendimento na clínica caiu no período."),
    ("Prazo de recebimento", "Média de dias entre o atendimento e o retorno do convênio, nas guias com retorno no período."),
    ("Satisfação (NPS)", "% de notas 9-10 menos % de notas 0-6, nas pesquisas respondidas de atendimentos do período. "
                         "Vai de -100 a +100."),
    ("Marcados online", "Agendamentos do período feitos pelo próprio paciente na página de agendamento."),
]


def _pct(parte, todo):
    return round(100 * parte / todo, 1) if todo else None


def _variacao(atual, anterior):
    """Variação % em relação ao período anterior (None se não dá para comparar)."""
    if atual is None or anterior in (None, 0, ZERO):
        return None
    return round(100 * (float(atual) - float(anterior)) / float(anterior), 1)


def periodo_anterior(inicio, fim):
    dias = (fim - inicio).days + 1
    return inicio - timedelta(days=dias), inicio - timedelta(days=1)


def _filtros(profissional=None, convenio=None, prefixo=""):
    q = Q()
    if profissional:
        q &= Q(**{f"{prefixo}profissional": profissional})
    if convenio == "particular":
        q &= Q(**{f"{prefixo}convenio__isnull": True})
    elif convenio:
        q &= Q(**{f"{prefixo}convenio": convenio})
    return q


def _valor_guias(guias):
    total = ItemGuia.objects.filter(guia__in=guias).values_list("quantidade", "valor_unitario")
    return sum((q * v for q, v in total), ZERO)


# ---------------------------------------------------------------------------
# Ocupação
# ---------------------------------------------------------------------------
def minutos_disponiveis(profissional, inicio, fim):
    """Minutos da grade de horários entre inicio e fim (datas), menos o que estiver bloqueado."""
    grade = defaultdict(list)
    for h in HorarioAtendimento.objects.filter(profissional=profissional):
        grade[h.dia_semana].append((h.inicio, h.fim))
    if not grade:
        return 0
    tz = timezone.get_current_timezone()
    ini_dt = timezone.make_aware(datetime.combine(inicio, datetime.min.time()), tz)
    fim_dt = timezone.make_aware(datetime.combine(fim + timedelta(days=1), datetime.min.time()), tz)
    bloqueios = list(BloqueioAgenda.objects.filter(profissional=profissional, inicio__lt=fim_dt, fim__gt=ini_dt)
                     .values_list("inicio", "fim"))
    from .servicos import recessos_entre
    bloqueios += recessos_entre(ini_dt, fim_dt)
    total = 0
    dia = inicio
    while dia <= fim:
        for h_ini, h_fim in grade.get(dia.weekday(), []):
            a = timezone.make_aware(datetime.combine(dia, h_ini), tz)
            b = timezone.make_aware(datetime.combine(dia, h_fim), tz)
            livre = max((b - a).total_seconds(), 0)
            for bi, bf in bloqueios:
                livre -= max((min(b, bf) - max(a, bi)).total_seconds(), 0)
            total += max(int(livre // 60), 0)
        dia += timedelta(days=1)
    return total


def _minutos_marcados(ags):
    return sum(int((a.fim - a.inicio).total_seconds() // 60) for a in ags.exclude(status=Agendamento.CANCELADO))


# ---------------------------------------------------------------------------
# Indicadores principais
# ---------------------------------------------------------------------------
def indicadores(inicio, fim, profissional=None, convenio=None):
    filtro = _filtros(profissional, convenio)
    ags = Agendamento.objects.filter(filtro, inicio__date__gte=inicio, inicio__date__lte=fim)
    por_status = Counter(ags.values_list("status", flat=True))
    atendidos = por_status[Agendamento.ATENDIDO]
    faltas = por_status[Agendamento.FALTOU]
    total = sum(por_status.values())

    guias_prod = Guia.objects.filter(_filtros(profissional, convenio), data_atendimento__gte=inicio,
                                     data_atendimento__lte=fim)
    producao_conv = _valor_guias(guias_prod) if convenio != "particular" else ZERO
    cob = Cobranca.objects.exclude(status=Cobranca.CANCELADA)
    if profissional:
        cob = cob.filter(agendamento__profissional=profissional)
    if convenio and convenio != "particular":
        cob = cob.none()
    producao_part = cob.filter(agendamento__inicio__date__gte=inicio, agendamento__inicio__date__lte=fim) \
        .aggregate(s=Sum("valor"))["s"] or ZERO
    recebido_part = cob.filter(status=Cobranca.PAGA, pago_em__date__gte=inicio, pago_em__date__lte=fim) \
        .aggregate(s=Sum("valor"))["s"] or ZERO

    guias_ret = Guia.objects.filter(_filtros(profissional, convenio), retorno_em__gte=inicio, retorno_em__lte=fim)
    if convenio == "particular":
        guias_ret = guias_ret.none()
    recebido_conv = guias_ret.aggregate(s=Sum("valor_pago"))["s"] or ZERO
    glosado = guias_ret.aggregate(s=Sum("valor_glosado"))["s"] or ZERO
    cobrado_ret = _valor_guias(guias_ret)
    prazos = [(g.retorno_em - g.data_atendimento).days for g in guias_ret.only("retorno_em", "data_atendimento")]

    a_receber_guias = Guia.objects.filter(_filtros(profissional, convenio),
                                          status__in=[Guia.EM_LOTE, Guia.ENVIADA, Guia.EM_RECURSO])
    a_receber = _valor_guias(a_receber_guias) if convenio != "particular" else ZERO

    pacientes_ids = set(ags.filter(status=Agendamento.ATENDIDO).values_list("paciente_id", flat=True))
    primeiros = (Agendamento.objects.filter(status=Agendamento.ATENDIDO, paciente_id__in=pacientes_ids)
                 .values("paciente_id").annotate(p=Min("inicio")))
    novos = sum(1 for x in primeiros if inicio <= timezone.localtime(x["p"]).date() <= fim)

    if profissional:
        profs = [profissional]
    else:
        profs = list(Profissional.objects.filter(ativo=True))
    disponivel = sum(minutos_disponiveis(p, inicio, fim) for p in profs)
    marcados = _minutos_marcados(ags)

    notas = list(PesquisaSatisfacao.objects.filter(
        nota__isnull=False, agendamento__in=ags).values_list("nota", flat=True))
    nps = round(100 * (sum(n >= 9 for n in notas) - sum(n <= 6 for n in notas)) / len(notas)) if notas else None

    producao = producao_conv + producao_part
    return {
        "atendimentos": atendidos,
        "faltas": faltas,
        "cancelados": por_status[Agendamento.CANCELADO],
        "agendamentos": total,
        "comparecimento": _pct(atendidos, atendidos + faltas),
        "taxa_faltas": _pct(faltas, atendidos + faltas),
        "taxa_cancelamento": _pct(por_status[Agendamento.CANCELADO], total),
        "ocupacao": _pct(marcados, disponivel),
        "producao": producao,
        "producao_convenio": producao_conv,
        "producao_particular": producao_part,
        "recebido": recebido_conv + recebido_part,
        "recebido_convenio": recebido_conv,
        "recebido_particular": recebido_part,
        "glosa": _pct(glosado, cobrado_ret),
        "glosado": glosado,
        "a_receber": a_receber,
        "ticket_medio": (producao / atendidos).quantize(Decimal("0.01")) if atendidos else None,
        "pacientes": len(pacientes_ids),
        "pacientes_novos": novos,
        "prazo_recebimento": round(sum(prazos) / len(prazos)) if prazos else None,
        "nps": nps,
        "respostas_nps": len(notas),
        "online": _pct(ags.filter(origem="online").count(), total),
    }


COMPARAVEIS = ["atendimentos", "comparecimento", "taxa_faltas", "ocupacao", "producao", "recebido", "glosa",
               "ticket_medio", "pacientes", "pacientes_novos", "nps"]
# Para estes, subir é ruim
SUBIR_E_RUIM = {"taxa_faltas", "glosa", "taxa_cancelamento", "prazo_recebimento"}


def comparar(atual, anterior):
    saida = {}
    for k in COMPARAVEIS:
        v = _variacao(atual.get(k), anterior.get(k))
        if k in ("comparecimento", "taxa_faltas", "ocupacao", "glosa") and atual.get(k) is not None \
                and anterior.get(k) is not None:
            # taxas: diferença em pontos percentuais
            v = round(atual[k] - anterior[k], 1)
            saida[k] = {"valor": v, "unidade": "p.p.", "bom": (v <= 0) if k in SUBIR_E_RUIM else (v >= 0)}
        elif k == "nps" and atual.get(k) is not None and anterior.get(k) is not None:
            v = atual[k] - anterior[k]
            saida[k] = {"valor": v, "unidade": "pts", "bom": v >= 0}
        elif v is not None:
            saida[k] = {"valor": v, "unidade": "%", "bom": (v <= 0) if k in SUBIR_E_RUIM else (v >= 0)}
    return saida


# ---------------------------------------------------------------------------
# Quebras
# ---------------------------------------------------------------------------
def por_profissional(inicio, fim, convenio=None):
    linhas = []
    for p in Profissional.objects.filter(ativo=True).select_related("especialidade"):
        ind = indicadores(inicio, fim, profissional=p, convenio=convenio)
        if not ind["agendamentos"] and not ind["producao"]:
            continue
        linhas.append({"nome": p.nome, "especialidade": str(p.especialidade), **ind})
    return sorted(linhas, key=lambda l: -l["atendimentos"])


def por_convenio(inicio, fim, profissional=None):
    linhas = []
    for c in list(Convenio.objects.all()) + ["particular"]:
        ind = indicadores(inicio, fim, profissional=profissional, convenio=c)
        if not ind["agendamentos"] and not ind["producao"] and not ind["a_receber"] and not ind["recebido"]:
            continue
        linhas.append({"nome": "Particular" if c == "particular" else c.nome, **ind})
    return sorted(linhas, key=lambda l: -l["producao"])


def _meses(fim, n=12):
    ano, mes = fim.year, fim.month
    saida = []
    for _ in range(n):
        saida.append((ano, mes))
        mes -= 1
        if mes == 0:
            ano, mes = ano - 1, 12
    return list(reversed(saida))


def serie_mensal(fim, profissional=None, convenio=None, n=12):
    nomes = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
    saida = []
    for ano, mes in _meses(fim, n):
        ini = date(ano, mes, 1)
        ult = min(date(ano + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1), fim)  # mês atual: até hoje
        ind = indicadores(ini, ult, profissional, convenio)
        saida.append({"rotulo": f"{nomes[mes - 1]}/{str(ano)[2:]}", "inicio": ini, **ind})
    return saida


def mapa_demanda(inicio, fim, profissional=None, convenio=None):
    """Atendimentos + faltas por dia da semana e hora (onde a agenda é mais procurada)."""
    ags = Agendamento.objects.filter(_filtros(profissional, convenio), inicio__date__gte=inicio,
                                     inicio__date__lte=fim, status__in=[Agendamento.ATENDIDO, Agendamento.FALTOU])
    cont = Counter()
    for ini in ags.values_list("inicio", flat=True):
        local = timezone.localtime(ini)
        cont[(local.weekday(), local.hour)] += 1
    if not cont:
        return None
    horas = list(range(min(h for _, h in cont), max(h for _, h in cont) + 1))
    dias = sorted({d for d, _ in cont} | {0, 1, 2, 3, 4})
    return {"dias": dias, "horas": horas, "valores": cont, "maximo": max(cont.values())}


def procedimentos_mais_feitos(inicio, fim, profissional=None, convenio=None, limite=8):
    evs = Evolucao.objects.filter(agendamento__in=Agendamento.objects.filter(
        _filtros(profissional, convenio), status=Agendamento.ATENDIDO,
        inicio__date__gte=inicio, inicio__date__lte=fim))
    linhas = (evs.values("procedimentos__codigo", "procedimentos__descricao")
              .annotate(n=Count("id")).exclude(procedimentos__codigo__isnull=True).order_by("-n")[:limite])
    return [{"nome": f"{l['procedimentos__descricao']}", "codigo": l["procedimentos__codigo"], "n": l["n"]}
            for l in linhas]


def motivos_glosa(inicio, fim, profissional=None, convenio=None, limite=8):
    guias = Guia.objects.filter(_filtros(profissional, convenio), retorno_em__gte=inicio, retorno_em__lte=fim,
                                valor_glosado__gt=0)
    linhas = guias.values("motivo_glosa").annotate(n=Count("id"), v=Sum("valor_glosado")).order_by("-v")[:limite]
    return [{"nome": l["motivo_glosa"] or "(sem motivo informado)", "n": l["n"], "valor": l["v"]} for l in linhas]


FAIXAS = [(0, 12, "0–12"), (13, 17, "13–17"), (18, 29, "18–29"), (30, 44, "30–44"), (45, 59, "45–59"),
          (60, 200, "60+")]


def perfil_pacientes(inicio, fim, profissional=None, convenio=None):
    ids = set(Agendamento.objects.filter(_filtros(profissional, convenio), status=Agendamento.ATENDIDO,
                                         inicio__date__gte=inicio, inicio__date__lte=fim)
              .values_list("paciente_id", flat=True))
    from .models import Paciente
    faixas = Counter()
    for nasc in Paciente.objects.filter(pk__in=ids).values_list("data_nascimento", flat=True):
        if not nasc:
            faixas["sem data"] += 1
            continue
        idade = fim.year - nasc.year - ((fim.month, fim.day) < (nasc.month, nasc.day))
        faixas[next(r for a, b, r in FAIXAS if a <= idade <= b)] += 1
    ordem = [r for _, _, r in FAIXAS] + ["sem data"]
    return [{"nome": f, "n": faixas[f]} for f in ordem if faixas[f]]


def situacao_atual():
    hoje = timezone.localdate()
    from . import servicos
    return {
        "lista_espera": ListaEspera.objects.filter(resolvido_em__isnull=True).count(),
        "autorizacoes_alerta": len(servicos.autorizacoes_com_alerta(hoje)),
        "guias_pendentes": Guia.objects.filter(status__in=[Guia.PENDENTE, Guia.CONFERIDA]).count(),
        "guias_glosadas_sem_recurso": Guia.objects.filter(status=Guia.GLOSADA).count(),
        "cobrancas_pendentes": Cobranca.objects.filter(status=Cobranca.PENDENTE).aggregate(s=Sum("valor"))["s"] or ZERO,
        "evolucoes_pendentes": Agendamento.objects.filter(
            status=Agendamento.CHEGOU, inicio__date__lt=hoje).count(),
    }
