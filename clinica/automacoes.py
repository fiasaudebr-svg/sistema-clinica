"""
Automações: tudo o que o sistema faz sozinho.

- notificar(): manda um modelo de WhatsApp uma única vez por "chave" e registra em EnvioAutomatico.
- ao_cancelar(): oferece a vaga ao primeiro da lista de espera.
- tratar_mensagem_recebida(): respostas dos pacientes (botões, "SIM", "SAIR").
- rodar_rotinas(): o que roda a cada 15 minutos (comando "rotinas").

Sem WhatsApp configurado, as mensagens são registradas como "simuladas": nada é enviado,
mas dá para ver na tela "Mensagens" o que o sistema teria mandado.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from . import servicos
from .integracoes import whatsapp
from .models import (
    Agendamento, Autorizacao, Cobranca, DocumentoPaciente, EnvioAutomatico, ListaEspera, Paciente,
    PesquisaSatisfacao,
)

log = logging.getLogger(__name__)


def _url(caminho):
    return settings.CLINICA["url_publica"].rstrip("/") + caminho


# ---------------------------------------------------------------------------
# Envio com registro e sem repetição
# ---------------------------------------------------------------------------
def notificar(tipo, chave, telefone, variaveis, paciente=None, exige_consentimento=False, botoes=None,
              enviar=None):
    """
    Envia o modelo de WhatsApp do `tipo` uma única vez para a `chave`.
    Devolve o EnvioAutomatico criado, ou None se já tinha sido enviado / não pode enviar.
    """
    if paciente is not None:
        if paciente.mensagens_bloqueadas_em:
            return None
        if exige_consentimento and not paciente.aceita_mensagens:
            return None
    if EnvioAutomatico.objects.filter(chave=chave).exists():
        return None

    template = whatsapp.template_de(tipo)
    if not (whatsapp.conta_configurada() and template):
        status, detalhe = EnvioAutomatico.SIMULADO, f"Modelo '{tipo}' não configurado. Variáveis: {variaveis}"
    else:
        try:
            (enviar or whatsapp.enviar_template)(telefone, template, variaveis, botoes=botoes)
            status, detalhe = EnvioAutomatico.ENVIADO, f"Variáveis: {variaveis}"
        except whatsapp.WhatsAppErro as erro:
            log.warning("Falha ao enviar %s (%s): %s", tipo, chave, erro)
            status, detalhe = EnvioAutomatico.FALHA, str(erro)
    if status == EnvioAutomatico.FALHA:
        # Não grava a chave: na próxima rodada tenta de novo.
        return EnvioAutomatico(tipo=tipo, chave=chave, destino=telefone, paciente=paciente,
                               status=status, detalhe=detalhe)
    try:
        with transaction.atomic():
            return EnvioAutomatico.objects.create(
                tipo=tipo, chave=chave, destino=telefone, paciente=paciente, status=status, detalhe=detalhe,
            )
    except IntegrityError:
        return None


# ---------------------------------------------------------------------------
# 1. Vaga oferecida automaticamente
# ---------------------------------------------------------------------------
def ao_cancelar(agendamento):
    """Chamada sempre que um agendamento é cancelado. Avisa o primeiro da lista de espera."""
    if not settings.AUTOMACAO["vaga_automatica"] or agendamento.inicio <= timezone.now():
        return None
    for item in servicos.lista_espera_para(agendamento.profissional, agendamento.inicio):
        local = timezone.localtime(agendamento.inicio)
        envio = notificar(
            "vaga", f"vaga:{agendamento.pk}", item.telefone,
            [item.nome.split()[0], f"{local:%d/%m} às {local:%H:%M} com {agendamento.profissional.nome}",
             _url(f"/agendar/{agendamento.profissional_id}/")],
            paciente=item.paciente,
        )
        if envio is None or envio.status == EnvioAutomatico.FALHA:
            return None
        item.envio_status = envio.status
        if envio.status == EnvioAutomatico.ENVIADO:
            # Só marca como avisado se a mensagem saiu de verdade.
            item.avisado_em = timezone.now()
            item.save(update_fields=["avisado_em"])
        return item
    return None


# ---------------------------------------------------------------------------
# 2. Respostas dos pacientes pelo WhatsApp
# ---------------------------------------------------------------------------
PALAVRAS_SIM = {"sim", "s", "1", "confirmo", "confirmado", "confirmar", "ok", "vou", "estarei"}
PALAVRAS_SAIR = {"sair", "parar", "pare", "stop", "cancelar mensagens", "descadastrar"}


def pacientes_do_telefone(telefone_wa):
    """O WhatsApp às vezes manda o número sem o 9º dígito: compara DDD + últimos 8 dígitos."""
    num = whatsapp.so_numeros(telefone_wa)
    if num.startswith("55") and len(num) >= 12:
        num = num[2:]
    if len(num) < 10:
        return Paciente.objects.none()
    return Paciente.objects.filter(telefone__startswith=num[:2], telefone__endswith=num[-8:])


def _responder(telefone, texto, responder):
    if not whatsapp.conta_configurada():
        return
    try:
        (responder or whatsapp.enviar_texto)(telefone, texto)
    except whatsapp.WhatsAppErro as erro:
        log.warning("Falha ao responder %s: %s", telefone, erro)


def tratar_mensagem_recebida(msg, responder=None):
    """
    msg = {"telefone", "tipo", "valor"} (veja whatsapp.extrair_mensagens).
    Devolve o que foi feito: "confirmado", "remarcar", "saiu", "sem_acao".
    """
    telefone, valor = msg["telefone"], (msg.get("valor") or "").strip()
    texto = valor.lower().strip(" !.")
    agora = timezone.now()
    EnvioAutomatico.objects.create(
        tipo="resposta", chave=f"resposta:{telefone}:{agora.timestamp()}", destino=telefone,
        paciente=pacientes_do_telefone(telefone).first(), status=EnvioAutomatico.RECEBIDO, detalhe=valor[:1000],
    )

    agendamento = None
    acao = None
    if msg["tipo"] == "botao" and ":" in valor:
        acao, token = valor.split(":", 1)
        agendamento = Agendamento.objects.filter(token=token).first()
        acao = acao.upper()
    elif texto in PALAVRAS_SAIR:
        for p in pacientes_do_telefone(telefone):
            p.mensagens_bloqueadas_em = agora
            p.aceita_mensagens = False
            p.save(update_fields=["mensagens_bloqueadas_em", "aceita_mensagens"])
        _responder(telefone, "Pronto, você não vai mais receber mensagens automáticas da clínica.", responder)
        return "saiu"
    elif texto in PALAVRAS_SIM or "confirm" in texto:
        acao = "CONFIRMAR"
        agendamento = (
            Agendamento.objects.filter(
                paciente__in=pacientes_do_telefone(telefone), status=Agendamento.AGENDADO,
                inicio__gt=agora, inicio__lte=agora + timedelta(days=3),
            ).order_by("inicio").first()
        )
    elif "remarc" in texto or "desmarc" in texto:
        acao = "REMARCAR"
        agendamento = (
            Agendamento.objects.filter(
                paciente__in=pacientes_do_telefone(telefone),
                status__in=[Agendamento.AGENDADO, Agendamento.CONFIRMADO], inicio__gt=agora,
            ).order_by("inicio").first()
        )

    if agendamento is None:
        return "sem_acao"
    local = timezone.localtime(agendamento.inicio)
    if acao == "CONFIRMAR" and agendamento.status == Agendamento.AGENDADO:
        servicos.mudar_status(agendamento, "confirmar")
        _responder(telefone, f"Presença confirmada para {local:%d/%m} às {local:%H:%M}. Até lá!", responder)
        return "confirmado"
    if acao == "REMARCAR" and agendamento.pode_cancelar():
        servicos.mudar_status(agendamento, "cancelar")
        ao_cancelar(agendamento)
        _responder(telefone, "Tudo bem! Cancelamos o horário. Escolha um novo aqui: "
                   + _url(f"/agendar/{agendamento.profissional_id}/"), responder)
        return "remarcar"
    return "sem_acao"


# ---------------------------------------------------------------------------
# 3. Rotinas periódicas
# ---------------------------------------------------------------------------
def rotina_faltas(agora):
    """Mensagem para quem faltou nos últimos 3 dias, com o link para remarcar."""
    n = 0
    for ag in Agendamento.objects.filter(
        status=Agendamento.FALTOU, inicio__gte=agora - timedelta(days=3), inicio__lt=agora,
    ).select_related("paciente"):
        if notificar("falta", f"falta:{ag.pk}", ag.paciente.telefone,
                     [ag.paciente.primeiro_nome, _url(f"/agendar/{ag.profissional_id}/")], paciente=ag.paciente):
            n += 1
    return n


def rotina_autorizacoes(agora):
    """Avisa o paciente quando a autorização está vencendo ou acabando (para trazer novo pedido)."""
    n = 0
    for aut, avisos in servicos.autorizacoes_com_alerta(timezone.localdate(agora)):
        tipo_aviso = "vencida" if "vencida" in avisos else ("sessoes" if aut.sessoes_restantes <= 2 else "vence")
        texto = ", ".join(avisos)
        if notificar(
            "autorizacao", f"autorizacao:{aut.pk}:{tipo_aviso}", aut.paciente.telefone,
            [aut.paciente.primeiro_nome,
             f"sua autorização de {aut.especialidade} pelo {aut.convenio} está assim: {texto}. "
             f"Para não interromper o tratamento, traga um novo pedido médico"],
            paciente=aut.paciente,
        ):
            n += 1
    return n


def rotina_pesquisas(agora):
    horas = settings.AUTOMACAO["pesquisa_horas_depois"]
    n = 0
    for ag in Agendamento.objects.filter(
        status=Agendamento.ATENDIDO, fim__lte=agora - timedelta(hours=horas),
        fim__gte=agora - timedelta(days=2),
    ).filter(Q(pesquisa__isnull=True) | Q(pesquisa__respondida_em__isnull=True)).select_related("paciente"):
        if EnvioAutomatico.objects.filter(chave=f"pesquisa:{ag.pk}").exists():
            continue
        pesquisa, _ = PesquisaSatisfacao.objects.get_or_create(agendamento=ag)
        if notificar("pesquisa", f"pesquisa:{ag.pk}", ag.paciente.telefone,
                     [ag.paciente.primeiro_nome, _url(f"/pesquisa/{pesquisa.token}/")], paciente=ag.paciente):
            n += 1
    return n


def rotina_aniversarios(agora):
    hoje = timezone.localdate(agora)
    n = 0
    for p in Paciente.objects.filter(
        aceita_mensagens=True, mensagens_bloqueadas_em__isnull=True,
        data_nascimento__day=hoje.day, data_nascimento__month=hoje.month,
    ):
        if notificar("aniversario", f"aniversario:{p.pk}:{hoje.year}", p.telefone, [p.primeiro_nome],
                     paciente=p, exige_consentimento=True):
            n += 1
    return n


def rotina_reativacao(agora):
    """Convite para voltar: quem não vem há X dias e não tem nada marcado (no máximo 1 vez a cada 6 meses)."""
    dias = settings.AUTOMACAO["reativacao_dias"]
    limite = agora - timedelta(days=dias)
    n = 0
    candidatos = (
        Paciente.objects.filter(aceita_mensagens=True, mensagens_bloqueadas_em__isnull=True)
        .annotate(ultimo=Max("agendamentos__inicio", filter=Q(agendamentos__status=Agendamento.ATENDIDO)))
        .filter(ultimo__lt=limite)
        .exclude(agendamentos__inicio__gt=agora, agendamentos__status__in=[Agendamento.AGENDADO, Agendamento.CONFIRMADO])
    )
    for p in candidatos:
        if EnvioAutomatico.objects.filter(
            tipo="reativacao", paciente=p, criado_em__gte=agora - timedelta(days=180),
        ).exists():
            continue
        if notificar("reativacao", f"reativacao:{p.pk}:{agora:%Y-%m}", p.telefone,
                     [p.primeiro_nome, _url("/agendar/")], paciente=p, exige_consentimento=True):
            n += 1
    return n


def rotina_relatorio_mensal(agora):
    """No começo de cada mês, manda por e-mail o relatório do mês anterior."""
    if not settings.RELATORIO_EMAILS:
        return 0
    hoje = timezone.localdate(agora)
    fim = hoje.replace(day=1) - timedelta(days=1)
    inicio = fim.replace(day=1)
    chave = f"relatorio_mensal:{inicio:%Y-%m}"
    if EnvioAutomatico.objects.filter(chave=chave).exists():
        return 0
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string

    dados = servicos.relatorio(inicio, fim)
    contexto = {"inicio": inicio, "fim": fim, "CLINICA": settings.CLINICA, **dados}
    email = EmailMultiAlternatives(
        subject=f"Relatório de {inicio:%m/%Y} - {settings.CLINICA['nome']}",
        body=render_to_string("clinica/email_relatorio.txt", contexto),
        to=settings.RELATORIO_EMAILS,
    )
    email.attach_alternative(render_to_string("clinica/email_relatorio.html", contexto), "text/html")
    email.attach(f"relatorio_{inicio:%Y-%m}.csv", servicos.relatorio_csv(dados), "text/csv")
    email.send()
    EnvioAutomatico.objects.create(tipo="relatorio_mensal", chave=chave, canal="email",
                                   destino=", ".join(settings.RELATORIO_EMAILS)[:120],
                                   status=EnvioAutomatico.ENVIADO)
    return 1


def rotina_documentos_ia(agora, limite=10):
    """Lê com IA os documentos enviados que ainda não foram lidos."""
    from .integracoes import ia
    if not ia.ativa():
        return 0
    n = 0
    for doc in DocumentoPaciente.objects.filter(extraido_em__isnull=True).order_by("enviado_em")[:limite]:
        try:
            ia.ler_documento(doc)
            n += 1
        except ia.IAErro as erro:
            log.warning("IA não leu o documento %s: %s", doc.pk, erro)
            doc.dados_extraidos = {"erro": str(erro)}
            doc.extraido_em = timezone.now()
            doc.save(update_fields=["dados_extraidos", "extraido_em"])
    return n


def rotina_solicitacoes(agora):
    """
    Guias de autorização sem ninguém operar:
    - reenvia as que não chegaram à operadora (webservice fora do ar, por exemplo);
    - pergunta ao convênio a situação das que estão em análise (de 30 em 30 min)
      e avisa o paciente quando sai a resposta.
    """
    from .integracoes import tiss
    from .models import SolicitacaoAutorizacao
    n = 0
    for sol in (SolicitacaoAutorizacao.objects.filter(status=SolicitacaoAutorizacao.RASCUNHO,
                                                      agendamento__isnull=False)
                .select_related("convenio")[:20]):
        if not servicos.envio_automatico_disponivel(sol.convenio):
            continue
        try:
            servicos.enviar_solicitacao(sol)
            servicos.avisar_paciente_guia(sol)
            n += 1
        except Exception as erro:  # noqa: BLE001
            log.warning("Solicitação %s continua sem envio: %s", sol.pk, erro)

    limite = agora - timedelta(minutes=settings.AUTORIZACAO_CONSULTA_MINUTOS)
    for sol in (SolicitacaoAutorizacao.objects
                .filter(status__in=[SolicitacaoAutorizacao.ENVIADA, SolicitacaoAutorizacao.EM_ANALISE])
                .filter(Q(consultada_em__isnull=True) | Q(consultada_em__lte=limite))
                .select_related("convenio", "paciente")[:50]):
        if not servicos.status_automatico_disponivel(sol.convenio):
            continue
        try:
            servicos.consultar_situacao(sol)
            n += 1
        except (tiss.TissErro, ValueError) as erro:
            log.warning("Situação da solicitação %s não consultada: %s", sol.pk, erro)
            sol.consultada_em = agora
            sol.save(update_fields=["consultada_em"])
    return n


def rotina_notas_fiscais(agora):
    from .integracoes import asaas
    if not (asaas.configurado() and settings.ASAAS["nfse_automatica"]):
        return 0
    n = 0
    for cob in Cobranca.objects.filter(status=Cobranca.PAGA, nf_status="").exclude(asaas_id=""):
        try:
            asaas.emitir_nfse(cob)
            n += 1
        except asaas.AsaasErro as erro:
            log.warning("NFS-e da cobrança %s falhou: %s", cob.pk, erro)
            cob.nf_status = "erro"
            cob.save(update_fields=["nf_status"])
    return n


def rodar_rotinas(agora=None, somente=None):
    """Roda tudo (ou só as rotinas em `somente`). Cada rotina é independente: se uma falhar, as outras continuam."""
    agora = agora or timezone.now()
    resultado = {}
    if somente:
        for nome in somente:
            try:
                resultado[nome] = ROTINAS[nome](agora)
            except Exception:  # noqa: BLE001
                log.exception("Rotina %s falhou", nome)
                resultado[nome] = "erro"
        return resultado
    try:
        enviados, falhas, simulados = servicos.enviar_lembretes(agora=agora)
        resultado["lembretes"] = len(enviados) + len(simulados)
    except Exception:  # noqa: BLE001
        log.exception("Rotina lembretes falhou")
        resultado["lembretes"] = "erro"
    for nome, func in [
        ("faltas", rotina_faltas), ("autorizacoes", rotina_autorizacoes), ("pesquisas", rotina_pesquisas),
        ("aniversarios", rotina_aniversarios), ("reativacao", rotina_reativacao),
        ("relatorio_mensal", rotina_relatorio_mensal), ("documentos_ia", rotina_documentos_ia),
        ("notas_fiscais", rotina_notas_fiscais), ("solicitacoes", rotina_solicitacoes),
    ]:
        try:
            resultado[nome] = func(agora)
        except Exception:  # noqa: BLE001 - uma rotina com problema não derruba as outras
            log.exception("Rotina %s falhou", nome)
            resultado[nome] = "erro"
    return resultado


ROTINAS = {
    "faltas": rotina_faltas, "autorizacoes": rotina_autorizacoes, "pesquisas": rotina_pesquisas,
    "aniversarios": rotina_aniversarios, "reativacao": rotina_reativacao,
    "relatorio_mensal": rotina_relatorio_mensal, "documentos_ia": rotina_documentos_ia,
    "notas_fiscais": rotina_notas_fiscais, "solicitacoes": rotina_solicitacoes,
}
