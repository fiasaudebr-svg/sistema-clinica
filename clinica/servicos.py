"""
Regras de negócio do sistema, separadas das telas para ficarem fáceis de testar.
"""
import hashlib
from datetime import datetime, timedelta
from urllib.parse import quote
from xml.etree import ElementTree as ET

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (
    Agendamento, BloqueioAgenda, Evolucao, Guia, ItemGuia, Lote, Paciente,
)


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


def horarios_livres(profissional, dia, agora=None):
    """
    Devolve a lista de (início, fim) livres do profissional em um dia,
    a partir dos horários de atendimento cadastrados, descontando
    agendamentos existentes, bloqueios e horários muito próximos de agora.
    """
    agora = agora or timezone.now()
    antecedencia = timedelta(hours=settings.AGENDAMENTO["antecedencia_minima_horas"])
    tz = timezone.get_current_timezone()

    candidatos = []
    for h in profissional.horarios.filter(dia_semana=dia.weekday()):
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


def dias_com_horario(profissional, a_partir_de=None, dias=None):
    """Próximos dias que têm pelo menos um horário livre: [(data, [horários])]."""
    hoje = timezone.localdate() if a_partir_de is None else a_partir_de
    dias = dias or settings.AGENDAMENTO["dias_a_frente"]
    resultado = []
    for n in range(dias):
        dia = hoje + timedelta(days=n)
        livres = horarios_livres(profissional, dia)
        if livres:
            resultado.append((dia, livres))
    return resultado


class HorarioIndisponivel(Exception):
    pass


def agendar(paciente, profissional, inicio, origem="recepcao", procedimento=None, observacoes=""):
    """
    Cria o agendamento conferindo, dentro de uma transação, se o horário
    ainda está livre (dois pacientes podem tentar o mesmo horário ao mesmo tempo).
    """
    livres = dict(horarios_livres(profissional, timezone.localtime(inicio).date()))
    if inicio not in livres:
        raise HorarioIndisponivel("Esse horário não está mais disponível.")
    try:
        with transaction.atomic():
            return Agendamento.objects.create(
                paciente=paciente,
                profissional=profissional,
                procedimento=procedimento,
                convenio=paciente.convenio,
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
    if dados.get("aceite_lgpd"):
        campos["consentimento_lgpd_em"] = timezone.now()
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
    return (
        f"Olá, {agendamento.paciente.nome.split()[0]}! "
        f"Seu atendimento na {settings.CLINICA['nome']} com {agendamento.profissional.nome} "
        f"está marcado para {local:%d/%m} às {local:%H:%M}. "
        f"Confirme ou cancele por aqui: {link_confirmacao(agendamento)}"
    )


def link_whatsapp(agendamento):
    """
    Link que abre o WhatsApp com a mensagem pronta (a recepção só aperta enviar).
    Para envio 100% automático é preciso a API oficial do WhatsApp Business:
    veja o README, seção "Próximos passos".
    """
    telefone = so_numeros(agendamento.paciente.telefone)
    if len(telefone) in (10, 11):
        telefone = "55" + telefone
    return f"https://wa.me/{telefone}?text={quote(mensagem_confirmacao(agendamento))}"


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
# Atendimento → Faturamento
# ---------------------------------------------------------------------------
@transaction.atomic
def finalizar_evolucao(evolucao):
    """
    Finaliza a evolução, marca o paciente como atendido e, se for convênio,
    já cria a guia no faturamento com os procedimentos realizados
    (é o equivalente à "importação" que hoje é feita no Konsist Faturamento).
    """
    if evolucao.finalizada:
        raise ValueError("Essa evolução já foi finalizada.")
    if not evolucao.texto.strip():
        raise ValueError("Escreva a evolução antes de finalizar.")

    evolucao.finalizada_em = timezone.now()
    evolucao.save()

    agendamento = evolucao.agendamento
    agendamento.status = Agendamento.ATENDIDO
    agendamento.save()

    if agendamento.convenio_id is None:
        return None  # particular: não gera guia

    guia = Guia.objects.create(
        agendamento=agendamento,
        paciente=agendamento.paciente,
        convenio=agendamento.convenio,
        profissional=agendamento.profissional,
        data_atendimento=timezone.localtime(agendamento.inicio).date(),
        numero_carteirinha=agendamento.paciente.numero_carteirinha,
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
