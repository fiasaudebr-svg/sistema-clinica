from datetime import datetime, timedelta
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q as models_q
import json

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import automacoes, servicos
from .forms import (
    CadastroPacienteForm, EvolucaoForm, GuiaForm, ImportarRetornoForm, ListaEsperaForm, MarcarConsultaForm,
    RespostaSolicitacaoForm, SolicitacaoForm,
)
from .integracoes import asaas, ia, tiss, whatsapp
from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Cobranca, Convenio, ConversaWhatsApp, DocumentoPaciente, EnvioAutomatico, Especialidade,
    Evolucao, Guia, HorarioAtendimento, ListaEspera, Lote, ModeloEvolucao, Paciente, PesquisaSatisfacao,
    Profissional, RecursoGlosa, SolicitacaoAutorizacao, Unidade,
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


# Especialidades mostradas na página de apresentação (edite à vontade)
ESPECIALIDADES_SITE = [
    ("Fisioterapia ortopédica", "Reabilitação de lesões, dores na coluna e nas articulações, pós-operatório e retorno ao esporte.", "i-osso"),
    ("Fisioterapia neurológica", "Recuperação de movimentos e autonomia após AVC e em outras condições neurológicas.", "i-cerebro"),
    ("Fisioterapia respiratória", "Mais fôlego e qualidade de vida para quem convive com doenças respiratórias.", "i-pulmao"),
    ("Pilates clínico", "Fortalecimento, postura e prevenção de dores com acompanhamento de fisioterapeuta.", "i-pilates"),
    ("RPG", "Reeducação postural global para corrigir a postura e aliviar dores crônicas.", "i-postura"),
    ("Acupuntura", "Acupuntura clínica, estética e auriculoterapia como aliadas no tratamento da dor e do bem-estar.", "i-agulha"),
    ("Fonoaudiologia", "Cuidado com fala, voz, deglutição e audição, em todas as idades.", "i-fala"),
    ("Nutrição", "Alimentação planejada para o seu objetivo e para a sua saúde.", "i-maca"),
    ("Psicologia", "Acolhimento e acompanhamento para cuidar da saúde emocional.", "i-coracao"),
    ("Especialidades médicas", "Clínica médica, ortopedia, gastroenterologia e endoscopia digestiva no mesmo lugar.", "i-estetoscopio"),
]


def inicio(request):
    if not request.user.is_authenticated:
        from urllib.parse import quote_plus
        unidades = list(Unidade.objects.filter(ativa=True))
        for u in unidades:
            u.mapa = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(f"{settings.CLINICA['nome']} {u.endereco or u.nome}")
        telefone_link = "".join(c for c in settings.CLINICA["telefone"] if c.isdigit())
        whatsapp = "".join(c for c in settings.CLINICA.get("whatsapp", "") if c.isdigit())
        whatsapp_link = ""
        if whatsapp:
            if not whatsapp.startswith("55"):
                whatsapp = "55" + whatsapp
            whatsapp_link = f"https://wa.me/{whatsapp}?text=" + quote_plus(
                "Olá! Vim pelo site da Vivace e gostaria de agendar uma avaliação.")
        return render(request, "clinica/site.html", {
            "especialidades": ESPECIALIDADES_SITE, "unidades": unidades,
            "telefone_link": telefone_link, "whatsapp_link": whatsapp_link,
        })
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
def _unidade_escolhida(request):
    try:
        return Unidade.objects.filter(pk=int(request.GET.get("unidade", "")), ativa=True).first()
    except ValueError:
        return None


def _periodo_escolhido(request):
    periodo = request.GET.get("periodo", "")
    return periodo if periodo in servicos.CHAVES_PERIODO else ""


def _abas_periodo(contagem=None):
    """Abas "Qualquer horário / Manhã / Tarde / Noite" (com quantos profissionais podem em cada uma)."""
    abas = [{"chave": "", "nome": "Qualquer horário", "faixa": "", "qtd": (contagem or {}).get("")}]
    for chave, nome, faixa, _de, _ate in servicos.PERIODOS:
        abas.append({"chave": chave, "nome": nome, "faixa": faixa, "qtd": (contagem or {}).get(chave)})
    return abas


def _profissionais_online():
    return Profissional.objects.filter(ativo=True, agendamento_online=True).select_related("especialidade")


def agendar_escolher_profissional(request):
    """Passos 1 a 3 do agendamento online: unidade -> especialidade -> profissional."""
    unidades = list(Unidade.objects.filter(
        ativa=True, horarios__profissional__ativo=True, horarios__profissional__agendamento_online=True,
    ).distinct())
    unidade = _unidade_escolhida(request)
    if unidade is None and len(unidades) == 1:
        unidade = unidades[0]
    profissionais = _profissionais_online()
    if unidades:
        if unidade is None:
            for u in unidades:
                u.especialidades = sorted({p.especialidade.nome for p in profissionais.filter(horarios__unidade=u)})
            return render(request, "clinica/agendar_unidade.html", {"unidades": unidades, "passo": 1})
        profissionais = profissionais.filter(horarios__unidade=unidade).distinct()

    especialidades = Especialidade.objects.filter(profissional__in=profissionais).distinct()
    try:
        especialidade = especialidades.filter(pk=int(request.GET.get("especialidade", ""))).first()
    except ValueError:
        especialidade = None
    if especialidade is None:
        return render(request, "clinica/agendar_especialidade.html", {
            "unidade": unidade, "unidades": unidades, "passo": 2,
            "especialidades": [(e, sum(1 for p in profissionais if p.especialidade_id == e.id)) for e in especialidades],
        })
    # Passo 3: quem pode atender no período que o paciente prefere, com o próximo horário de cada um
    periodo = _periodo_escolhido(request)
    da_especialidade = [p for p in profissionais if p.especialidade_id == especialidade.id]
    contagem = {"": 0}
    for p in da_especialidade:
        p.proximos = servicos.proximos_por_periodo(p, unidade=unidade)
        p.periodos = [nome for chave, nome, *_ in servicos.PERIODOS if chave in p.proximos]
        p.proximo = p.proximos.get(periodo) if periodo else min(p.proximos.values(), default=None)
        contagem[""] += 1 if p.proximos else 0
        for chave in p.proximos:
            contagem[chave] = contagem.get(chave, 0) + 1
    com_horario = sorted((p for p in da_especialidade if p.proximo), key=lambda p: (p.proximo, p.nome))
    sem_horario = [] if periodo else [p for p in da_especialidade if not p.proximo]
    return render(request, "clinica/agendar_profissional.html", {
        "unidade": unidade, "unidades": unidades, "especialidade": especialidade, "passo": 3,
        "profissionais": com_horario + sem_horario, "periodo": periodo,
        "base_query": (f"unidade={unidade.id}&" if unidade else "") + f"especialidade={especialidade.id}&",
        "abas_periodo": _abas_periodo({k: contagem.get(k, 0) for k in [""] + list(servicos.CHAVES_PERIODO)}),
        "nome_periodo": next((n for c, n, *_ in servicos.PERIODOS if c == periodo), ""),
    })


def agendar_escolher_horario(request, profissional_id):
    """Passos 4 e 5: o dia no calendário e o horário."""
    import calendar
    profissional = get_object_or_404(Profissional, pk=profissional_id, ativo=True, agendamento_online=True)
    unidades = servicos.unidades_do_profissional(profissional)
    unidade = _unidade_escolhida(request)
    if unidade not in unidades:
        unidade = unidades[0] if len(unidades) == 1 else None
    periodo = _periodo_escolhido(request)
    livres = dict(servicos.dias_com_horario(profissional, unidade=unidade, periodo=periodo or None))
    from urllib.parse import urlencode
    filtro = urlencode({k: v for k, v in [("unidade", unidade.id if unidade else ""), ("periodo", periodo)] if v})
    hoje = timezone.localdate()

    dia = _ler_data(request.GET.get("dia"))
    if dia not in livres:
        dia = None
    try:
        mes = datetime.strptime(request.GET.get("mes", ""), "%Y-%m").date()
    except ValueError:
        mes = (dia or (min(livres) if livres else hoje)).replace(day=1)
    ultimo = hoje + timedelta(days=settings.AGENDAMENTO["dias_a_frente"])
    mes = max(min(mes, ultimo.replace(day=1)), hoje.replace(day=1))

    semanas = []
    for semana in calendar.Calendar(firstweekday=6).monthdatescalendar(mes.year, mes.month):
        semanas.append([{"data": d, "fora": d.month != mes.month, "livre": d in livres and d.month == mes.month,
                         "qtd": len(livres.get(d, [])), "hoje": d == hoje} for d in semana])
    mes_anterior = (mes - timedelta(days=1)).replace(day=1)
    mes_seguinte = (mes + timedelta(days=32)).replace(day=1)
    return render(request, "clinica/agendar_horario.html", {
        "profissional": profissional, "unidades": unidades, "unidade": unidade, "passo": 5 if dia else 4,
        "semanas": semanas, "mes": mes, "dia": dia, "horarios": livres.get(dia, []), "tem_livres": bool(livres),
        "periodo": periodo, "abas_periodo": _abas_periodo(), "filtro": filtro + "&" if filtro else "",
        "base_query": f"unidade={unidade.id}&" if unidade else "",
        "nome_periodo": next((n for c, n, *_ in servicos.PERIODOS if c == periodo), ""),
        "mes_anterior": mes_anterior if mes_anterior >= hoje.replace(day=1) else None,
        "mes_seguinte": mes_seguinte if mes_seguinte <= ultimo else None,
        "dias_semana": ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"],
    })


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
        form = CadastroPacienteForm(request.POST, request.FILES, especialidade=profissional.especialidade)
        if form.is_valid():
            dados = form.cleaned_data
            try:
                with transaction.atomic():
                    paciente = servicos.salvar_paciente(dados)
                    agendamento = servicos.agendar(paciente, profissional, inicio, origem="online")
                    pedido = None
                    for campo, tipo in [
                        ("doc_identidade", "identidade"),
                        ("doc_carteirinha", "carteirinha"),
                        ("doc_pedido", "pedido"),
                    ]:
                        arquivo = dados.get(campo)
                        if arquivo:
                            doc = DocumentoPaciente.objects.create(
                                paciente=paciente, tipo=tipo, arquivo=arquivo,
                                nome_original=arquivo.name[:200],
                            )
                            if tipo == "pedido":
                                pedido = doc
            except servicos.HorarioIndisponivel as erro:
                messages.error(request, str(erro))
                return redirect("agendar_horario", profissional_id=profissional.id)
            if agendamento.convenio_id and pedido:
                # Guia anexada: usa a autorização que já existe ou pede ao convênio na hora
                servicos.solicitar_autorizacao_automatica(agendamento, pedido)
            if agendamento.convenio_id is None and settings.ASAAS["cobrar_online"]:
                try:
                    servicos.criar_cobranca(agendamento)
                except ValueError:
                    pass  # sem valor cadastrado: a recepção cobra no dia
            return redirect("agendamento_pronto", token=agendamento.token)
    else:
        form = CadastroPacienteForm(especialidade=profissional.especialidade)

    return render(request, "clinica/agendar_dados.html", {
        "form": form, "profissional": profissional, "inicio": inicio,
        "unidade": servicos.unidade_do_horario(profissional, inicio), "passo": 6,
        "avisos_convenio": {str(c.id): c.aviso_paciente
                            for c in form.fields["convenio"].queryset if c.aviso_paciente},
    })


def agendamento_pronto(request, token):
    agendamento = get_object_or_404(Agendamento, token=token)
    return render(request, "clinica/agendamento_pronto.html", {
        "agendamento": agendamento, "link": servicos.link_confirmacao(agendamento),
        "autorizacao": servicos.situacao_autorizacao(agendamento),
        "solicitacao": agendamento.solicitacoes.order_by("-criada_em").first(),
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
                automacoes.ao_cancelar(agendamento)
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
    unidades = Unidade.objects.filter(ativa=True)
    unidade_id = request.GET.get("unidade", "")

    agendamentos = (
        Agendamento.objects.filter(inicio__date=dia)
        .select_related("paciente", "profissional", "convenio", "unidade")
        .order_by("inicio")
    )
    if prof_id:
        agendamentos = agendamentos.filter(profissional_id=prof_id)
    if unidade_id.isdigit():
        agendamentos = agendamentos.filter(unidade_id=unidade_id)

    resumo = {s: 0 for s, _ in Agendamento.STATUS}
    agendamentos = list(agendamentos)
    for a in agendamentos:
        resumo[a.status] += 1
        a.whatsapp = servicos.link_whatsapp(a)
        a.autorizacao_info = None
        if a.status not in (Agendamento.CANCELADO, Agendamento.ATENDIDO, Agendamento.FALTOU):
            a.autorizacao_info = servicos.situacao_autorizacao(a)
        a.cobranca_info = Cobranca.objects.filter(agendamento=a).first() if a.convenio_id is None else None

    return render(request, "clinica/agenda_dia.html", {
        "dia": dia,
        "anterior": dia - timedelta(days=1),
        "proximo": dia + timedelta(days=1),
        "agendamentos": agendamentos,
        "profissionais": profissionais,
        "prof_id": prof_id,
        "unidades": unidades,
        "unidade_id": unidade_id,
        "resumo": resumo,
    })


def _ler_data(texto, padrao=None):
    try:
        return datetime.strptime(texto or "", "%Y-%m-%d").date()
    except ValueError:
        return padrao


@grupo_requerido(RECEPCAO)
def marcar_consulta(request):
    """A recepção escolhe profissional, dia e horário livre e identifica o paciente pelo CPF."""
    profissionais = Profissional.objects.filter(ativo=True).select_related("especialidade")
    fonte = request.POST if request.method == "POST" else request.GET
    profissional = profissionais.filter(pk=fonte.get("profissional") or 0).first()
    dia = _ler_data(fonte.get("data"), timezone.localdate())
    livres = []
    if profissional:
        for ini, fim, vagas in servicos.horarios_com_vagas(profissional, dia, sem_antecedencia=True):
            u = servicos.unidade_do_horario(profissional, ini)
            livres.append({"valor": timezone.localtime(ini).strftime("%H:%M"), "inicio": ini,
                            "unidade": u.nome if u else "", "vagas": vagas})

    if request.method == "POST":
        form = MarcarConsultaForm(request.POST, request.FILES)
        horario = request.POST.get("horario", "")
        escolhido = next((h for h in livres if h["valor"] == horario), None)
        if not profissional or not escolhido:
            messages.error(request, "Escolha o profissional e um horário livre.")
        elif form.is_valid():
            d = form.cleaned_data
            paciente = form.paciente
            with transaction.atomic():
                if paciente is None:
                    paciente = Paciente.objects.create(
                        cpf=d["cpf"], nome=d["nome"].strip(), data_nascimento=d["data_nascimento"],
                        telefone=d["telefone"], convenio=d["convenio"],
                        numero_carteirinha=d["numero_carteirinha"],
                    )
                else:
                    paciente.convenio = d["convenio"]
                    if d["numero_carteirinha"]:
                        paciente.numero_carteirinha = d["numero_carteirinha"]
                    if d["telefone"]:
                        paciente.telefone = d["telefone"]
                    paciente.save()
                for campo, tipo in [("doc_identidade", "identidade"), ("doc_carteirinha", "carteirinha")]:
                    arquivo = d.get(campo)
                    if arquivo:
                        DocumentoPaciente.objects.create(paciente=paciente, tipo=tipo, arquivo=arquivo,
                                                         nome_original=arquivo.name[:200])
                try:
                    ag = servicos.agendar(paciente, profissional, escolhido["inicio"], origem="recepcao",
                                          observacoes=d["observacoes"], sem_antecedencia=True)
                except servicos.HorarioIndisponivel as erro:
                    messages.error(request, str(erro))
                    return redirect(f"{reverse('marcar_consulta')}?profissional={profissional.id}&data={dia:%Y-%m-%d}")
            local = timezone.localtime(ag.inicio)
            messages.success(request, f"Consulta marcada: {paciente.nome} com {profissional.nome}, "
                                      f"{local:%d/%m às %H:%M}{' · ' + ag.unidade.nome if ag.unidade else ''}.")
            return redirect(f"{reverse('agenda_dia')}?data={dia:%Y-%m-%d}")
    else:
        form = MarcarConsultaForm()

    return render(request, "clinica/marcar_consulta.html", {
        "form": form, "profissionais": profissionais, "profissional": profissional, "dia": dia,
        "anterior": dia - timedelta(days=1), "proximo": dia + timedelta(days=1),
        "livres": livres, "horario": request.POST.get("horario", ""),
    })


@grupo_requerido(RECEPCAO, PROFISSIONAL)
def paciente_por_cpf(request):
    """Dados do paciente para preencher o formulário depois de digitar o CPF (JSON)."""
    p = Paciente.objects.filter(cpf=servicos.so_numeros(request.GET.get("cpf", ""))).first()
    if not p:
        return JsonResponse({"encontrado": False})
    return JsonResponse({
        "encontrado": True, "nome": p.nome,
        "data_nascimento": p.data_nascimento.isoformat() if p.data_nascimento else "",
        "telefone": p.telefone, "convenio": p.convenio_id or "", "numero_carteirinha": p.numero_carteirinha,
        "tem_identidade": p.documentos.filter(tipo="identidade").exists(),
        "tem_carteirinha": p.documentos.filter(tipo="carteirinha").exists(),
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
            avisado = automacoes.ao_cancelar(agendamento)
            espera = servicos.lista_espera_para(agendamento.profissional, agendamento.inicio).count()
            if avisado and avisado.envio_status == EnvioAutomatico.ENVIADO:
                messages.success(request, f"Vaga oferecida automaticamente pelo WhatsApp a {avisado.nome} "
                                          f"(1º da lista de espera).")
            elif espera:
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
        resposta = HttpResponse(servicos.relatorio_csv(dados), content_type="text/csv; charset=utf-8")
        resposta["Content-Disposition"] = f'attachment; filename="relatorio_{inicio}_{fim}.csv"'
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
        "ia_ativa": ia.ativa(), "solicitacoes": paciente.solicitacoes.select_related("convenio")[:10],
        "cobrancas": paciente.cobrancas.all()[:10],
    })


@require_POST
@grupo_requerido(RECEPCAO, FATURAMENTO)
def documento_ia(request, pk):
    """Ler o documento com IA, ou aplicar ao cadastro o que a IA leu."""
    doc = get_object_or_404(DocumentoPaciente, pk=pk)
    paciente = doc.paciente
    if request.POST.get("acao") == "aplicar":
        dados = doc.dados_extraidos or {}
        mudou = []
        if dados.get("numero_carteirinha"):
            paciente.numero_carteirinha = dados["numero_carteirinha"][:30]
            mudou.append("carteirinha")
        if dados.get("validade_carteirinha"):
            try:
                paciente.validade_carteirinha = datetime.strptime(dados["validade_carteirinha"], "%Y-%m-%d").date()
                mudou.append("validade")
            except ValueError:
                pass
        paciente.save()
        messages.success(request, "Atualizado no cadastro: " + (", ".join(mudou) or "nada a aplicar") + ".")
    else:
        try:
            ia.ler_documento(doc)
            messages.success(request, "Documento lido. Confira os dados antes de aplicar.")
        except ia.IAErro as erro:
            messages.error(request, str(erro))
    return redirect("ficha_paciente", pk=paciente.pk)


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
    dia = _ler_data(request.GET.get("data"), hoje)
    agendamentos = (
        Agendamento.objects.filter(profissional=prof, inicio__date=dia)
        .exclude(status=Agendamento.CANCELADO)
        .select_related("paciente", "convenio", "unidade")
    )
    pendentes = (
        Agendamento.objects.filter(profissional=prof, status=Agendamento.CHEGOU, inicio__date__lt=hoje)
        .select_related("paciente")
    )
    # Próximos dias com pacientes (para o profissional se programar)
    from django.db.models import Count
    from django.db.models.functions import TruncDate
    proximos = (
        Agendamento.objects.filter(profissional=prof, inicio__date__gt=hoje,
                                   inicio__date__lte=hoje + timedelta(days=30))
        .exclude(status=Agendamento.CANCELADO)
        .annotate(dia=TruncDate("inicio", tzinfo=timezone.get_current_timezone()))
        .values("dia").annotate(total=Count("id")).order_by("dia")
    )
    return render(request, "clinica/meus_atendimentos.html", {
        "agendamentos": agendamentos, "pendentes": pendentes, "profissional": prof,
        "dia": dia, "hoje": hoje, "anterior": dia - timedelta(days=1), "proximo": dia + timedelta(days=1),
        "proximos": proximos,
        "pode_retroativo": hoje - timedelta(days=settings.AGENDAMENTO["dias_evolucao_retroativa"]) <= dia < hoje,
    })


@grupo_requerido(PROFISSIONAL)
def evolucao_retroativa(request):
    """
    O profissional busca o paciente pelo CPF e evolui atendimentos dos últimos dias
    (inclusive os trazidos do backup do sistema anterior) que ficaram sem evolução.
    """
    prof = _profissional_logado(request)
    if prof is None:
        raise PermissionDenied
    dias = settings.AGENDAMENTO["dias_evolucao_retroativa"]
    agora = timezone.now()
    limite = agora - timedelta(days=dias)
    cpf = servicos.so_numeros(request.GET.get("cpf") or request.POST.get("cpf") or "")
    paciente = Paciente.objects.filter(cpf=cpf).first() if cpf else None

    if request.method == "POST" and paciente:
        # Atendimento que aconteceu mas não estava na agenda: registra e abre a evolução
        try:
            ingenuo = datetime.strptime(request.POST.get("quando", ""), "%Y-%m-%dT%H:%M")
        except ValueError:
            messages.error(request, "Informe a data e a hora do atendimento.")
            return redirect(f"{reverse('evolucao_retroativa')}?cpf={cpf}")
        inicio = timezone.make_aware(ingenuo, timezone.get_current_timezone())
        if not (limite <= inicio <= agora):
            messages.error(request, f"A evolução retroativa vale para atendimentos dos últimos {dias} dias.")
            return redirect(f"{reverse('evolucao_retroativa')}?cpf={cpf}")
        # Atendimentos em grupo têm vários pacientes no mesmo horário: procura o deste paciente.
        existente = Agendamento.objects.filter(profissional=prof, inicio=inicio, paciente=paciente).exclude(
            status=Agendamento.CANCELADO).first()
        ag = existente or Agendamento.objects.create(
            paciente=paciente, profissional=prof, convenio=paciente.convenio,
            inicio=inicio, fim=inicio + timedelta(minutes=30), status=Agendamento.CHEGOU,
            observacoes="Atendimento registrado depois pelo profissional (evolução retroativa).",
        )
        return redirect("evoluir", pk=ag.pk)

    atendimentos = []
    if paciente:
        atendimentos = list(
            Agendamento.objects.filter(paciente=paciente, profissional=prof, inicio__gte=limite, inicio__lte=agora)
            .exclude(status=Agendamento.CANCELADO).select_related("convenio", "unidade").order_by("-inicio")
        )
        for a in atendimentos:
            ev = Evolucao.objects.filter(agendamento=a).first()
            a.evolucao_feita = bool(ev and ev.finalizada)
    elif cpf:
        messages.error(request, "Nenhum paciente com esse CPF. Confira o número ou se o backup já foi importado.")
    return render(request, "clinica/evolucao_retroativa.html", {
        "cpf": cpf, "paciente": paciente, "atendimentos": atendimentos, "dias": dias,
        "minimo": timezone.localtime(limite).strftime("%Y-%m-%dT%H:%M"),
        "maximo": timezone.localtime(agora).strftime("%Y-%m-%dT%H:%M"),
    })


@require_POST
@grupo_requerido(PROFISSIONAL)
def chamar_paciente(request, pk):
    prof = _profissional_logado(request)
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if prof is None or agendamento.profissional_id != prof.id:
        raise PermissionDenied
    try:
        servicos.chamar_paciente(agendamento)
        messages.success(request, f"{agendamento.paciente.nome} chamado(a) no painel.")
    except ValueError as erro:
        messages.error(request, str(erro))
    return redirect("meus_atendimentos")


@require_POST
@grupo_requerido(PROFISSIONAL)
def organizar_evolucao(request, pk):
    """Recebe o ditado e devolve o rascunho organizado pela IA (JSON)."""
    prof = _profissional_logado(request)
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if prof is None or agendamento.profissional_id != prof.id:
        raise PermissionDenied
    if not ia.ativa():
        return JsonResponse({"erro": "IA não configurada (ANTHROPIC_API_KEY no .env)."}, status=400)
    try:
        resultado = ia.organizar_evolucao(request.POST.get("texto", ""), str(prof.especialidade))
    except ia.IAErro as erro:
        return JsonResponse({"erro": str(erro)}, status=400)
    return JsonResponse(resultado)


@grupo_requerido(PROFISSIONAL)
def evoluir(request, pk):
    prof = _profissional_logado(request)
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if prof is None or agendamento.profissional_id != prof.id:
        raise PermissionDenied
    retroativa = (agendamento.status not in (Agendamento.CHEGOU, Agendamento.ATENDIDO)
                  and servicos.pode_evoluir_retroativo(agendamento))
    if agendamento.status not in (Agendamento.CHEGOU, Agendamento.ATENDIDO) and not retroativa:
        messages.error(request, "A recepção ainda não deu baixa na chegada deste paciente.")
        return redirect("meus_atendimentos")

    evolucao = Evolucao.objects.filter(agendamento=agendamento).first()
    if evolucao and evolucao.finalizada:
        return render(request, "clinica/evolucao_ver.html", {"evolucao": evolucao})

    com_certificado = bool(prof.certificado)
    if request.method == "POST":
        form = EvolucaoForm(request.POST, instance=evolucao, especialidade=prof.especialidade,
                            com_certificado=com_certificado)
        if form.is_valid():
            evolucao = form.save(commit=False)
            evolucao.agendamento = agendamento
            evolucao.profissional = prof
            evolucao.save()
            form.save_m2m()
            if "finalizar" in request.POST:
                try:
                    guia = servicos.finalizar_evolucao(
                        evolucao, senha_certificado=form.cleaned_data.get("senha_certificado"))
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
        form = EvolucaoForm(instance=evolucao, especialidade=prof.especialidade,
                            com_certificado=com_certificado)

    anteriores = (
        Evolucao.objects.filter(agendamento__paciente=agendamento.paciente, finalizada_em__isnull=False)
        .select_related("profissional", "agendamento")
        .order_by("-finalizada_em")[:10]
    )
    modelos = ModeloEvolucao.objects.filter(
        models_q(especialidade=prof.especialidade) | models_q(especialidade__isnull=True))
    return render(request, "clinica/evoluir.html", {
        "form": form, "agendamento": agendamento, "anteriores": anteriores, "modelos": modelos,
        "ia_ativa": ia.ativa(), "com_certificado": com_certificado,
        "retroativa": timezone.localtime(agendamento.inicio).date() < timezone.localdate(),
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
        if acao == "webservice":
            try:
                protocolo = tiss.enviar_lote_webservice(lote)
                messages.success(request, f"Lote enviado pelo webservice. Protocolo {protocolo}.")
            except tiss.TissErro as erro:
                messages.error(request, str(erro))
            return redirect("ver_lote", pk=pk)
        if acao == "importar":
            importar_form = ImportarRetornoForm(request.POST, request.FILES)
            if importar_form.is_valid():
                arquivo = importar_form.cleaned_data["arquivo"]
                bruto = arquivo.read()
                if arquivo.name.lower().endswith(".xml") or bruto.lstrip()[:5] == b"<?xml":
                    try:
                        ok, erros = tiss.importar_demonstrativo_xml(bruto, convenio=lote.convenio)
                    except tiss.TissErro as erro:
                        ok, erros = 0, [str(erro)]
                    messages.success(request, f"{ok} guia(s) atualizada(s).")
                    for e in erros[:20]:
                        messages.error(request, e)
                    return redirect("ver_lote", pk=pk)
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


@grupo_requerido(PROFISSIONAL, RECEPCAO)
def baixar_assinatura(request, pk, formato):
    """Baixa o conteúdo assinado (.txt) ou a assinatura (.p7s) para conferir no validar.iti.gov.br."""
    evolucao = get_object_or_404(Evolucao, pk=pk)
    if not evolucao.assinatura_p7s:
        raise Http404
    prof = _profissional_logado(request)
    if not request.user.is_superuser and (prof is None or prof.id != evolucao.profissional_id):
        raise PermissionDenied
    nome = f"evolucao_{evolucao.pk}"
    if formato == "txt":
        resposta = HttpResponse(evolucao.conteudo_assinado.encode("utf-8"), content_type="text/plain; charset=utf-8")
        resposta["Content-Disposition"] = f'attachment; filename="{nome}.txt"'
    elif formato == "p7s":
        import base64
        resposta = HttpResponse(base64.b64decode(evolucao.assinatura_p7s), content_type="application/pkcs7-signature")
        resposta["Content-Disposition"] = f'attachment; filename="{nome}.txt.p7s"'
    else:
        raise Http404
    return resposta


# ===========================================================================
# WEBHOOKS (chamados pelo WhatsApp e pelo Asaas, sem login)
# ===========================================================================
@csrf_exempt
def webhook_whatsapp(request):
    conf = settings.WHATSAPP
    if request.method == "GET":
        # Verificação feita pela Meta ao cadastrar o webhook.
        if (conf["verify_token"] and request.GET.get("hub.mode") == "subscribe"
                and request.GET.get("hub.verify_token") == conf["verify_token"]):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("token inválido")
    if request.method != "POST":
        return HttpResponse(status=405)
    if conf["app_secret"]:
        if not whatsapp.assinatura_valida(request.body, request.headers.get("X-Hub-Signature-256", "")):
            return HttpResponseForbidden("assinatura inválida")
    elif not settings.DEBUG:
        return HttpResponseForbidden("WHATSAPP_APP_SECRET não configurado")
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=400)
    for msg in whatsapp.extrair_mensagens(payload):
        automacoes.tratar_mensagem_recebida(msg)
    return HttpResponse("ok")


@csrf_exempt
@require_POST
def webhook_asaas(request):
    esperado = settings.ASAAS["webhook_token"]
    if not esperado or request.headers.get("asaas-access-token") != esperado:
        return HttpResponseForbidden("token inválido")
    try:
        evento = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=400)
    asaas.processar_webhook(evento)
    return JsonResponse({"ok": True})


# ===========================================================================
# PESQUISA DE SATISFAÇÃO (link público enviado ao paciente)
# ===========================================================================
def pesquisa(request, token):
    pesquisa = get_object_or_404(PesquisaSatisfacao.objects.select_related("agendamento__profissional"), token=token)
    if request.method == "POST" and pesquisa.respondida_em is None:
        try:
            nota = int(request.POST.get("nota", ""))
        except ValueError:
            nota = -1
        if 0 <= nota <= 10:
            pesquisa.nota = nota
            pesquisa.comentario = request.POST.get("comentario", "")[:2000]
            pesquisa.respondida_em = timezone.now()
            pesquisa.save()
            return redirect("pesquisa", token=token)
        messages.error(request, "Escolha uma nota de 0 a 10.")
    return render(request, "clinica/pesquisa.html", {"pesquisa": pesquisa, "notas": range(11)})


# ===========================================================================
# COBRANÇA PARTICULAR (Pix)
# ===========================================================================
@grupo_requerido(RECEPCAO)
def cobrar(request, pk):
    """Cria a cobrança do atendimento particular e abre a tela com o Pix."""
    agendamento = get_object_or_404(Agendamento, pk=pk)
    existente = Cobranca.objects.filter(agendamento=agendamento).first()
    if existente:
        return redirect("ver_cobranca", pk=existente.pk)
    if request.method == "POST":
        try:
            valor = servicos._decimal(request.POST.get("valor", "")) or None
            cobranca = servicos.criar_cobranca(agendamento, valor=valor)
            return redirect("ver_cobranca", pk=cobranca.pk)
        except ValueError as erro:
            messages.error(request, str(erro))
    return render(request, "clinica/cobrar.html", {"agendamento": agendamento})


@grupo_requerido(RECEPCAO)
def ver_cobranca(request, pk):
    cobranca = get_object_or_404(Cobranca.objects.select_related("paciente", "agendamento"), pk=pk)
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "recebido":
                servicos.registrar_recebimento(cobranca, request.POST.get("forma", "dinheiro"))
                if settings.ASAAS["nfse_automatica"] and asaas.configurado():
                    try:
                        asaas.emitir_nfse(cobranca)
                    except asaas.AsaasErro as erro:
                        messages.warning(request, f"Nota fiscal não emitida: {erro}")
                messages.success(request, "Pagamento registrado.")
            elif acao == "gerar_pix":
                asaas.criar_pix(cobranca)
                messages.success(request, "Pix gerado.")
            elif acao == "nota":
                asaas.emitir_nfse(cobranca)
                messages.success(request, "Nota fiscal solicitada.")
            elif acao == "cancelar" and cobranca.status == Cobranca.PENDENTE:
                if cobranca.asaas_id:
                    asaas.cancelar(cobranca)
                cobranca.status = Cobranca.CANCELADA
                cobranca.save(update_fields=["status"])
                messages.info(request, "Cobrança cancelada.")
        except (ValueError, asaas.AsaasErro) as erro:
            messages.error(request, str(erro))
        return redirect("ver_cobranca", pk=pk)
    texto = f"Olá, {cobranca.paciente.primeiro_nome}! Segue o Pix de R$ {cobranca.valor} ({cobranca.descricao})."
    if cobranca.pix_copia_cola:
        texto += f"\n\nPix copia e cola:\n{cobranca.pix_copia_cola}"
    return render(request, "clinica/cobranca.html", {
        "cobranca": cobranca, "asaas_ativo": asaas.configurado(), "formas": Cobranca.FORMAS,
        "link_whatsapp": servicos.link_whatsapp_texto(cobranca.paciente.telefone, texto),
    })


@grupo_requerido(RECEPCAO, FATURAMENTO)
def cobrancas(request):
    status = request.GET.get("status", Cobranca.PENDENTE)
    lista = Cobranca.objects.select_related("paciente")
    if status:
        lista = lista.filter(status=status)
    return render(request, "clinica/cobrancas.html", {
        "cobrancas": lista[:200], "status": status, "opcoes": Cobranca.STATUS,
    })


# ===========================================================================
# MENSAGENS AUTOMÁTICAS (histórico)
# ===========================================================================
@grupo_requerido(RECEPCAO)
def mensagens(request):
    tipo = request.GET.get("tipo", "")
    lista = EnvioAutomatico.objects.select_related("paciente")
    if tipo:
        lista = lista.filter(tipo=tipo)
    tipos = EnvioAutomatico.objects.values_list("tipo", flat=True).distinct().order_by("tipo")
    return render(request, "clinica/mensagens.html", {
        "envios": lista[:300], "tipo": tipo, "tipos": tipos,
        "whatsapp_ativo": whatsapp.conta_configurada(),
    })


# ===========================================================================
# PAINEL DE CHAMADA (TV da sala de espera)
# ===========================================================================
@grupo_requerido(RECEPCAO, PROFISSIONAL)
def painel(request):
    return render(request, "clinica/painel.html", {"nome_clinica": settings.CLINICA["nome"]})


@grupo_requerido(RECEPCAO, PROFISSIONAL)
def painel_dados(request):
    return JsonResponse({"chamadas": servicos.chamadas_do_painel()})


# ===========================================================================
# SOLICITAÇÃO DE AUTORIZAÇÃO À OPERADORA
# ===========================================================================
@grupo_requerido(RECEPCAO, FATURAMENTO)
def solicitacoes(request):
    lista = SolicitacaoAutorizacao.objects.select_related("paciente", "convenio", "procedimento")[:200]
    return render(request, "clinica/solicitacoes.html", {"solicitacoes": lista})


@grupo_requerido(RECEPCAO, FATURAMENTO)
def nova_solicitacao(request):
    inicial = {}
    paciente_id = request.GET.get("paciente")
    if paciente_id:
        paciente = get_object_or_404(Paciente, pk=paciente_id)
        inicial = {"paciente": paciente, "convenio": paciente.convenio}
        # Se a IA já leu um pedido médico deste paciente, aproveita os dados.
        doc = paciente.documentos.filter(dados_extraidos__isnull=False).order_by("-extraido_em").first()
        if doc and doc.dados_extraidos:
            d = doc.dados_extraidos
            inicial.update({
                "cid": (d.get("cid") or "")[:10],
                "medico_solicitante": " - ".join(x for x in [d.get("medico_solicitante"), d.get("crm")] if x)[:120],
                "quantidade": d.get("quantidade_sessoes") or 10,
                "indicacao_clinica": d.get("procedimento_solicitado") or "",
            })
    if request.method == "POST":
        form = SolicitacaoForm(request.POST)
        if form.is_valid():
            sol = form.save()
            return redirect("ver_solicitacao", pk=sol.pk)
    else:
        form = SolicitacaoForm(initial=inicial)
    return render(request, "clinica/solicitacao_nova.html", {"form": form})


@grupo_requerido(RECEPCAO, FATURAMENTO)
def ver_solicitacao(request, pk):
    sol = get_object_or_404(SolicitacaoAutorizacao.objects.select_related("paciente", "convenio"), pk=pk)
    resposta_form = RespostaSolicitacaoForm()
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "xml":
                servicos.preparar_solicitacao(sol)
                resposta = HttpResponse(sol.xml, content_type="application/xml")
                resposta["Content-Disposition"] = f'attachment; filename="solicitacao_{sol.pk}.xml"'
                return resposta
            if acao == "webservice":
                servicos.enviar_solicitacao(sol)
                sol.refresh_from_db()
                messages.success(request, f"Enviada. Situação: {sol.get_status_display()}.")
            elif acao == "resposta":
                resposta_form = RespostaSolicitacaoForm(request.POST)
                if resposta_form.is_valid():
                    dados = resposta_form.cleaned_data
                    servicos.aplicar_resposta_solicitacao(sol, {
                        "status": dados["status"], "senha": dados.get("senha", ""),
                        "numero_guia_operadora": dados.get("numero_guia_operadora", ""),
                        "validade": dados["validade"].isoformat() if dados.get("validade") else "",
                        "quantidade": str(dados.get("quantidade") or ""),
                        "protocolo": dados.get("protocolo", ""),
                        "mensagens": [dados.get("observacao", "")] if dados.get("observacao") else [],
                    })
                    messages.success(request, "Resposta registrada.")
                else:
                    return render(request, "clinica/solicitacao.html", {"sol": sol, "resposta_form": resposta_form,
                   "envio_automatico": servicos.envio_automatico_disponivel(sol.convenio)})
            return redirect("ver_solicitacao", pk=pk)
        except (ValueError, tiss.TissErro) as erro:
            messages.error(request, str(erro))
            return redirect("ver_solicitacao", pk=pk)
    return render(request, "clinica/solicitacao.html", {"sol": sol, "resposta_form": resposta_form,
                   "envio_automatico": servicos.envio_automatico_disponivel(sol.convenio)})


# ===========================================================================
# GLOSAS E RECURSOS
# ===========================================================================
@grupo_requerido(FATURAMENTO)
def glosas(request):
    conv_id = request.GET.get("convenio") or request.POST.get("convenio")
    guias_glosadas = Guia.objects.filter(status=Guia.GLOSADA).select_related("paciente", "convenio")
    if conv_id:
        guias_glosadas = guias_glosadas.filter(convenio_id=conv_id)
    if request.method == "POST":
        selecionadas = request.POST.getlist("guias")
        for g in guias_glosadas:
            texto = request.POST.get(f"just_{g.pk}")
            if texto is not None and texto != g.justificativa_recurso:
                g.justificativa_recurso = texto[:2000]
                g.save(update_fields=["justificativa_recurso"])
        if request.POST.get("acao") == "recurso":
            if not conv_id:
                messages.error(request, "Escolha o convênio antes de gerar o recurso.")
            else:
                try:
                    convenio = get_object_or_404(Convenio, pk=conv_id)
                    recurso = servicos.criar_recurso(convenio, guias_glosadas.filter(pk__in=selecionadas))
                    messages.success(request, f"Recurso {recurso.numero} gerado.")
                    return redirect("ver_recurso", pk=recurso.pk)
                except ValueError as erro:
                    messages.error(request, str(erro))
        else:
            messages.success(request, "Justificativas salvas.")
        return redirect(f"{request.path}?convenio={conv_id or ''}")
    return render(request, "clinica/glosas.html", {
        "guias": guias_glosadas, "convenios": Convenio.objects.filter(ativo=True), "conv_id": conv_id,
        "recursos": RecursoGlosa.objects.select_related("convenio")[:20],
    })


@grupo_requerido(FATURAMENTO)
def ver_recurso(request, pk):
    recurso = get_object_or_404(RecursoGlosa.objects.select_related("convenio"), pk=pk)
    if request.method == "POST":
        if request.POST.get("acao") == "xml":
            resposta = HttpResponse(recurso.xml, content_type="application/xml")
            resposta["Content-Disposition"] = f'attachment; filename="recurso_{recurso.convenio.registro_ans}_{recurso.numero}.xml"'
            return resposta
        if request.POST.get("acao") == "enviado":
            recurso.enviado_em = timezone.now()
            recurso.protocolo = request.POST.get("protocolo", "")[:50]
            recurso.save(update_fields=["enviado_em", "protocolo"])
            messages.success(request, "Recurso marcado como enviado.")
        return redirect("ver_recurso", pk=pk)
    return render(request, "clinica/recurso.html", {
        "recurso": recurso, "guias": recurso.guias.select_related("paciente"),
    })


# ===========================================================================
# IMPORTAR DADOS DO SISTEMA ANTERIOR (só administrador)
# ===========================================================================
def _so_admin(view):
    @wraps(view)
    @login_required
    def _view(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return _view


def _pasta_importacao(token):
    from pathlib import Path
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{32}", token or ""):
        raise Http404
    return Path(settings.MEDIA_ROOT) / "importacoes" / token


def _ler_pasta(pasta):
    from . import importacao
    pacote = importacao.Pacote()
    erros = []
    for arq in sorted(pasta.iterdir()):
        try:
            importacao.ler_arquivo(arq.name, arq.read_bytes(), pacote)
        except importacao.ImportacaoErro as erro:
            erros.append(str(erro))
    return pacote, erros


@_so_admin
def bloquear_horarios(request):
    """Envia a planilha de agendados do Konsist e bloqueia esses horários para novas marcações."""
    import uuid
    from . import bloqueios_planilha as bp

    token = request.session.get("bloqueios_planilha")
    arquivo = (_pasta_importacao(token) / "agendados.xlsx") if token else None
    contexto = {"ja_bloqueados": BloqueioAgenda.objects.filter(motivo=bp.MOTIVO).count()}

    if request.method == "POST":
        acao = request.POST.get("acao")
        if acao == "desfazer":
            n = bp.desfazer()
            messages.success(request, f"{n} bloqueio(s) apagado(s).")
            return redirect("bloquear_horarios")
        if acao == "descartar" and arquivo is not None:
            arquivo.unlink(missing_ok=True)
            request.session.pop("bloqueios_planilha", None)
            return redirect("bloquear_horarios")
        if acao == "enviar":
            enviado = request.FILES.get("arquivo")
            if not enviado or not enviado.name.lower().endswith(".xlsx"):
                messages.error(request, "Escolha a planilha .xlsx exportada do Konsist.")
                return redirect("bloquear_horarios")
            token = uuid.uuid4().hex
            arquivo = _pasta_importacao(token) / "agendados.xlsx"
            arquivo.parent.mkdir(parents=True)
            with open(arquivo, "wb") as destino:
                for pedaco in enviado.chunks():
                    destino.write(pedaco)
            request.session["bloqueios_planilha"] = token
        if arquivo is None or not arquivo.exists():
            messages.error(request, "Envie a planilha de novo.")
            return redirect("bloquear_horarios")
        try:
            itens = bp.ler_planilha(arquivo)
        except Exception as erro:  # planilha sem hora, colunas erradas, arquivo corrompido
            arquivo.unlink(missing_ok=True)
            request.session.pop("bloqueios_planilha", None)
            messages.error(request, str(erro) if isinstance(erro, ValueError) else "Não consegui ler a planilha.")
            return redirect("bloquear_horarios")
        bloqueios, avisos = bp.planejar(itens)
        if acao == "aplicar":
            criados = bp.aplicar(bloqueios)
            arquivo.unlink(missing_ok=True)
            request.session.pop("bloqueios_planilha", None)
            messages.success(request, f"Pronto: {criados} horário(s) bloqueado(s) "
                                      f"({len(bloqueios) - criados} já estavam bloqueados).")
            return redirect("bloquear_horarios")
        dias, agendas = bp.resumo(bloqueios)
        contexto.update({"previa": True, "linhas": len(itens), "total": len(bloqueios),
                         "agendas": agendas, "dias": dias, "avisos": avisos})
    return render(request, "clinica/bloquear_horarios.html", contexto)


@_so_admin
def importar_dados(request):
    import shutil
    import uuid
    from . import importacao

    token = request.session.get("importacao")
    pasta = _pasta_importacao(token) if token else None
    if pasta is not None and not pasta.exists():
        pasta, token = None, None

    if request.method == "POST":
        acao = request.POST.get("acao")
        if acao == "enviar":
            arquivos = request.FILES.getlist("arquivos")
            if not arquivos:
                messages.error(request, "Escolha pelo menos um arquivo.")
                return redirect("importar_dados")
            if pasta is not None:
                shutil.rmtree(pasta, ignore_errors=True)
            token = uuid.uuid4().hex
            pasta = _pasta_importacao(token)
            pasta.mkdir(parents=True)
            for f in arquivos:
                nome = f.name.replace("/", "_").replace("\\", "_")
                with open(pasta / nome, "wb") as destino:
                    for pedaco in f.chunks():
                        destino.write(pedaco)
            request.session["importacao"] = token
            request.session["importacao_tipos"] = {}
            acao = "simular"
        if pasta is None:
            messages.error(request, "Envie os arquivos de novo.")
            return redirect("importar_dados")
        if acao == "descartar":
            shutil.rmtree(pasta, ignore_errors=True)
            request.session.pop("importacao", None)
            return redirect("importar_dados")

        tipos = request.session.get("importacao_tipos", {})
        for chave_post, valor in request.POST.items():
            if chave_post.startswith("tipo::") and valor in importacao.COLUNAS:
                tipos[chave_post[len("tipo::"):]] = valor
        request.session["importacao_tipos"] = tipos
        pacote, erros_leitura = _ler_pasta(pasta)
        relatorio = importacao.importar(pacote, simular=(acao != "importar"), tipos=tipos)
        relatorio.avisos = erros_leitura + relatorio.avisos
        if acao == "importar":
            shutil.rmtree(pasta, ignore_errors=True)
            request.session.pop("importacao", None)
            messages.success(request, "Importação concluída. Confira os números abaixo.")
        return render(request, "clinica/importar.html", {
            "relatorio": relatorio, "pendente": acao != "importar",
            "tipos": [(k, importacao.NOMES_TIPO[k]) for k in importacao.ORDEM],
            "nomes_arquivos": sorted(p.name for p in pasta.iterdir()) if acao != "importar" else [],
        })

    return render(request, "clinica/importar.html", {
        "tipos": [(k, importacao.NOMES_TIPO[k]) for k in importacao.ORDEM],
        "colunas": [(importacao.NOMES_TIPO[k], list(importacao.COLUNAS[k].keys()), k) for k in importacao.ORDEM],
        "pendente_anterior": pasta is not None,
    })


@_so_admin
def modelo_planilha(request, tipo):
    from . import importacao
    if tipo not in importacao.COLUNAS:
        raise Http404
    resposta = HttpResponse(importacao.modelo_csv(tipo), content_type="text/csv; charset=utf-8")
    resposta["Content-Disposition"] = f'attachment; filename="{tipo}.csv"'
    return resposta


# ---------------------------------------------------------------------------
# Painel de gestão (administrador / grupo Gestão)
# ---------------------------------------------------------------------------
PERIODOS = [("mes", "Este mês"), ("mes_passado", "Mês passado"), ("3m", "Últimos 3 meses"),
            ("6m", "Últimos 6 meses"), ("12m", "Últimos 12 meses"), ("ano", "Este ano"), ("outro", "Escolher datas")]


def _periodo(request, hoje):
    escolha = request.GET.get("periodo", "mes")
    if escolha == "outro":
        try:
            inicio = datetime.strptime(request.GET.get("inicio", ""), "%Y-%m-%d").date()
            fim = datetime.strptime(request.GET.get("fim", ""), "%Y-%m-%d").date()
            if fim < inicio:
                inicio, fim = fim, inicio
            return escolha, inicio, fim
        except ValueError:
            escolha = "mes"
    if escolha == "mes_passado":
        fim = hoje.replace(day=1) - timedelta(days=1)
        return escolha, fim.replace(day=1), fim
    if escolha in ("3m", "6m", "12m"):
        meses = int(escolha[:-1])
        ano, mes = hoje.year, hoje.month - (meses - 1)
        while mes <= 0:
            ano, mes = ano - 1, mes + 12
        return escolha, hoje.replace(year=ano, month=mes, day=1), hoje
    if escolha == "ano":
        return escolha, hoje.replace(month=1, day=1), hoje
    return "mes", hoje.replace(day=1), hoje


@grupo_requerido("Gestão")
def painel_gestao(request):
    from . import gestao, graficos
    from .models import Convenio, Profissional
    hoje = timezone.localdate()
    escolha, inicio, fim = _periodo(request, hoje)
    profissional = Profissional.objects.filter(pk=request.GET.get("profissional") or None).first() \
        if (request.GET.get("profissional") or "").isdigit() else None
    conv_param = request.GET.get("convenio") or ""
    convenio = "particular" if conv_param == "particular" else (
        Convenio.objects.filter(pk=conv_param).first() if conv_param.isdigit() else None)

    atual = gestao.indicadores(inicio, fim, profissional, convenio)
    ant_ini, ant_fim = gestao.periodo_anterior(inicio, fim)
    anterior = gestao.indicadores(ant_ini, ant_fim, profissional, convenio)
    profs = gestao.por_profissional(inicio, fim, convenio) if not profissional else []
    convs = gestao.por_convenio(inicio, fim, profissional) if not convenio else []

    if request.GET.get("formato") == "csv":
        import csv
        import io
        saida = io.StringIO()
        w = csv.writer(saida, delimiter=";")
        w.writerow([f"Período {inicio:%d/%m/%Y} a {fim:%d/%m/%Y}"])
        w.writerow(["Indicador", "Valor", "Período anterior"])
        for chave_, nome in [("atendimentos", "Atendimentos"), ("comparecimento", "Comparecimento %"),
                             ("taxa_faltas", "Faltas %"), ("taxa_cancelamento", "Cancelamentos %"),
                             ("ocupacao", "Ocupação da agenda %"), ("producao", "Produção R$"),
                             ("recebido", "Recebido R$"), ("glosa", "Glosa %"), ("a_receber", "A receber R$"),
                             ("ticket_medio", "Ticket médio R$"), ("pacientes", "Pacientes atendidos"),
                             ("pacientes_novos", "Pacientes novos"), ("prazo_recebimento", "Prazo de recebimento (dias)"),
                             ("nps", "NPS")]:
            w.writerow([nome, atual[chave_], anterior[chave_]])
        for titulo_, linhas, colunas in [
            ("Por profissional", profs, ["atendimentos", "taxa_faltas", "ocupacao", "producao", "ticket_medio", "nps"]),
            ("Por convênio", convs, ["atendimentos", "producao", "recebido", "glosa", "prazo_recebimento", "a_receber"]),
        ]:
            if linhas:
                w.writerow([])
                w.writerow([titulo_])
                w.writerow(["Nome"] + colunas)
                for l in linhas:
                    w.writerow([l["nome"]] + [l[c] for c in colunas])
        resposta = HttpResponse("\ufeff" + saida.getvalue(), content_type="text/csv; charset=utf-8")
        resposta["Content-Disposition"] = f'attachment; filename="gestao_{inicio}_{fim}.csv"'
        return resposta

    serie = gestao.serie_mensal(fim, profissional, convenio)
    rotulos = [m["rotulo"] for m in serie]
    procs = gestao.procedimentos_mais_feitos(inicio, fim, profissional, convenio)
    glosas = gestao.motivos_glosa(inicio, fim, profissional, convenio)
    perfil = gestao.perfil_pacientes(inicio, fim, profissional, convenio)
    graf = {
        "atendimentos": graficos.barras(rotulos, [("Atendimentos", [m["atendimentos"] for m in serie])],
                                        "Atendimentos por mês"),
        "faltas": graficos.linha(rotulos, [m["taxa_faltas"] for m in serie], "Taxa de faltas por mês"),
        "receita": graficos.barras(rotulos, [("Convênios", [m["recebido_convenio"] for m in serie]),
                                             ("Particular", [m["recebido_particular"] for m in serie])],
                                   "Recebido por mês", formato="moeda"),
        "ocupacao": graficos.linha(rotulos, [m["ocupacao"] for m in serie], "Ocupação da agenda por mês"),
        "mapa": graficos.mapa_calor(gestao.mapa_demanda(inicio, fim, profissional, convenio),
                                    "Atendimentos por dia e hora"),
        "procedimentos": graficos.barras_horizontais([(p["nome"], p["n"], p["codigo"]) for p in procs],
                                                     "Procedimentos mais feitos"),
        "glosas": graficos.barras_horizontais([(g["nome"], g["valor"], f'{g["n"]} guia(s)') for g in glosas],
                                              "Motivos de glosa", formato="moeda"),
        "idades": graficos.barras_horizontais([(f["nome"] + " anos" if f["nome"] != "sem data" else "Sem data",
                                                f["n"], "") for f in perfil], "Idade dos pacientes"),
    }
    def moeda(v):
        return "—" if v is None else "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    def pct(v, suf="%"):
        return "—" if v is None else f"{v}{suf}".replace(".", ",")

    comp = gestao.comparar(atual, anterior)
    a = atual
    blocos = [
        ("Atendimento", [
            {"nome": "Atendimentos", "valor": a["atendimentos"], "var": comp.get("atendimentos"),
             "detalhe": f'{a["agendamentos"]} agendamento(s) · {a["cancelados"]} cancelado(s)'},
            {"nome": "Comparecimento", "valor": pct(a["comparecimento"]), "var": comp.get("comparecimento"),
             "detalhe": f'{a["faltas"]} falta(s) · {pct(a["taxa_faltas"])} de faltas'},
            {"nome": "Ocupação da agenda", "valor": pct(a["ocupacao"]), "var": comp.get("ocupacao"),
             "detalhe": "" if a["ocupacao"] is not None else "cadastre a grade de horários"},
            {"nome": "Pacientes atendidos", "valor": a["pacientes"], "var": comp.get("pacientes"),
             "detalhe": f'{a["pacientes_novos"]} novo(s) na clínica'},
            {"nome": "Satisfação (NPS)", "valor": pct(a["nps"], ""), "var": comp.get("nps"),
             "detalhe": f'{a["respostas_nps"]} resposta(s)'},
            {"nome": "Marcados online", "valor": pct(a["online"]), "var": None, "detalhe": "dos agendamentos"},
        ]),
        ("Financeiro", [
            {"nome": "Produção", "valor": moeda(a["producao"]), "var": comp.get("producao"),
             "detalhe": f'convênio {moeda(a["producao_convenio"])} · particular {moeda(a["producao_particular"])}'},
            {"nome": "Recebido", "valor": moeda(a["recebido"]), "var": comp.get("recebido"),
             "detalhe": f'convênio {moeda(a["recebido_convenio"])} · particular {moeda(a["recebido_particular"])}'},
            {"nome": "Ticket médio", "valor": moeda(a["ticket_medio"]), "var": comp.get("ticket_medio"),
             "detalhe": "produção ÷ atendimentos"},
            {"nome": "Glosa", "valor": pct(a["glosa"]), "var": comp.get("glosa"),
             "detalhe": f'{moeda(a["glosado"])} glosados'},
            {"nome": "A receber (convênios)", "valor": moeda(a["a_receber"]), "var": None,
             "detalhe": "hoje, guias já enviadas"},
            {"nome": "Prazo de recebimento", "valor": pct(a["prazo_recebimento"], " dias"), "var": None,
             "detalhe": "do atendimento ao pagamento"},
        ]),
    ]
    return render(request, "clinica/gestao.html", {
        "blocos": blocos,
        "inicio": inicio, "fim": fim, "escolha": escolha, "periodos": PERIODOS,
        "ant_inicio": ant_ini, "ant_fim": ant_fim,
        "a": atual,
        "profs": profs, "convs": convs, "serie": serie, "graf": graf, "procs": procs, "glosas": glosas,
        "perfil": perfil, "agora": gestao.situacao_atual(), "definicoes": gestao.DEFINICOES,
        "profissionais": Profissional.objects.filter(ativo=True).order_by("nome"),
        "convenios": Convenio.objects.order_by("nome"),
        "profissional": profissional, "convenio_sel": conv_param,
        "query": request.GET.urlencode(),
    })


@grupo_requerido(RECEPCAO, PROFISSIONAL, FATURAMENTO)
def buscar(request):
    """Busca rápida (Ctrl+K): pacientes por nome, CPF ou telefone."""
    termo = (request.GET.get("q") or "").strip()[:80]
    if len(termo) < 2:
        return JsonResponse({"resultados": []})
    numeros = servicos.so_numeros(termo)
    filtro = models_q(nome__icontains=termo)
    for parte in termo.split()[1:]:
        filtro |= models_q(nome__icontains=termo.split()[0]) & models_q(nome__icontains=parte)
    if len(numeros) >= 3:
        filtro |= models_q(cpf__contains=numeros) | models_q(telefone__contains=numeros)
    pacientes = Paciente.objects.filter(filtro).select_related("convenio").order_by("nome")[:8]
    return JsonResponse({"resultados": [{
        "nome": p.nome,
        "detalhe": " · ".join(x for x in [
            p.cpf_formatado if p.cpf else "", p.data_nascimento.strftime("%d/%m/%Y") if p.data_nascimento else "",
            p.convenio.nome if p.convenio else "Particular"] if x),
        "url": reverse("ficha_paciente", args=[p.pk]),
    } for p in pacientes]})


# ===========================================================================
# SIMULADOR DA CONVERSA NO WHATSAPP (teste sem conta da Meta)
# ===========================================================================
def _simulador_liberado(request):
    return settings.AMBIENTE_TESTE or settings.DEBUG or (request.user.is_authenticated and request.user.is_staff)


def simulador_whatsapp(request):
    """
    Imita o WhatsApp do paciente: cada mensagem passa pela mesma conversa (clinica/conversa.py)
    que vai atender no WhatsApp de verdade. Só no ambiente de teste ou para a equipe.
    """
    import random
    from . import conversa
    from .forms import validar_arquivo
    if not _simulador_liberado(request):
        raise Http404
    sim = request.session.get("simulador")
    if not sim or request.POST.get("acao") == "nova":
        if sim:
            ConversaWhatsApp.objects.filter(telefone=sim["telefone"], simulada=True).delete()
        # Número fictício para o teste: 55 61 9000 + 5 dígitos
        sim = {"telefone": f"55619000{random.randint(0, 99999):05d}", "historico": []}

    if request.method == "POST" and request.POST.get("acao") != "nova":
        entrada, mostrar = None, None
        if request.FILES.get("arquivo"):
            arquivo = request.FILES["arquivo"]
            try:
                validar_arquivo(arquivo)
                entrada = {"tipo": "arquivo", "valor": "", "arquivo": arquivo}
                mostrar = f"📎 {arquivo.name}"
            except forms.ValidationError as erro:
                messages.error(request, " ".join(erro.messages))
        elif request.POST.get("opcao"):
            entrada = {"tipo": "botao", "valor": request.POST["opcao"]}
            mostrar = request.POST.get("titulo") or request.POST["opcao"]
        elif request.POST.get("texto", "").strip():
            entrada = {"tipo": "texto", "valor": request.POST["texto"].strip()[:500]}
            mostrar = entrada["valor"]
        if entrada:
            sim["historico"].append({"de": "paciente", "msg": {"tipo": "texto", "texto": mostrar}})
            for resposta in conversa.processar(sim["telefone"], entrada, simulada=True):
                sim["historico"].append({"de": "clinica", "msg": resposta})
            sim["historico"] = sim["historico"][-80:]
        request.session["simulador"] = sim
        return redirect(reverse("simulador_whatsapp") + "#fim")

    request.session["simulador"] = sim
    conv = ConversaWhatsApp.objects.filter(telefone=sim["telefone"]).first()
    return render(request, "clinica/simulador_whatsapp.html", {
        "historico": sim["historico"], "telefone": sim["telefone"],
        "etapa": conv.etapa if conv else "inicio", "pede_arquivo": bool(conv and conv.etapa.startswith("doc_")),
    })
