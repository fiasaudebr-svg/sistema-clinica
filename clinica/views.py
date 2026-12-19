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
from .forms import CadastroPacienteForm, EvolucaoForm, GuiaForm, ImportarRetornoForm, ListaEsperaForm
from .models import (
    Agendamento, Autorizacao, Convenio, DocumentoPaciente, Especialidade, Evolucao, Guia,
    ListaEspera, Lote, Paciente, Profissional,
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


def entrar_lista_espera(request, profissional_id):
    profissional = get_object_or_404(Profissional, pk=profissional_id, ativo=True, agendamento_online=True)
    if request.method == "POST":
        form = ListaEsperaForm(request.POST)
        if form.is_valid():
            dados = form.cleaned_data
            if not dados["site"]:  # robô preencheu o campo escondido: ignora em silêncio
                paciente = Paciente.objects.filter(telefone=dados["telefone"]).first()
                ja_esta = ListaEspera.objects.filter(
                    telefone=dados["telefone"], profissional=profissional, resolvido_em__isnull=True,
                ).exists()
                if not ja_esta:
                    ListaEspera.objects.create(
                        nome=dados["nome"].strip(), telefone=dados["telefone"], paciente=paciente,
                        especialidade=profissional.especialidade, profissional=profissional,
                        periodo=dados["periodo"], observacoes=dados["observacoes"],
                        consentimento_lgpd_em=timezone.now(),
                    )
            return render(request, "clinica/lista_espera_ok.html", {"profissional": profissional})
    else:
        form = ListaEsperaForm()
    return render(request, "clinica/lista_espera_entrar.html", {"form": form, "profissional": profissional})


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
    agendamentos = list(agendamentos)
    for a in agendamentos:
        resumo[a.status] += 1
        a.whatsapp = servicos.link_whatsapp(a)
        a.autorizacao_info = None
        if a.status not in (Agendamento.CANCELADO, Agendamento.ATENDIDO, Agendamento.FALTOU):
            a.autorizacao_info = servicos.situacao_autorizacao(a)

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
    else:
        if acao == "cancelar" and agendamento.inicio > timezone.now():
            espera = servicos.lista_espera_para(agendamento.profissional, agendamento.inicio).count()
            if espera:
                messages.info(
                    request,
                    f"Horário liberado. Há {espera} pessoa(s) na lista de espera para "
                    f"{agendamento.profissional.nome}: veja em Lista de espera.",
                )
    voltar = request.POST.get("voltar", "")
    if not voltar.startswith("/") or voltar.startswith("//"):
        voltar = "agenda_dia"
    return redirect(voltar)


@grupo_requerido(RECEPCAO)
def lista_espera(request):
    if request.method == "POST":
        item = get_object_or_404(ListaEspera, pk=request.POST.get("item"))
        acao = request.POST.get("acao")
        if acao == "avisado":
            item.avisado_em = timezone.now()
            item.save(update_fields=["avisado_em"])
        elif acao == "resolvido":
            item.resolvido_em = timezone.now()
            item.save(update_fields=["resolvido_em"])
            messages.success(request, f"{item.nome} saiu da lista de espera.")
        return redirect(request.get_full_path())

    itens = (
        ListaEspera.objects.filter(resolvido_em__isnull=True)
        .select_related("especialidade", "profissional")
    )
    esp_id = request.GET.get("especialidade")
    if esp_id:
        itens = itens.filter(especialidade_id=esp_id)
    itens = list(itens)
    for item in itens:
        item.whatsapp = servicos.link_whatsapp_texto(item.telefone, servicos.mensagem_vaga(item))
    return render(request, "clinica/lista_espera.html", {
        "itens": itens, "especialidades": Especialidade.objects.all(), "esp_id": esp_id,
    })


@grupo_requerido(RECEPCAO, FATURAMENTO)
def autorizacoes(request):
    alertas = servicos.autorizacoes_com_alerta()
    ativas = (
        Autorizacao.objects.filter(encerrada=False)
        .select_related("paciente", "convenio", "especialidade")
        .prefetch_related("guias")
    )
    busca = request.GET.get("q", "").strip()
    if busca:
        ativas = ativas.filter(paciente__nome__icontains=busca)
    return render(request, "clinica/autorizacoes.html", {
        "alertas": alertas, "ativas": ativas[:200], "busca": busca,
    })


@grupo_requerido(RECEPCAO, FATURAMENTO)
def relatorios(request):
    hoje = timezone.localdate()
    try:
        inicio = datetime.strptime(request.GET.get("inicio", ""), "%Y-%m-%d").date()
    except ValueError:
        inicio = hoje.replace(day=1)
    try:
        fim = datetime.strptime(request.GET.get("fim", ""), "%Y-%m-%d").date()
    except ValueError:
        fim = hoje
    if fim < inicio:
        inicio, fim = fim, inicio
    dados = servicos.relatorio(inicio, fim)

    if request.GET.get("formato") == "csv":
        import csv
        resposta = HttpResponse(content_type="text/csv; charset=utf-8")
        resposta["Content-Disposition"] = f'attachment; filename="relatorio_{inicio}_{fim}.csv"'
        resposta.write("\ufeff")  # para o Excel abrir com acentos
        w = csv.writer(resposta, delimiter=";")
        w.writerow(["Profissional", "Agendamentos", "Atendidos", "Faltas", "% faltas",
                    "Cancelados", "Marcados online", "Média por dia"])
        for l in dados["por_profissional"]:
            w.writerow([l["nome"], l["total"], l["atendidos"], l["faltas"],
                        str(l["taxa_faltas"]).replace(".", ","), l["cancelados"], l["online"],
                        str(l["media_dia"]).replace(".", ",")])
        w.writerow([])
        w.writerow(["Convênio", "Guias", "Faturado", "Pago", "Glosado", "% glosa", "A receber"])
        for c in dados["por_convenio"]:
            w.writerow([c["nome"], c["guias"]] + [
                f"{c[k]:.2f}".replace(".", ",") for k in ("faturado", "pago", "glosado")
            ] + [str(c["taxa_glosa"]).replace(".", ","), f"{c['a_receber']:.2f}".replace(".", ",")])
        return resposta

    return render(request, "clinica/relatorios.html", {"inicio": inicio, "fim": fim, **dados})


@grupo_requerido(RECEPCAO, PROFISSIONAL, FATURAMENTO)
def ficha_paciente(request, pk):
    paciente = get_object_or_404(Paciente, pk=pk)
    historico = paciente.agendamentos.select_related("profissional").order_by("-inicio")[:30]
    autorizacoes_paciente = paciente.autorizacoes.select_related("convenio", "especialidade") \
        .prefetch_related("guias").order_by("-data_autorizacao")[:20]
    return render(request, "clinica/ficha_paciente.html", {
        "paciente": paciente, "historico": historico, "autorizacoes": autorizacoes_paciente,
    })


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
    importar_form = ImportarRetornoForm()
    if request.method == "POST":
        acao = request.POST.get("acao", "enviado")
        if acao == "enviado":
            lote.protocolo = request.POST.get("protocolo", "").strip()
            lote.enviado_em = timezone.now()
            lote.save()
            lote.guias.filter(status=Guia.EM_LOTE).update(status=Guia.ENVIADA)
            messages.success(request, "Lote marcado como enviado.")
            return redirect("ver_lote", pk=pk)
        if acao == "retorno":
            guia = get_object_or_404(Guia, pk=request.POST.get("guia"), lote=lote)
            try:
                pago = servicos._decimal(request.POST.get("valor_pago")) or 0
                glosado = servicos._decimal(request.POST.get("valor_glosado"))
                servicos.registrar_retorno(guia, pago, glosado, request.POST.get("motivo", ""))
                messages.success(request, f"Retorno da guia {guia.numero_guia_prestador} registrado.")
            except ValueError as erro:
                messages.error(request, str(erro))
            return redirect("ver_lote", pk=pk)
        if acao == "importar":
            importar_form = ImportarRetornoForm(request.POST, request.FILES)
            if importar_form.is_valid():
                bruto = importar_form.cleaned_data["arquivo"].read()
                try:
                    texto = bruto.decode("utf-8-sig")
                except UnicodeDecodeError:
                    texto = bruto.decode("latin-1")
                ok, erros = servicos.importar_retorno_csv(texto, convenio=lote.convenio)
                messages.success(request, f"{ok} guia(s) atualizada(s).")
                for e in erros[:20]:
                    messages.error(request, e)
                return redirect("ver_lote", pk=pk)
    guias = lote.guias.select_related("paciente").prefetch_related("itens")
    totais = {
        "pago": sum((g.valor_pago or 0 for g in guias), 0),
        "glosado": sum((g.valor_glosado or 0 for g in guias), 0),
    }
    return render(request, "clinica/ver_lote.html", {
        "lote": lote, "guias": guias, "totais": totais, "importar_form": importar_form,
    })


@grupo_requerido(FATURAMENTO)
def baixar_xml(request, pk):
    lote = get_object_or_404(Lote, pk=pk)
    resposta = HttpResponse(lote.xml.encode("iso-8859-1", errors="replace"),
                            content_type="application/xml; charset=ISO-8859-1")
    nome = f"lote_{lote.convenio.nome.replace(' ', '_')}_{lote.numero}.xml"
    resposta["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resposta
