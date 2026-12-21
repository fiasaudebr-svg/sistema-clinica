"""
Bloqueia na agenda os horários que já estão marcados no sistema anterior (Konsist),
a partir da planilha "atendimentos agendados" exportada de lá.

Só cria bloqueios (BloqueioAgenda): nenhum paciente ou agendamento é cadastrado.
Assim, ninguém consegue marcar por cima de um horário que já tem paciente no Konsist.

Colunas usadas (o nome exato pode variar; procura pelo começo do cabeçalho):
  - nom_medico  -> agenda / profissional
  - dat_agenda  -> data (e hora, se vier junto)
  - hora        -> opcional: qualquer coluna cujo nome tenha "hor" (hor_agenda, hora, horario...)
"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .agendas_planilha import chave
from .models import BloqueioAgenda, Profissional

MOTIVO = "Já agendado no Konsist"
DURACAO_PADRAO = 30


class PlanilhaSemHorario(ValueError):
    pass


def _coluna(cabecalho, *opcoes):
    for i, nome in enumerate(cabecalho):
        n = chave(nome).lower()
        if any(n.startswith(o) or o in n for o in opcoes):
            return i
    return None


def _hora(valor):
    if valor in (None, ""):
        return None
    if isinstance(valor, datetime):
        return valor.time()
    if isinstance(valor, time):
        return valor
    if isinstance(valor, timedelta):
        return (datetime.min + valor).time()
    if isinstance(valor, (int, float)):  # fração do dia (Excel)
        minutos = round(float(valor) % 1 * 24 * 60)
        return time(minutos // 60, minutos % 60)
    texto = str(valor).strip().lower().replace("h", ":")
    for formato in ("%H:%M", "%H:%M:%S", "%H:"):
        try:
            return datetime.strptime(texto, formato).time()
        except ValueError:
            pass
    return None


def _data(valor):
    if isinstance(valor, datetime):
        return valor.date(), (valor.time() if valor.time() != time(0) else None)
    if hasattr(valor, "year"):
        return valor, None
    texto = str(valor or "").strip()
    for formato in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(texto, formato)
            return d.date(), (d.time() if d.time() != time(0) else None)
        except ValueError:
            pass
    return None, None


def ler_planilha(caminho):
    """Devolve [(nome da agenda, data, hora)], uma por linha com agenda e data."""
    import openpyxl
    aba = openpyxl.load_workbook(caminho, read_only=True, data_only=True).active
    linhas = aba.iter_rows(values_only=True)
    cabecalho = [str(c or "") for c in next(linhas)]
    c_prof = _coluna(cabecalho, "nom_medico", "profissional", "medico")
    c_data = _coluna(cabecalho, "dat_agenda", "data")
    c_hora = _coluna(cabecalho, "hor")
    if c_prof is None or c_data is None:
        raise ValueError("A planilha precisa ter as colunas do profissional (nom_medico) e da data (dat_agenda).")
    c_status = _coluna(cabecalho, "status")

    itens = []
    for linha in linhas:
        nome = linha[c_prof] if c_prof < len(linha) else None
        if not nome:
            continue
        if c_status is not None and chave(linha[c_status]) in {"CANCELADO", "DESMARCADO"}:
            continue
        dia, hora = _data(linha[c_data])
        if c_hora is not None:
            hora = _hora(linha[c_hora]) or hora
        if dia:
            itens.append((str(nome).strip(), dia, hora))
    if itens and all(h is None for _n, _d, h in itens):
        raise PlanilhaSemHorario(
            "A planilha só tem a data dos atendimentos, sem o horário. "
            "Exporte de novo do Konsist incluindo a hora do agendamento."
        )
    return itens


def _codigo(nome):
    """Mesmo código que agendas_planilha.aplicar grava em codigo_origem."""
    return f"agenda:{chave(nome)}"[:60]


def _profissionais():
    por_chave = {}
    for p in Profissional.objects.all():
        if p.codigo_origem:
            por_chave.setdefault(p.codigo_origem, p)
        por_chave.setdefault(_codigo(p.nome), p)
    return por_chave


def _faixa(profissional, inicio):
    """(início, fim) do horário da grade que contém `inicio`; senão `inicio` + duração padrão."""
    hora = inicio.time()
    for h in profissional.horarios.filter(dia_semana=inicio.weekday()):
        if h.inicio <= hora < h.fim:
            passo = h.duracao_minutos or DURACAO_PADRAO
            desde = (hora.hour * 60 + hora.minute) - (h.inicio.hour * 60 + h.inicio.minute)
            ini = inicio - timedelta(minutes=desde % passo)
            return ini, ini + timedelta(minutes=passo), True
    return inicio, inicio + timedelta(minutes=DURACAO_PADRAO), False


def planejar(itens, motivo=MOTIVO):
    """Monta os bloqueios sem gravar. Devolve (lista de bloqueios, avisos)."""
    tz = timezone.get_current_timezone()
    por_chave = _profissionais()
    sem_cadastro = defaultdict(int)
    sem_hora = defaultdict(int)
    fora_da_grade = defaultdict(int)
    vistos = set()
    bloqueios = []
    for nome, dia, hora in itens:
        prof = por_chave.get(_codigo(nome))
        if prof is None:
            sem_cadastro[nome] += 1
            continue
        if hora is None:
            sem_hora[nome] += 1
            continue
        inicio = timezone.make_aware(datetime.combine(dia, hora), tz)
        ini, fim, na_grade = _faixa(prof, inicio)
        if not na_grade:
            fora_da_grade[prof.nome] += 1
        if (prof.pk, ini) in vistos:
            continue
        vistos.add((prof.pk, ini))
        bloqueios.append(BloqueioAgenda(profissional=prof, inicio=ini, fim=fim, motivo=motivo))

    avisos = []
    for nome, n in sorted(sem_cadastro.items()):
        avisos.append(f"Agenda não cadastrada no sistema, ignorada: {nome} ({n} atendimento(s))")
    for nome, n in sorted(sem_hora.items()):
        avisos.append(f"Linha sem horário, ignorada: {nome} ({n})")
    for nome, n in sorted(fora_da_grade.items()):
        avisos.append(f"Fora da grade de horários, bloqueado {DURACAO_PADRAO} min: {nome} ({n})")
    return bloqueios, avisos


@transaction.atomic
def aplicar(bloqueios):
    """Grava os bloqueios que ainda não existem. Devolve quantos foram criados."""
    if not bloqueios:
        return 0
    existentes = set(
        BloqueioAgenda.objects.filter(
            profissional_id__in={b.profissional_id for b in bloqueios},
            inicio__gte=min(b.inicio for b in bloqueios), fim__lte=max(b.fim for b in bloqueios),
        ).values_list("profissional_id", "inicio", "fim")
    )
    novos = [b for b in bloqueios if (b.profissional_id, b.inicio, b.fim) not in existentes]
    BloqueioAgenda.objects.bulk_create(novos, batch_size=500)
    return len(novos)


def resumo(bloqueios):
    """[(data, quantidade)] e número de agendas, para mostrar antes de gravar."""
    por_dia = defaultdict(int)
    for b in bloqueios:
        por_dia[timezone.localtime(b.inicio).date()] += 1
    return sorted(por_dia.items()), len({b.profissional_id for b in bloqueios})


def desfazer(motivo=MOTIVO):
    """Apaga os bloqueios criados por esta importação."""
    return BloqueioAgenda.objects.filter(motivo=motivo).delete()[0]
