"""
Regras de negócio do sistema, separadas das telas para ficarem fáceis de testar.
"""
import csv
import hashlib
import io
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from xml.etree import ElementTree as ET

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from django.db.models import Count, Q

from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Cobranca, Evolucao, Guia, ItemGuia, ListaEspera, Lote,
    Paciente, PesquisaSatisfacao, Profissional, RecursoGlosa, SolicitacaoAutorizacao,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# CPF
# ---------------------------------------------------------------------------
def so_numeros(texto):
    return "".join(c for c in (texto or "") if c.isdigit())


def cpf_valido(cpf):
    cpf = so_numeros(cpf)
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(cpf[i]) * (tamanho + 1 - i) for i in range(tamanho))
        digito = (soma * 10) % 11 % 10
        if digito != int(cpf[tamanho]):
            return False
    return True


# ---------------------------------------------------------------------------
# Agenda
# ---------------------------------------------------------------------------
def _sobrepoe(inicio_a, fim_a, inicio_b, fim_b):
    return inicio_a < fim_b and inicio_b < fim_a


def horarios_livres(profissional, dia, agora=None, unidade=None, sem_antecedencia=False):
    """
    Devolve a lista de (início, fim) livres do profissional em um dia,
    a partir dos horários de atendimento cadastrados, descontando
    agendamentos existentes, bloqueios e horários muito próximos de agora.
    """
    agora = agora or timezone.now()
    antecedencia = timedelta(hours=0 if sem_antecedencia else settings.AGENDAMENTO["antecedencia_minima_horas"])
    tz = timezone.get_current_timezone()

    candidatos = []
    turnos = profissional.horarios.filter(dia_semana=dia.weekday())
    if unidade is not None:
        turnos = turnos.filter(unidade=unidade)
    for h in turnos:
        atual = timezone.make_aware(datetime.combine(dia, h.inicio), tz)
        fim_periodo = timezone.make_aware(datetime.combine(dia, h.fim), tz)
        passo = timedelta(minutes=h.duracao_minutos)
        while atual + passo <= fim_periodo:
            candidatos.append((atual, atual + passo))
            atual += passo

    if not candidatos:
        return []

    inicio_dia = min(c[0] for c in candidatos)
    fim_dia = max(c[1] for c in candidatos)

    ocupados = list(
        Agendamento.objects.filter(profissional=profissional, inicio__lt=fim_dia, fim__gt=inicio_dia)
        .exclude(status=Agendamento.CANCELADO)
        .values_list("inicio", "fim")
    )
    ocupados += list(
        BloqueioAgenda.objects.filter(profissional=profissional, inicio__lt=fim_dia, fim__gt=inicio_dia)
        .values_list("inicio", "fim")
    )

    livres = []
    for ini, fim in sorted(candidatos):
        if ini < agora + antecedencia:
            continue
        if any(_sobrepoe(ini, fim, o_ini, o_fim) for o_ini, o_fim in ocupados):
            continue
        livres.append((ini, fim))
    return livres


def unidade_do_horario(profissional, inicio):
    """Em qual unidade o profissional atende nesse horário (None = endereço principal)."""
    local = timezone.localtime(inicio)
    turno = (
        profissional.horarios.filter(dia_semana=local.weekday(), inicio__lte=local.time(), fim__gt=local.time())
        .select_related("unidade").first()
    )
    return turno.unidade if turno else None


def unidades_do_profissional(profissional):
    from .models import Unidade
    return list(Unidade.objects.filter(horarios__profissional=profissional, ativa=True).distinct())


def dias_com_horario(profissional, a_partir_de=None, dias=None, unidade=None):
    """Próximos dias que têm pelo menos um horário livre: [(data, [horários])]."""
    hoje = timezone.localdate() if a_partir_de is None else a_partir_de
    dias = dias or settings.AGENDAMENTO["dias_a_frente"]
    resultado = []
    for n in range(dias):
        dia = hoje + timedelta(days=n)
        livres = horarios_livres(profissional, dia, unidade=unidade)
        if livres:
            resultado.append((dia, livres))
    return resultado


class HorarioIndisponivel(Exception):
    pass


def agendar(paciente, profissional, inicio, origem="recepcao", procedimento=None, observacoes="",
            sem_antecedencia=False):
    """
    Cria o agendamento conferindo, dentro de uma transação, se o horário
    ainda está livre (dois pacientes podem tentar o mesmo horário ao mesmo tempo).
    """
    livres = dict(horarios_livres(profissional, timezone.localtime(inicio).date(),
                                  sem_antecedencia=sem_antecedencia))
    if inicio not in livres:
        raise HorarioIndisponivel("Esse horário não está mais disponível.")
    try:
        with transaction.atomic():
            return Agendamento.objects.create(
                paciente=paciente,
                profissional=profissional,
                procedimento=procedimento,
                convenio=paciente.convenio,
                unidade=unidade_do_horario(profissional, inicio),
                inicio=inicio,
                fim=livres[inicio],
                origem=origem,
                observacoes=observacoes,
            )
    except IntegrityError:
        raise HorarioIndisponivel("Esse horário acabou de ser ocupado. Escolha outro.")


def salvar_paciente(dados):
    """Cria o paciente ou atualiza o cadastro existente (o CPF identifica)."""
    cpf = so_numeros(dados["cpf"])
    campos = {
        "nome": dados["nome"].strip(),
        "data_nascimento": dados["data_nascimento"],
        "sexo": dados.get("sexo", ""),
        "telefone": so_numeros(dados["telefone"]),
        "email": dados.get("email", ""),
        "convenio": dados.get("convenio"),
        "numero_carteirinha": dados.get("numero_carteirinha", ""),
    }
    if "aceita_mensagens" in dados:
        campos["aceita_mensagens"] = bool(dados.get("aceita_mensagens"))
        if campos["aceita_mensagens"]:
            campos["mensagens_bloqueadas_em"] = None  # aceitou de novo: volta a receber
    if dados.get("aceite_lgpd"):
        campos["consentimento_lgpd_em"] = timezone.now()
    if not Paciente.objects.filter(cpf=cpf).exists():
        # Cadastro trazido do sistema anterior sem CPF: completa em vez de duplicar.
        antigo = Paciente.objects.filter(
            cpf__isnull=True, nome__iexact=campos["nome"], data_nascimento=campos["data_nascimento"],
        ).first()
        if antigo:
            antigo.cpf = cpf
            antigo.save(update_fields=["cpf"])
    paciente, _ = Paciente.objects.update_or_create(cpf=cpf, defaults=campos)
    return paciente


# ---------------------------------------------------------------------------
# Confirmação pelo WhatsApp
# ---------------------------------------------------------------------------
def link_confirmacao(agendamento):
    base = settings.CLINICA["url_publica"].rstrip("/")
    return f"{base}/c/{agendamento.token}/"


def mensagem_confirmacao(agendamento):
    local = timezone.localtime(agendamento.inicio)
    onde = ""
    if agendamento.unidade_id:
        u = agendamento.unidade
        onde = f" (unidade {u.nome}{', ' + u.endereco if u.endereco else ''})"
    return (
        f"Olá, {agendamento.paciente.nome.split()[0]}! "
        f"Seu atendimento na {settings.CLINICA['nome']}{onde} com {agendamento.profissional.nome} "
        f"está marcado para {local:%d/%m} às {local:%H:%M}. "
        f"Confirme ou cancele por aqui: {link_confirmacao(agendamento)}"
    )


from .integracoes import whatsapp  # noqa: E402

telefone_internacional = whatsapp.telefone_internacional


def link_whatsapp_texto(telefone, texto):
    return f"https://wa.me/{telefone_internacional(telefone)}?text={quote(texto)}"


def link_whatsapp(agendamento):
    """
    Link que abre o WhatsApp com a mensagem pronta (a recepção só aperta enviar).
    O envio automático, sem ninguém clicar, é feito pelo comando "enviar_lembretes".
    """
    return link_whatsapp_texto(agendamento.paciente.telefone, mensagem_confirmacao(agendamento))


# ---------------------------------------------------------------------------
# Lembrete automático pelo WhatsApp (API oficial do WhatsApp Business)
# ---------------------------------------------------------------------------
WhatsAppErro = whatsapp.WhatsAppErro


def whatsapp_configurado():
    return whatsapp.conta_configurada() and bool(whatsapp.template_de("lembrete"))


def _enviar_whatsapp_api(agendamento):
    """Envia o modelo de lembrete com 4 variáveis (e botões de resposta rápida, se o modelo tiver)."""
    local = timezone.localtime(agendamento.inicio)
    botoes = None
    if settings.WHATSAPP["template_botoes"]:
        botoes = [f"CONFIRMAR:{agendamento.token}", f"REMARCAR:{agendamento.token}"]
    return whatsapp.enviar_template(
        agendamento.paciente.telefone,
        whatsapp.template_de("lembrete"),
        [agendamento.paciente.nome.split()[0], agendamento.profissional.nome,
         f"{local:%d/%m} às {local:%H:%M}", link_confirmacao(agendamento)],
        botoes=botoes,
    )


def agendamentos_para_lembrar(agora=None):
    agora = agora or timezone.now()
    limite = agora + timedelta(hours=settings.WHATSAPP["horas_antes"])
    return (
        Agendamento.objects.filter(
            status=Agendamento.AGENDADO, inicio__gt=agora, inicio__lte=limite,
            lembrete_enviado_em__isnull=True,
        )
        .select_related("paciente", "profissional")
        .order_by("inicio")
    )


def enviar_lembretes(agora=None, simular=None, enviar=_enviar_whatsapp_api):
    """
    Manda o lembrete para quem tem atendimento nas próximas horas e ainda não confirmou.
    Sem a API configurada (ou com simular=True) só lista, sem enviar nem marcar nada.
    Devolve (enviados, falhas, simulados) como listas de agendamentos.
    """
    if simular is None:
        simular = not whatsapp_configurado()
    enviados, falhas, simulados = [], [], []
    for ag in agendamentos_para_lembrar(agora):
        if ag.paciente.mensagens_bloqueadas_em:
            continue
        if simular:
            simulados.append(ag)
            continue
        try:
            enviar(ag)
        except WhatsAppErro as erro:
            log.warning("Falha no lembrete do agendamento %s: %s", ag.pk, erro)
            falhas.append((ag, str(erro)))
            continue
        ag.lembrete_enviado_em = timezone.now()
        ag.save(update_fields=["lembrete_enviado_em"])
        enviados.append(ag)
    return enviados, falhas, simulados


# ---------------------------------------------------------------------------
# Recepção
# ---------------------------------------------------------------------------
TRANSICOES = {
    "confirmar": ({Agendamento.AGENDADO}, Agendamento.CONFIRMADO),
    "chegou": ({Agendamento.AGENDADO, Agendamento.CONFIRMADO}, Agendamento.CHEGOU),
    "faltou": ({Agendamento.AGENDADO, Agendamento.CONFIRMADO}, Agendamento.FALTOU),
    "cancelar": ({Agendamento.AGENDADO, Agendamento.CONFIRMADO}, Agendamento.CANCELADO),
    "desfazer_chegada": ({Agendamento.CHEGOU}, Agendamento.CONFIRMADO),
}


def mudar_status(agendamento, acao):
    permitidos, novo = TRANSICOES[acao]
    if agendamento.status not in permitidos:
        raise ValueError(
            f"Não é possível '{acao}' um agendamento com status {agendamento.get_status_display()}."
        )
    agendamento.status = novo
    if novo == Agendamento.CONFIRMADO and not agendamento.confirmado_em:
        agendamento.confirmado_em = timezone.now()
    if novo == Agendamento.CHEGOU:
        agendamento.chegada_em = timezone.now()
    agendamento.save()
    return agendamento


# ---------------------------------------------------------------------------
# Autorizações
# ---------------------------------------------------------------------------
def autorizacao_para(paciente, convenio, especialidade, dia):
    """A autorização válida mais antiga (vence primeiro) para esse atendimento."""
    if convenio is None:
        return None
    candidatas = Autorizacao.objects.filter(
        paciente=paciente, convenio=convenio, especialidade=especialidade, encerrada=False,
    ).filter(Q(validade__isnull=True) | Q(validade__gte=dia)).order_by(
        "validade", "data_autorizacao", "pk",
    )
    for aut in candidatas:
        if aut.sessoes_restantes > 0:
            return aut
    return None


def situacao_autorizacao(agendamento):
    """
    Para a agenda da recepção: None se não se aplica (particular),
    senão (autorizacao_ou_None, [avisos]).
    """
    if agendamento.convenio_id is None:
        return None
    dia = timezone.localtime(agendamento.inicio).date()
    aut = autorizacao_para(
        agendamento.paciente, agendamento.convenio, agendamento.profissional.especialidade, dia,
    )
    if aut is None:
        sol = agendamento.solicitacoes.order_by("-criada_em").first()
        if sol:
            return None, [f"guia {situacao_solicitacao(sol)}"]
        return None, ["sem autorização válida"]
    return aut, aut.alertas(dia)


def autorizacoes_com_alerta(dia=None):
    dia = dia or timezone.localdate()
    resultado = []
    for aut in (Autorizacao.objects.filter(encerrada=False)
                .select_related("paciente", "convenio", "especialidade")
                .annotate(usadas=Count("guias"))):
        avisos = aut.alertas(dia)
        if avisos:
            resultado.append((aut, avisos))
    return resultado


# ---------------------------------------------------------------------------
# Lista de espera
# ---------------------------------------------------------------------------
def lista_espera_para(profissional, inicio=None):
    """Quem está esperando por esse profissional (ou por qualquer um da especialidade)."""
    qs = ListaEspera.objects.filter(
        resolvido_em__isnull=True, especialidade=profissional.especialidade,
    ).filter(Q(profissional__isnull=True) | Q(profissional=profissional))
    if inicio is not None:
        hora = timezone.localtime(inicio).hour
        periodo = "manha" if hora < 12 else "tarde"
        qs = qs.filter(Q(periodo="") | Q(periodo=periodo))
    return qs.order_by("criado_em")


def mensagem_vaga(espera, agendamento=None):
    nome = espera.nome.split()[0]
    base = settings.CLINICA["url_publica"].rstrip("/")
    if agendamento is not None:
        local = timezone.localtime(agendamento.inicio)
        quando = f" no dia {local:%d/%m} às {local:%H:%M} com {agendamento.profissional.nome}"
    else:
        quando = ""
    return (
        f"Olá, {nome}! Aqui é da {settings.CLINICA['nome']}. Abriu um horário{quando}. "
        f"Se quiser, responda esta mensagem ou marque direto em: {base}/agendar/"
    )


# ---------------------------------------------------------------------------
# Atendimento → Faturamento
# ---------------------------------------------------------------------------
@transaction.atomic
def pode_evoluir_retroativo(agendamento, agora=None):
    """Atendimento passado, dentro do prazo de evolução retroativa (padrão: 7 dias)."""
    agora = agora or timezone.now()
    limite = agora - timedelta(days=settings.AGENDAMENTO["dias_evolucao_retroativa"])
    return agendamento.status != Agendamento.CANCELADO and limite <= agendamento.inicio <= agora


def finalizar_evolucao(evolucao, senha_certificado=None):
    """
    Finaliza a evolução, marca o paciente como atendido e, se for convênio,
    já cria a guia no faturamento com os procedimentos realizados
    (é o equivalente à "importação" que hoje é feita no Konsist Faturamento).
    Se o profissional tem certificado ICP-Brasil cadastrado, a evolução é assinada.
    """
    if evolucao.finalizada:
        raise ValueError("Essa evolução já foi finalizada.")
    if not evolucao.texto.strip():
        raise ValueError("Escreva a evolução antes de finalizar.")

    agora = timezone.now()
    prof = evolucao.profissional
    if prof.certificado:
        from .integracoes import assinatura
        if not senha_certificado:
            raise ValueError("Digite a senha do seu certificado digital para assinar e finalizar.")
        conteudo = assinatura.conteudo_canonico(evolucao, agora)
        with prof.certificado.open("rb") as f:
            pfx = f.read()
        try:
            p7s, titular = assinatura.assinar(conteudo, pfx, senha_certificado)
        except assinatura.AssinaturaErro as erro:
            raise ValueError(str(erro))
        evolucao.conteudo_assinado = conteudo
        evolucao.assinatura_p7s = p7s
        evolucao.assinada_por = titular
        evolucao.assinada_em = agora

    evolucao.finalizada_em = agora
    evolucao.save()

    agendamento = evolucao.agendamento
    agendamento.status = Agendamento.ATENDIDO
    agendamento.save()

    if agendamento.convenio_id is None:
        return None  # particular: não gera guia

    dia = timezone.localtime(agendamento.inicio).date()
    autorizacao = autorizacao_para(
        agendamento.paciente, agendamento.convenio, agendamento.profissional.especialidade, dia,
    )
    guia = Guia.objects.create(
        agendamento=agendamento,
        paciente=agendamento.paciente,
        convenio=agendamento.convenio,
        profissional=agendamento.profissional,
        data_atendimento=dia,
        numero_carteirinha=agendamento.paciente.numero_carteirinha,
        autorizacao=autorizacao,
        senha_autorizacao=autorizacao.senha if autorizacao else "",
        numero_guia_operadora=autorizacao.numero_guia_operadora if autorizacao else "",
    )
    procedimentos = list(evolucao.procedimentos.all())
    if not procedimentos and agendamento.procedimento:
        procedimentos = [agendamento.procedimento]
    for proc in procedimentos:
        ItemGuia.objects.create(
            guia=guia,
            procedimento=proc,
            valor_unitario=proc.valor_para(agendamento.convenio),
        )
    return guia


@transaction.atomic
def criar_lote(convenio, guias):
    guias = list(guias)
    if not guias:
        raise ValueError("Selecione pelo menos uma guia.")
    for g in guias:
        if g.convenio_id != convenio.id:
            raise ValueError(f"A guia {g.numero_guia_prestador} é de outro convênio.")
        if g.status != Guia.CONFERIDA:
            raise ValueError(f"A guia {g.numero_guia_prestador} ainda não foi conferida.")
    ultimo = convenio.lotes.order_by("-numero").first()
    lote = Lote.objects.create(convenio=convenio, numero=(ultimo.numero + 1) if ultimo else 1)
    for g in guias:
        g.lote = lote
        g.status = Guia.EM_LOTE
        g.save()
    lote.xml = gerar_xml_lote(lote)
    lote.save()
    return lote


# ---------------------------------------------------------------------------
# Retorno do convênio: pagamentos e glosas
# ---------------------------------------------------------------------------
def _decimal(texto):
    texto = (texto or "").strip().replace("R$", "").replace(" ", "")
    if not texto:
        return None
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return Decimal(texto).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"Valor inválido: {texto!r}")


@transaction.atomic
def registrar_retorno(guia, valor_pago, valor_glosado=None, motivo="", dia=None):
    """
    Registra o que o convênio pagou. Se pagou menos que o cobrado, a diferença
    é glosa (a menos que o valor glosado venha explícito).
    """
    if guia.status not in (Guia.ENVIADA, Guia.EM_LOTE, Guia.GLOSADA, Guia.PAGA):
        raise ValueError(f"A guia {guia.numero_guia_prestador} ainda não foi enviada ao convênio.")
    total = guia.valor_total
    valor_pago = Decimal(valor_pago or 0)
    if valor_glosado is None:
        valor_glosado = max(total - valor_pago, Decimal("0"))
    valor_glosado = Decimal(valor_glosado)
    if valor_pago < 0 or valor_glosado < 0:
        raise ValueError("Valores não podem ser negativos.")
    if valor_glosado > 0 and not motivo.strip():
        motivo = "Motivo não informado"
    guia.valor_pago = valor_pago
    guia.valor_glosado = valor_glosado
    guia.motivo_glosa = motivo.strip()[:255] if valor_glosado > 0 else ""
    guia.retorno_em = dia or timezone.localdate()
    guia.status = Guia.GLOSADA if valor_glosado > 0 else Guia.PAGA
    guia.save()
    return guia


def importar_retorno_csv(arquivo_texto, convenio=None):
    """
    Importa o demonstrativo do convênio em CSV (separado por ; ou ,) com as colunas:
        guia ; valor_pago ; valor_glosado ; motivo
    "guia" pode ser o nº da guia da clínica ou o nº da guia da operadora.
    Devolve (quantidade_ok, [erros]).
    """
    amostra = arquivo_texto[:2000]
    try:
        dialeto = csv.Sniffer().sniff(amostra, delimiters=";,")
    except csv.Error:
        class dialeto(csv.excel):
            delimiter = ";"
    leitor = csv.reader(io.StringIO(arquivo_texto), dialeto)
    ok, erros = 0, []
    for n, linha in enumerate(leitor, start=1):
        if not linha or not any(c.strip() for c in linha):
            continue
        numero = linha[0].strip()
        if n == 1 and not any(ch.isdigit() for ch in numero):
            continue  # cabeçalho
        qs = Guia.objects.filter(Q(numero_guia_prestador=numero) | Q(numero_guia_operadora=numero))
        if convenio is not None:
            qs = qs.filter(convenio=convenio)
        guias = list(qs[:2])
        if len(guias) != 1:
            erros.append(f"linha {n}: guia {numero!r} {'não encontrada' if not guias else 'ambígua'}")
            continue
        try:
            pago = _decimal(linha[1] if len(linha) > 1 else "") or Decimal("0")
            glosado = _decimal(linha[2]) if len(linha) > 2 else None
            motivo = linha[3] if len(linha) > 3 else ""
            registrar_retorno(guias[0], pago, glosado, motivo)
            ok += 1
        except ValueError as erro:
            erros.append(f"linha {n}: {erro}")
    return ok, erros


# ---------------------------------------------------------------------------
# Relatórios
# ---------------------------------------------------------------------------
def relatorio(inicio, fim):
    """Números do período [inicio, fim] (datas, inclusive)."""
    ags = Agendamento.objects.filter(inicio__date__gte=inicio, inicio__date__lte=fim)

    por_prof = []
    linhas = (
        ags.values("profissional").annotate(
            total=Count("id"),
            atendidos=Count("id", filter=Q(status=Agendamento.ATENDIDO)),
            faltas=Count("id", filter=Q(status=Agendamento.FALTOU)),
            cancelados=Count("id", filter=Q(status=Agendamento.CANCELADO)),
            online=Count("id", filter=Q(origem="online")),
        )
    )
    nomes = dict(Profissional.objects.values_list("id", "nome"))
    dias_trabalhados = defaultdict(set)
    for prof_id, inicio_ag in ags.filter(status=Agendamento.ATENDIDO).values_list("profissional", "inicio"):
        dias_trabalhados[prof_id].add(timezone.localtime(inicio_ag).date())
    for l in linhas:
        validos = l["total"] - l["cancelados"]
        l["nome"] = nomes.get(l["profissional"], "?")
        l["taxa_faltas"] = round(100 * l["faltas"] / validos, 1) if validos else 0
        dias = len(dias_trabalhados[l["profissional"]])
        l["media_dia"] = round(l["atendidos"] / dias, 1) if dias else 0
        por_prof.append(l)
    por_prof.sort(key=lambda l: l["nome"])

    guias = Guia.objects.filter(data_atendimento__gte=inicio, data_atendimento__lte=fim) \
        .select_related("convenio").prefetch_related("itens")
    por_conv = defaultdict(lambda: {"guias": 0, "faturado": Decimal(0), "pago": Decimal(0),
                                    "glosado": Decimal(0), "a_receber": Decimal(0)})
    for g in guias:
        c = por_conv[g.convenio.nome]
        total = g.valor_total
        c["guias"] += 1
        c["faturado"] += total
        c["pago"] += g.valor_pago or 0
        c["glosado"] += g.valor_glosado or 0
        if g.status not in (Guia.PAGA, Guia.GLOSADA):
            c["a_receber"] += total
    por_conv = [dict(nome=k, **v) for k, v in sorted(por_conv.items())]
    for c in por_conv:
        c["taxa_glosa"] = round(100 * c["glosado"] / c["faturado"], 1) if c["faturado"] else 0

    glosas = (
        guias.filter(valor_glosado__gt=0).values("motivo_glosa")
        .annotate(qtd=Count("id")).order_by("-qtd")[:10]
    )
    pesquisas = PesquisaSatisfacao.objects.filter(
        agendamento__inicio__date__gte=inicio, agendamento__inicio__date__lte=fim, nota__isnull=False,
    )
    notas = list(pesquisas.values_list("nota", flat=True))
    nps = None
    if notas:
        promotores = sum(1 for n in notas if n >= 9)
        detratores = sum(1 for n in notas if n <= 6)
        nps = round(100 * (promotores - detratores) / len(notas))
    comentarios = list(pesquisas.exclude(comentario="").select_related("agendamento__profissional")
                       .order_by("-respondida_em")[:10])
    cobrancas = Cobranca.objects.filter(criada_em__date__gte=inicio, criada_em__date__lte=fim)
    totais = {
        "particular_recebido": sum((c.valor for c in cobrancas if c.status == Cobranca.PAGA), Decimal(0)),
        "particular_pendente": sum((c.valor for c in cobrancas if c.status == Cobranca.PENDENTE), Decimal(0)),
        "pesquisas": len(notas),
        "nota_media": round(sum(notas) / len(notas), 1) if notas else None,
        "nps": nps,
        "agendamentos": ags.count(),
        "atendidos": ags.filter(status=Agendamento.ATENDIDO).count(),
        "faltas": ags.filter(status=Agendamento.FALTOU).count(),
        "faturado": sum((c["faturado"] for c in por_conv), Decimal(0)),
        "pago": sum((c["pago"] for c in por_conv), Decimal(0)),
        "glosado": sum((c["glosado"] for c in por_conv), Decimal(0)),
        "espera": ListaEspera.objects.filter(resolvido_em__isnull=True).count(),
    }
    return {"por_profissional": por_prof, "por_convenio": por_conv, "glosas": list(glosas),
            "totais": totais, "comentarios": comentarios}


def relatorio_csv(dados):
    """Planilha (CSV com ;) para abrir no Excel."""
    saida = io.StringIO()
    saida.write("\ufeff")
    w = csv.writer(saida, delimiter=";")
    br = lambda v: str(v).replace(".", ",")  # noqa: E731
    w.writerow(["Profissional", "Agendamentos", "Atendidos", "Faltas", "% faltas",
                "Cancelados", "Marcados online", "Média por dia"])
    for l in dados["por_profissional"]:
        w.writerow([l["nome"], l["total"], l["atendidos"], l["faltas"], br(l["taxa_faltas"]),
                    l["cancelados"], l["online"], br(l["media_dia"])])
    w.writerow([])
    w.writerow(["Convênio", "Guias", "Faturado", "Pago", "Glosado", "% glosa", "A receber"])
    for c in dados["por_convenio"]:
        w.writerow([c["nome"], c["guias"]] + [br(f"{c[k]:.2f}") for k in ("faturado", "pago", "glosado")]
                   + [br(c["taxa_glosa"]), br(f"{c['a_receber']:.2f}")])
    t = dados["totais"]
    w.writerow([])
    w.writerow(["Particular recebido", br(f"{t['particular_recebido']:.2f}")])
    w.writerow(["Particular pendente", br(f"{t['particular_pendente']:.2f}")])
    if t["nps"] is not None:
        w.writerow(["Pesquisas respondidas", t["pesquisas"]])
        w.writerow(["Nota média", br(t["nota_media"])])
        w.writerow(["NPS", t["nps"]])
    return saida.getvalue()


# ---------------------------------------------------------------------------
# Cobrança de particulares (Pix / dinheiro / cartão)
# ---------------------------------------------------------------------------
def criar_cobranca(agendamento, valor=None):
    """Cria (ou devolve) a cobrança de um atendimento particular. Gera Pix se o Asaas estiver ligado."""
    from .integracoes import asaas
    existente = Cobranca.objects.filter(agendamento=agendamento).first()
    if existente:
        return existente
    if agendamento.convenio_id:
        raise ValueError("Atendimento de convênio: a cobrança é pela guia, não pelo paciente.")
    proc = agendamento.procedimento
    if valor is None:
        valor = proc.valor_particular if proc else Decimal(0)
    if not valor:
        raise ValueError("Informe o valor (o procedimento não tem valor particular cadastrado).")
    local = timezone.localtime(agendamento.inicio)
    cobranca = Cobranca.objects.create(
        agendamento=agendamento, paciente=agendamento.paciente, valor=valor,
        descricao=f"{proc.descricao if proc else 'Atendimento'} - {agendamento.profissional.nome} - {local:%d/%m/%Y %H:%M}",
    )
    if asaas.configurado():
        try:
            asaas.criar_pix(cobranca)
        except asaas.AsaasErro as erro:
            log.warning("Pix não gerado para a cobrança %s: %s", cobranca.pk, erro)
    return cobranca


def registrar_recebimento(cobranca, forma):
    if cobranca.status == Cobranca.PAGA:
        raise ValueError("Essa cobrança já está paga.")
    cobranca.status = Cobranca.PAGA
    cobranca.forma = forma
    cobranca.pago_em = timezone.now()
    cobranca.save(update_fields=["status", "forma", "pago_em"])
    return cobranca


# ---------------------------------------------------------------------------
# Recurso de glosa
# ---------------------------------------------------------------------------
@transaction.atomic
def criar_recurso(convenio, guias):
    from .integracoes import tiss
    guias = list(guias)
    if not guias:
        raise ValueError("Selecione pelo menos uma guia glosada.")
    for g in guias:
        if g.convenio_id != convenio.id or g.status != Guia.GLOSADA:
            raise ValueError(f"A guia {g.numero_guia_prestador} não é uma guia glosada deste convênio.")
        if not g.justificativa_recurso.strip():
            raise ValueError(f"Escreva a justificativa da guia {g.numero_guia_prestador}.")
    ultimo = convenio.recursos.order_by("-numero").first()
    recurso = RecursoGlosa.objects.create(convenio=convenio, numero=(ultimo.numero + 1) if ultimo else 1)
    for g in guias:
        g.recurso = recurso
        g.status = Guia.EM_RECURSO
        g.save(update_fields=["recurso", "status"])
    recurso.xml = tiss.gerar_xml_recurso(recurso)
    recurso.save(update_fields=["xml"])
    return recurso


# ---------------------------------------------------------------------------
# Solicitação de autorização
# ---------------------------------------------------------------------------
def preparar_solicitacao(sol):
    from .integracoes import tiss
    if not sol.paciente.numero_carteirinha:
        raise ValueError("O paciente não tem número de carteirinha cadastrado.")
    sol.xml = tiss.gerar_xml_solicitacao(sol)
    sol.save(update_fields=["xml"])
    return sol


def aplicar_resposta_solicitacao(sol, resposta):
    """Grava a resposta da operadora e, se autorizada, já cria a autorização com senha e sessões."""
    sol.status = resposta["status"]
    sol.protocolo = resposta.get("protocolo", "") or sol.protocolo
    if resposta.get("mensagens"):
        sol.resposta = "\n".join(resposta["mensagens"])[:2000]
    if sol.status == SolicitacaoAutorizacao.AUTORIZADA and sol.autorizacao_id is None:
        validade = None
        if resposta.get("validade"):
            try:
                validade = datetime.strptime(resposta["validade"][:10], "%Y-%m-%d").date()
            except ValueError:
                validade = None
        qtd = int(resposta["quantidade"]) if str(resposta.get("quantidade") or "").isdigit() else sol.quantidade
        sol.autorizacao = Autorizacao.objects.create(
            paciente=sol.paciente, convenio=sol.convenio, especialidade=sol.profissional.especialidade,
            senha=resposta.get("senha", ""), numero_guia_operadora=resposta.get("numero_guia_operadora", ""),
            validade=validade, sessoes_autorizadas=qtd,
            observacoes=f"Criada pela solicitação {sol.pk}",
        )
    sol.save()
    return sol


def envio_automatico_disponivel(convenio):
    """A operadora recebe a solicitação sozinha? (webservice TISS ou operadora simulada no teste)"""
    if convenio is None:
        return False
    return bool(convenio.ws_url_solicitacao) or (convenio.autorizacao_simulada and settings.AMBIENTE_TESTE)


def enviar_solicitacao(sol, enviar=None):
    """Monta o XML, envia para a operadora e grava a resposta (autorizada já vira Autorização)."""
    from .integracoes import tiss
    preparar_solicitacao(sol)
    if sol.convenio.autorizacao_simulada and settings.AMBIENTE_TESTE and not sol.convenio.ws_url_solicitacao:
        resposta = tiss.resposta_simulada(sol)
    else:
        resposta = tiss.enviar_solicitacao_webservice(sol, enviar=enviar)
    if resposta.get("status") not in dict(SolicitacaoAutorizacao.STATUS):
        resposta["status"] = SolicitacaoAutorizacao.ENVIADA
    return aplicar_resposta_solicitacao(sol, resposta)


def _quantidade_padrao(especialidade):
    nome = (especialidade.nome if especialidade else "").lower()
    return 10 if any(p in nome for p in ("fisio", "pilates", "rpg", "fono", "psico", "acupun")) else 1


def _sem_acento(texto):
    import unicodedata
    texto = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in texto if unicodedata.category(c) != "Mn").lower()


def nomes_conferem(nome_guia, nome_paciente):
    """Mesmo primeiro e último nome (ou dois nomes em comum), sem ligar para acento e "de/da/dos"."""
    ligacoes = {"de", "da", "do", "das", "dos", "e"}
    a = [p for p in _sem_acento(nome_guia).replace(".", " ").split() if p not in ligacoes]
    b = [p for p in _sem_acento(nome_paciente).replace(".", " ").split() if p not in ligacoes]
    if not a or not b or a[0] != b[0]:
        return False
    return a[-1] == b[-1] or len(set(a) & set(b)) >= 2


def conferir_antes_de_enviar(sol, lido=None, verificar=None, hoje=None):
    """
    Confere o que dá para conferir sem ninguém olhar. Devolve a lista de pendências
    (vazia = pode enviar ao convênio). `lido` é o que a IA leu da guia (ou None se a IA está desligada).
    """
    from .integracoes import tiss
    hoje = hoje or timezone.localdate()
    pendencias = []
    paciente, convenio = sol.paciente, sol.convenio

    if not (paciente.numero_carteirinha or "").strip():
        pendencias.append("Falta o número da carteirinha do convênio.")
    else:
        resultado = None
        try:
            if verificar is not None:
                resultado = verificar(paciente, convenio)
            elif convenio.ws_url_elegibilidade:
                resultado = tiss.verificar_elegibilidade_webservice(paciente, convenio)
            elif convenio.autorizacao_simulada and settings.AMBIENTE_TESTE:
                resultado = tiss.elegibilidade_simulada(paciente)
        except tiss.TissErro as erro:
            log.warning("Elegibilidade de %s não consultada: %s", paciente.pk, erro)  # a operadora confere no pedido
        if resultado and resultado.get("elegivel") is False:
            motivo = "; ".join(resultado.get("mensagens") or []) or "a operadora não confirmou a carteirinha"
            pendencias.append(f"Carteirinha não está ativa no convênio ({motivo}).")

    if lido:
        tipo = lido.get("tipo_documento")
        if tipo == "ilegivel":
            pendencias.append("A foto da guia está ilegível.")
        elif tipo and tipo != "pedido_medico":
            pendencias.append("O arquivo enviado não parece uma guia ou pedido médico.")
        else:
            nome = (lido.get("nome_paciente") or "").strip()
            if not nome:
                pendencias.append("Não deu para ler o nome do paciente na guia.")
            elif not nomes_conferem(nome, paciente.nome):
                pendencias.append(f"O nome na guia ({nome}) não confere com o do cadastro.")
            data_texto = (lido.get("data_pedido") or "").strip()
            try:
                data_pedido = datetime.strptime(data_texto[:10], "%Y-%m-%d").date()
            except ValueError:
                data_pedido = None
            dias = settings.AUTORIZACAO_GUIA_VALIDADE_DIAS
            if data_pedido is None:
                pendencias.append("Não deu para ler a data da guia.")
            elif data_pedido > hoje:
                pendencias.append(f"A data da guia ({data_pedido:%d/%m/%Y}) está no futuro.")
            elif (hoje - data_pedido).days > dias:
                pendencias.append(f"A guia é de {data_pedido:%d/%m/%Y} e passou do prazo de {dias} dias.")
    return pendencias


def _ler_guia(documento):
    """O que a IA leu da guia, ou None se a IA está desligada / não conseguiu."""
    if documento is None:
        return None
    if documento.dados_extraidos and "erro" not in documento.dados_extraidos:
        return documento.dados_extraidos
    from .integracoes import ia
    if not ia.ativa():
        return None
    try:
        return ia.ler_documento(documento) or None
    except Exception as erro:  # noqa: BLE001 - IA fora do ar não impede o pedido
        log.warning("IA não leu a guia %s: %s", documento.pk, erro)
        return None


def avisar_paciente_guia(sol):
    """WhatsApp para o paciente quando a guia muda de situação (uma vez por situação)."""
    from . import automacoes
    ag = sol.agendamento
    if ag is None:
        return None
    if sol.status == SolicitacaoAutorizacao.AUTORIZADA:
        aut = sol.autorizacao
        texto = "sua guia foi AUTORIZADA pelo convênio" + (f" (senha {aut.senha})" if aut and aut.senha else "")
    elif sol.status == SolicitacaoAutorizacao.NEGADA:
        texto = "o convênio NÃO autorizou a sua guia. A clínica vai entrar em contato para ver as opções"
    elif sol.status == SolicitacaoAutorizacao.REVISAO:
        texto = "precisamos de um ajuste para pedir a autorização: " + " ".join(sol.pendencias.splitlines())
    else:
        return None
    chave = f"guia:{sol.pk}:{sol.status}:{hashlib.md5(sol.pendencias.encode()).hexdigest()[:8]}"
    return automacoes.notificar(
        "guia", chave, ag.paciente.telefone,
        [ag.paciente.nome.split()[0], texto, link_confirmacao(ag)], paciente=ag.paciente,
    )


def processar_solicitacao(sol, enviar=None, verificar=None):
    """Lê a guia, confere, e envia ao convênio; se algo não confere, pede ajuste ao paciente."""
    lido = _ler_guia(sol.documento)
    if lido:
        quantidade = lido.get("quantidade_sessoes")
        if isinstance(quantidade, int) and quantidade > 0:
            sol.quantidade = quantidade
        if lido.get("procedimento_solicitado"):
            sol.indicacao_clinica = lido["procedimento_solicitado"][:500]
        sol.cid = (lido.get("cid") or sol.cid)[:10]
        medico = " - ".join(x for x in [lido.get("medico_solicitante"), lido.get("crm")] if x)[:120]
        sol.medico_solicitante = medico or sol.medico_solicitante

    pendencias = conferir_antes_de_enviar(sol, lido, verificar=verificar)
    if pendencias:
        sol.status = SolicitacaoAutorizacao.REVISAO
        sol.pendencias = "\n".join(pendencias)
        sol.save()
        avisar_paciente_guia(sol)
        return sol

    sol.status = SolicitacaoAutorizacao.RASCUNHO
    sol.pendencias = ""
    if sol.documento is not None and lido is None:
        sol.resposta = "Guia não conferida pela IA (leitura desligada ou indisponível)."
    sol.save()
    if envio_automatico_disponivel(sol.convenio):
        try:
            enviar_solicitacao(sol, enviar=enviar)
        except Exception as erro:  # noqa: BLE001 - fica para a rotina tentar de novo / recepção ver
            log.warning("Envio automático da solicitação %s falhou: %s", sol.pk, erro)
            sol.resposta = f"Envio automático falhou: {erro}"[:2000]
            sol.save(update_fields=["resposta"])
        else:
            avisar_paciente_guia(sol)
    return sol


def solicitar_autorizacao_automatica(agendamento, documento=None, enviar=None, verificar=None):
    """
    Depois do agendamento pelo convênio com a guia/pedido anexado:
    - se já existe autorização válida, o atendimento usa ela (nada a pedir);
    - senão abre a solicitação, confere a guia e a carteirinha e, se estiver tudo certo
      e a operadora tem webservice (ou é a simulada do teste), já envia e grava a resposta;
    - se algo não confere, a solicitação fica "Precisa de revisão" e o paciente é avisado
      para mandar uma guia nova pelo link do agendamento (reenvio entra aqui de novo).
    Devolve a Autorizacao existente, a SolicitacaoAutorizacao, ou None.
    Nunca derruba o agendamento: erro de envio fica registrado na solicitação.
    """
    from .models import Procedimento
    convenio = agendamento.convenio
    if convenio is None:
        return None
    prof = agendamento.profissional
    dia = timezone.localtime(agendamento.inicio).date()
    existente = autorizacao_para(agendamento.paciente, convenio, prof.especialidade, dia)
    if existente:
        return existente
    sol = agendamento.solicitacoes.exclude(status=SolicitacaoAutorizacao.NEGADA).order_by("-criada_em").first()
    if sol is not None and sol.status != SolicitacaoAutorizacao.REVISAO:
        return sol  # já está a caminho do convênio
    if sol is None:
        procedimento = agendamento.procedimento or Procedimento.objects.filter(especialidade=prof.especialidade).first()
        if procedimento is None:
            log.warning("Sem procedimento cadastrado para %s: solicitação automática não aberta.", prof.especialidade)
            return None
        sol = SolicitacaoAutorizacao(
            paciente=agendamento.paciente, convenio=convenio, profissional=prof, procedimento=procedimento,
            quantidade=_quantidade_padrao(prof.especialidade), agendamento=agendamento,
            indicacao_clinica=f"{prof.especialidade}: conforme guia/pedido médico anexado pelo paciente.",
        )
    if documento is not None:
        sol.documento = documento
    sol.save()
    return processar_solicitacao(sol, enviar=enviar, verificar=verificar)


def status_automatico_disponivel(convenio):
    return bool(convenio.ws_url_status) or (convenio.autorizacao_simulada and settings.AMBIENTE_TESTE)


def consultar_situacao(sol, enviar=None):
    """Pergunta ao convênio como está um pedido em análise e grava a resposta."""
    from .integracoes import tiss
    if sol.convenio.autorizacao_simulada and settings.AMBIENTE_TESTE and not sol.convenio.ws_url_status:
        resposta = tiss.status_simulado(sol)
    else:
        resposta = tiss.consultar_status_webservice(sol, enviar=enviar)
    antes = sol.status
    sol.consultada_em = timezone.now()
    if resposta.get("status") not in dict(SolicitacaoAutorizacao.STATUS):
        resposta["status"] = antes
    aplicar_resposta_solicitacao(sol, resposta)
    if sol.status != antes:
        avisar_paciente_guia(sol)
    return sol


def situacao_solicitacao(sol):
    """Texto curto para a agenda e para o paciente."""
    if sol.status == SolicitacaoAutorizacao.AUTORIZADA:
        return "autorizada"
    if sol.status == SolicitacaoAutorizacao.NEGADA:
        return "negada pelo convênio"
    if sol.status == SolicitacaoAutorizacao.REVISAO:
        return "precisa de revisão: " + " ".join(sol.pendencias.splitlines())
    if sol.status in (SolicitacaoAutorizacao.ENVIADA, SolicitacaoAutorizacao.EM_ANALISE):
        return "em análise no convênio"
    if envio_automatico_disponivel(sol.convenio):
        return "aguardando envio automático"
    return "aguardando envio pelo portal do convênio"


# ---------------------------------------------------------------------------
# Painel de chamada
# ---------------------------------------------------------------------------
def chamar_paciente(agendamento):
    if agendamento.status != Agendamento.CHEGOU:
        raise ValueError("Só dá para chamar quem já chegou.")
    agendamento.chamado_em = timezone.now()
    agendamento.save(update_fields=["chamado_em"])
    return agendamento


def nome_para_painel(nome):
    """Privacidade: no painel aparece só o primeiro nome e a inicial do último."""
    partes = nome.split()
    if len(partes) == 1:
        return partes[0]
    return f"{partes[0]} {partes[-1][0]}."


def chamadas_do_painel(limite=6):
    hoje = timezone.localdate()
    chamadas = (
        Agendamento.objects.filter(chamado_em__date=hoje)
        .select_related("paciente", "profissional").order_by("-chamado_em")[:limite]
    )
    return [{
        "id": a.pk,
        "chamado_em": a.chamado_em.isoformat(),
        "hora": timezone.localtime(a.chamado_em).strftime("%H:%M"),
        "paciente": nome_para_painel(a.paciente.nome),
        "profissional": a.profissional.nome,
        "sala": a.profissional.sala or "",
    } for a in chamadas]


# ---------------------------------------------------------------------------
# XML do lote
# ---------------------------------------------------------------------------
NS = "http://www.ans.gov.br/padroes/tiss/schemas"


def _el(pai, nome, texto=None):
    e = ET.SubElement(pai, f"{{{NS}}}{nome}")
    if texto is not None:
        e.text = str(texto)
    return e


def _calcular_hash(raiz):
    """
    Hash MD5 do conteúdo das tags (só os valores), sem o epílogo.
    ATENÇÃO: confira a regra exata de cálculo no Componente de Comunicação
    da versão TISS usada e valide com o arquivo XSD oficial antes de enviar.
    """
    partes = []
    for elemento in raiz.iter():
        if elemento.tag == f"{{{NS}}}epilogo":
            break
        if elemento.text and elemento.text.strip():
            partes.append(elemento.text.strip())
    return hashlib.md5("".join(partes).encode("iso-8859-1", errors="replace")).hexdigest()


def gerar_xml_lote(lote):
    """
    Gera o XML do lote de guias no formato da mensagem TISS.

    É um PONTO DE PARTIDA: a estrutura segue o padrão TISS, mas cada versão
    tem campos obrigatórios próprios e cada operadora tem exigências extras.
    Antes de usar de verdade, valide o arquivo com o XSD oficial da ANS
    (comando: python manage.py validar_xml <lote> <arquivo.xsd>).
    """
    convenio = lote.convenio
    if not convenio.versao_tiss:
        raise ValueError(f"Cadastre a versão TISS aceita pelo convênio {convenio}.")

    ET.register_namespace("ans", NS)
    agora = timezone.localtime()
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")

    cab = _el(raiz, "cabecalho")
    trans = _el(cab, "identificacaoTransacao")
    _el(trans, "tipoTransacao", "ENVIO_LOTE_GUIAS")
    _el(trans, "sequencialTransacao", lote.numero)
    _el(trans, "dataRegistroTransacao", agora.strftime("%Y-%m-%d"))
    _el(trans, "horaRegistroTransacao", agora.strftime("%H:%M:%S"))
    origem = _el(cab, "origem")
    _el(_el(origem, "identificacaoPrestador"), "codigoPrestadorNaOperadora", convenio.codigo_prestador)
    _el(_el(cab, "destino"), "registroANS", convenio.registro_ans)
    _el(cab, "Padrao", convenio.versao_tiss)

    corpo = _el(raiz, "prestadorParaOperadora")
    lote_el = _el(corpo, "loteGuias")
    _el(lote_el, "numeroLote", lote.numero)
    guias_el = _el(lote_el, "guiasTISS")

    for guia in lote.guias.select_related("paciente", "profissional").prefetch_related("itens__procedimento"):
        g = _el(guias_el, "guiaSP-SADT")
        cg = _el(g, "cabecalhoGuia")
        _el(cg, "registroANS", convenio.registro_ans)
        _el(cg, "numeroGuiaPrestador", guia.numero_guia_prestador)
        if guia.numero_guia_operadora:
            _el(g, "numeroGuiaOperadora", guia.numero_guia_operadora)
        if guia.senha_autorizacao:
            _el(_el(g, "dadosAutorizacao"), "senha", guia.senha_autorizacao)

        benef = _el(g, "dadosBeneficiario")
        _el(benef, "numeroCarteira", guia.numero_carteirinha)
        _el(benef, "atendimentoRN", "N")

        exec_el = _el(g, "dadosExecutante")
        contratado = _el(exec_el, "contratadoExecutante")
        _el(contratado, "codigoPrestadorNaOperadora", convenio.codigo_prestador)
        _el(exec_el, "CNES", settings.CLINICA["cnes"] or "9999999")

        procs = _el(g, "procedimentosExecutados")
        for item in guia.itens.all():
            p = _el(procs, "procedimentoExecutado")
            _el(p, "dataExecucao", guia.data_atendimento.strftime("%Y-%m-%d"))
            proc = _el(p, "procedimento")
            _el(proc, "codigoTabela", item.codigo_tabela)
            _el(proc, "codigoProcedimento", item.procedimento.codigo)
            _el(proc, "descricaoProcedimento", item.procedimento.descricao[:150])
            _el(p, "quantidadeExecutada", item.quantidade)
            _el(p, "valorUnitario", f"{item.valor_unitario:.2f}")
            _el(p, "valorTotal", f"{item.valor_total:.2f}")
            # ATENÇÃO: no TISS, conselho e UF vão como CÓDIGOS das tabelas de domínio
            # (não como "CREFITO" / "DF"). Ajuste aqui conforme a versão usada.
            equipe = _el(p, "equipeSadt")
            prof = _el(equipe, "codProfissional")
            _el(prof, "conselhoProfissional", guia.profissional.conselho)
            _el(equipe, "nomeProf", guia.profissional.nome)
            _el(equipe, "numeroConselhoProfissional", guia.profissional.numero_conselho)
            _el(equipe, "UF", guia.profissional.uf_conselho)
            _el(equipe, "CBOS", guia.profissional.cbo)

        _el(_el(g, "valorTotal"), "valorTotalGeral", f"{guia.valor_total:.2f}")

    epilogo = _el(raiz, "epilogo")
    _el(epilogo, "hash", _calcular_hash(raiz))

    ET.indent(raiz, space="  ")
    return '<?xml version="1.0" encoding="ISO-8859-1"?>\n' + ET.tostring(raiz, encoding="unicode")


def validar_xml(xml_texto, caminho_xsd):
    """Valida o XML contra o XSD oficial da ANS. Requer: pip install lxml"""
    from lxml import etree
    schema = etree.XMLSchema(etree.parse(caminho_xsd))
    doc = etree.fromstring(xml_texto.encode("iso-8859-1", errors="replace"))
    if schema.validate(doc):
        return []
    return [f"linha {e.line}: {e.message}" for e in schema.error_log]
