from datetime import datetime, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import servicos
from .forms import CadastroPacienteForm, EvolucaoForm, GuiaForm
from .models import (
    Agendamento, Convenio, DocumentoPaciente, Especialidade, Evolucao, Guia, Lote,
    Profissional,
)

# Grupos de acesso (criados pelo comando "dados_exemplo" ou pelo admin)
RECEPCAO = "Recepção"
PROFISSIONAL = "Profissional"
FATURAMENTO = "Faturamento"


def grupo_requerido(*grupos):
    """Só deixa entrar quem está em um dos grupos (ou é administrador)."""
    def decorador(view):
        @wraps(view)
        @login_required
        def _view(request, *args, **kwargs):
            u = request.user
            if u.is_superuser or u.groups.filter(name__in=grupos).exists():
                return view(request, *args, **kwargs)
            raise PermissionDenied
        return _view
    return decorador


def _grupos(user):
    if user.is_superuser:
        return {RECEPCAO, PROFISSIONAL, FATURAMENTO}
    return set(user.groups.values_list("name", flat=True))


@login_required
def inicio(request):
    grupos = _grupos(request.user)
    if grupos == {PROFISSIONAL}:
        return redirect("meus_atendimentos")
    if grupos == {FATURAMENTO}:
        return redirect("faturamento")
    if grupos == {RECEPCAO}:
        return redirect("agenda_dia")
    return render(request, "clinica/inicio.html", {"grupos": grupos})


# ===========================================================================
# ÁREA DO PACIENTE (pública, sem login)
# ===========================================================================
def agendar_escolher_profissional(request):
    especialidades = (
        Especialidade.objects.filter(profissional__ativo=True, profissional__agendamento_online=True)
        .distinct()
        .prefetch_related("profissional_set")
    )
    lista = [
        (esp, [p for p in esp.profissional_set.all() if p.ativo and p.agendamento_online])
        for esp in especialidades
    ]
    return render(request, "clinica/agendar_profissional.html", {"lista": lista})


def agendar_escolher_horario(request, profissional_id):
    profissional = get_object_or_404(Profissional, pk=profissional_id, ativo=True, agendamento_online=True)
    dias = servicos.dias_com_horario(profissional)
    return render(request, "clinica/agendar_horario.html", {"profissional": profissional, "dias": dias})


def _ler_horario(texto):
    try:
        ingenuo = datetime.strptime(texto, "%Y%m%d%H%M")
    except ValueError:
        raise Http404
    return timezone.make_aware(ingenuo, timezone.get_current_timezone())


def agendar_dados(request, profissional_id, horario):
    profissional = get_object_or_404(Profissional, pk=profissional_id, ativo=True, agendamento_online=True)
    inicio = _ler_horario(horario)

    if request.method == "POST":
        form = CadastroPacienteForm(request.POST, request.FILES)
        if form.is_valid():
            dados = form.cleaned_data
            try:
                with transaction.atomic():
                    paciente = servicos.salvar_paciente(dados)
                    agendamento = servicos.agendar(paciente, profissional, inicio, origem="online")
                    for campo, tipo in [
                        ("doc_identidade", "identidade"),
                        ("doc_carteirinha", "carteirinha"),
                        ("doc_pedido", "pedido"),
                    ]:
                        arquivo = dados.get(campo)
                        if arquivo:
                            DocumentoPaciente.objects.create(
                                paciente=paciente, tipo=tipo, arquivo=arquivo,
                                nome_original=arquivo.name[:200],
                            )
            except servicos.HorarioIndisponivel as erro:
                messages.error(request, str(erro))
                return redirect("agendar_horario", profissional_id=profissional.id)
            return redirect("agendamento_pronto", token=agendamento.token)
    else:
        form = CadastroPacienteForm()

    return render(request, "clinica/agendar_dados.html", {
        "form": form, "profissional": profissional, "inicio": inicio,
    })


def agendamento_pronto(request, token):
    agendamento = get_object_or_404(Agendamento, token=token)
    return render(request, "clinica/agendamento_pronto.html", {
        "agendamento": agendamento, "link": servicos.link_confirmacao(agendamento),
    })


def confirmar_pelo_paciente(request, token):
    """Página que o paciente abre pelo link do WhatsApp para confirmar ou cancelar."""
    agendamento = get_object_or_404(Agendamento, token=token)
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "confirmar":
                servicos.mudar_status(agendamento, "confirmar")
                messages.success(request, "Presença confirmada. Até lá!")
            elif acao == "cancelar" and agendamento.pode_cancelar():
                servicos.mudar_status(agendamento, "cancelar")
                messages.info(request, "Agendamento cancelado. Se quiser, marque outro horário.")
        except ValueError as erro:
            messages.error(request, str(erro))
        return redirect("confirmar_paciente", token=token)
    return render(request, "clinica/confirmar_paciente.html", {"agendamento": agendamento})


# ===========================================================================
# RECEPÇÃO
# ===========================================================================
@grupo_requerido(RECEPCAO)
def agenda_dia(request):
    try:
        dia = datetime.strptime(request.GET.get("data", ""), "%Y-%m-%d").date()
    except ValueError:
        dia = timezone.localdate()
    profissionais = Profissional.objects.filter(ativo=True)
    prof_id = request.GET.get("profissional")

    agendamentos = (
        Agendamento.objects.filter(inicio__date=dia)
        .select_related("paciente", "profissional", "convenio")
        .order_by("inicio")
    )
    if prof_id:
        agendamentos = agendamentos.filter(profissional_id=prof_id)

    resumo = {s: 0 for s, _ in Agendamento.STATUS}
    for a in agendamentos:
        resumo[a.status] += 1
        a.whatsapp = servicos.link_whatsapp(a)

    return render(request, "clinica/agenda_dia.html", {
        "dia": dia,
        "anterior": dia - timedelta(days=1),
        "proximo": dia + timedelta(days=1),
        "agendamentos": agendamentos,
        "profissionais": profissionais,
        "prof_id": prof_id,
        "resumo": resumo,
    })


@require_POST
@grupo_requerido(RECEPCAO)
def agenda_acao(request, pk):
    agendamento = get_object_or_404(Agendamento, pk=pk)
    acao = request.POST.get("acao")
    if acao not in servicos.TRANSICOES:
        raise Http404
    try:
        servicos.mudar_status(agendamento, acao)
    except ValueError as erro:
        messages.error(request, str(erro))
    return redirect(request.POST.get("voltar") or "agenda_dia")


@grupo_requerido(RECEPCAO, PROFISSIONAL, FATURAMENTO)
def ficha_paciente(request, pk):
    from .models import Paciente
    paciente = get_object_or_404(Paciente, pk=pk)
    historico = paciente.agendamentos.select_related("profissional").order_by("-inicio")[:30]
    return render(request, "clinica/ficha_paciente.html", {"paciente": paciente, "historico": historico})


@grupo_requerido(RECEPCAO, PROFISSIONAL, FATURAMENTO)
def baixar_documento(request, pk):
    """Documentos só saem por aqui, com login. Nunca por link público."""
    doc = get_object_or_404(DocumentoPaciente, pk=pk)
    try:
        return FileResponse(doc.arquivo.open("rb"), filename=doc.nome_original or doc.arquivo.name)
    except FileNotFoundError:
        raise Http404


# ===========================================================================
# PROFISSIONAL
# ===========================================================================
def _profissional_logado(request):
    try:
        return request.user.profissional
    except Profissional.DoesNotExist:
        return None


@grupo_requerido(PROFISSIONAL)
def meus_atendimentos(request):
    prof = _profissional_logado(request)
    if prof is None:
        messages.warning(request, "Seu login não está ligado a um profissional. Peça ao administrador.")
        return render(request, "clinica/meus_atendimentos.html", {"agendamentos": []})
    hoje = timezone.localdate()
    agendamentos = (
        Agendamento.objects.filter(profissional=prof, inicio__date=hoje)
        .exclude(status=Agendamento.CANCELADO)
        .select_related("paciente", "convenio")
    )
    pendentes = (
        Agendamento.objects.filter(profissional=prof, status=Agendamento.CHEGOU, inicio__date__lt=hoje)
        .select_related("paciente")
    )
    return render(request, "clinica/meus_atendimentos.html", {
        "agendamentos": agendamentos, "pendentes": pendentes, "profissional": prof,
    })


@grupo_requerido(PROFISSIONAL)
def evoluir(request, pk):
    prof = _profissional_logado(request)
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if prof is None or agendamento.profissional_id != prof.id:
        raise PermissionDenied
    if agendamento.status not in (Agendamento.CHEGOU, Agendamento.ATENDIDO):
        messages.error(request, "A recepção ainda não deu baixa na chegada deste paciente.")
        return redirect("meus_atendimentos")

    evolucao = Evolucao.objects.filter(agendamento=agendamento).first()
    if evolucao and evolucao.finalizada:
        return render(request, "clinica/evolucao_ver.html", {"evolucao": evolucao})

    if request.method == "POST":
        form = EvolucaoForm(request.POST, instance=evolucao, especialidade=prof.especialidade)
        if form.is_valid():
            evolucao = form.save(commit=False)
            evolucao.agendamento = agendamento
            evolucao.profissional = prof
            evolucao.save()
            form.save_m2m()
            if "finalizar" in request.POST:
                try:
                    guia = servicos.finalizar_evolucao(evolucao)
                except ValueError as erro:
                    messages.error(request, str(erro))
                    return redirect("evoluir", pk=pk)
                msg = "Atendimento finalizado."
                if guia:
                    msg += " A guia já foi para o faturamento."
                messages.success(request, msg)
                return redirect("meus_atendimentos")
            messages.info(request, "Rascunho salvo.")
            return redirect("evoluir", pk=pk)
    else:
        form = EvolucaoForm(instance=evolucao, especialidade=prof.especialidade)

    anteriores = (
        Evolucao.objects.filter(agendamento__paciente=agendamento.paciente, finalizada_em__isnull=False)
        .select_related("profissional", "agendamento")
        .order_by("-finalizada_em")[:10]
    )
    return render(request, "clinica/evoluir.html", {
        "form": form, "agendamento": agendamento, "anteriores": anteriores,
    })


# ===========================================================================
# FATURAMENTO
# ===========================================================================
@grupo_requerido(FATURAMENTO)
def faturamento(request):
    convenios = Convenio.objects.filter(ativo=True)
    conv_id = request.GET.get("convenio")
    guias = (
        Guia.objects.filter(status__in=[Guia.PENDENTE, Guia.CONFERIDA])
        .select_related("paciente", "convenio", "profissional")
        .prefetch_related("itens__procedimento")
    )
    if conv_id:
        guias = guias.filter(convenio_id=conv_id)
    lotes = Lote.objects.select_related("convenio")[:20]
    return render(request, "clinica/faturamento.html", {
        "guias": guias, "convenios": convenios, "conv_id": conv_id, "lotes": lotes,
    })


@grupo_requerido(FATURAMENTO)
def editar_guia(request, pk):
    guia = get_object_or_404(Guia, pk=pk)
    if guia.status not in (Guia.PENDENTE, Guia.CONFERIDA):
        messages.error(request, "Guias que já estão em lote não podem ser alteradas aqui.")
        return redirect("faturamento")
    if request.method == "POST":
        form = GuiaForm(request.POST, instance=guia)
        if form.is_valid():
            guia = form.save()
            if "conferida" in request.POST:
                problemas = guia.problemas()
                if problemas:
                    messages.error(request, "Falta preencher: " + ", ".join(problemas))
                    return redirect("editar_guia", pk=pk)
                guia.status = Guia.CONFERIDA
                guia.save()
                messages.success(request, f"Guia {guia.numero_guia_prestador} conferida.")
                return redirect(f"/faturamento/?convenio={guia.convenio_id}")
            messages.info(request, "Guia salva.")
            return redirect("editar_guia", pk=pk)
    else:
        form = GuiaForm(instance=guia)
    return render(request, "clinica/editar_guia.html", {"form": form, "guia": guia})


@require_POST
@grupo_requerido(FATURAMENTO)
def gerar_lote(request):
    convenio = get_object_or_404(Convenio, pk=request.POST.get("convenio"))
    guias = Guia.objects.filter(pk__in=request.POST.getlist("guias"))
    try:
        lote = servicos.criar_lote(convenio, guias)
    except ValueError as erro:
        messages.error(request, str(erro))
        return redirect(f"/faturamento/?convenio={convenio.id}")
    messages.success(request, f"Lote {lote.numero} gerado com {lote.guias.count()} guia(s).")
    return redirect("ver_lote", pk=lote.pk)


@grupo_requerido(FATURAMENTO)
def ver_lote(request, pk):
    lote = get_object_or_404(Lote, pk=pk)
    if request.method == "POST":
        lote.protocolo = request.POST.get("protocolo", "").strip()
        lote.enviado_em = timezone.now()
        lote.save()
        lote.guias.update(status=Guia.ENVIADA)
        messages.success(request, "Lote marcado como enviado.")
        return redirect("ver_lote", pk=pk)
    return render(request, "clinica/ver_lote.html", {"lote": lote})


@grupo_requerido(FATURAMENTO)
def baixar_xml(request, pk):
    lote = get_object_or_404(Lote, pk=pk)
    resposta = HttpResponse(lote.xml.encode("iso-8859-1", errors="replace"),
                            content_type="application/xml; charset=ISO-8859-1")
    nome = f"lote_{lote.convenio.nome.replace(' ', '_')}_{lote.numero}.xml"
    resposta["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resposta
