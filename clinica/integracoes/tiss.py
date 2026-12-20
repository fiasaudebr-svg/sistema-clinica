"""
Faturamento TISS além do XML do lote:

- enviar_lote_webservice(): envia o lote direto para o webservice da operadora (SOAP).
- importar_demonstrativo_xml(): lê o demonstrativo de análise/pagamento (XML TISS) e lança
  pagamentos e glosas em cada guia.
- gerar_xml_recurso(): monta o recurso de glosa das guias glosadas.
- gerar_xml_solicitacao() / enviar_solicitacao_webservice(): pedido de autorização (SP/SADT).

ATENÇÃO: cada versão TISS e cada operadora têm detalhes próprios (nomes de operações SOAP,
campos obrigatórios, códigos das tabelas de domínio). Este módulo segue a estrutura do padrão e
lê as respostas pelo NOME das tags, sem depender da versão. Antes de usar em produção:
valide os XML com o XSD oficial da ANS e faça um envio de teste com cada operadora.
"""
import hashlib
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from django.conf import settings
from django.utils import timezone

NS = "http://www.ans.gov.br/padroes/tiss/schemas"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"


class TissErro(Exception):
    pass


def _el(pai, nome, texto=None):
    e = ET.SubElement(pai, f"{{{NS}}}{nome}")
    if texto is not None:
        e.text = str(texto)
    return e


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _hash(raiz):
    partes = []
    for elemento in raiz.iter():
        if _local(elemento.tag) in ("epilogo", "hash"):
            break
        if elemento.text and elemento.text.strip():
            partes.append(elemento.text.strip())
    return hashlib.md5("".join(partes).encode("iso-8859-1", errors="replace")).hexdigest()


def _finalizar(raiz):
    _el(_el(raiz, "epilogo"), "hash", _hash(raiz))
    ET.register_namespace("ans", NS)
    ET.indent(raiz, space="  ")
    return '<?xml version="1.0" encoding="ISO-8859-1"?>\n' + ET.tostring(raiz, encoding="unicode")


def _cabecalho(raiz, tipo, sequencial, convenio):
    agora = timezone.localtime()
    cab = _el(raiz, "cabecalho")
    trans = _el(cab, "identificacaoTransacao")
    _el(trans, "tipoTransacao", tipo)
    _el(trans, "sequencialTransacao", sequencial)
    _el(trans, "dataRegistroTransacao", agora.strftime("%Y-%m-%d"))
    _el(trans, "horaRegistroTransacao", agora.strftime("%H:%M:%S"))
    _el(_el(_el(cab, "origem"), "identificacaoPrestador"), "codigoPrestadorNaOperadora", convenio.codigo_prestador)
    _el(_el(cab, "destino"), "registroANS", convenio.registro_ans)
    _el(cab, "Padrao", convenio.versao_tiss)
    if convenio.ws_login:
        login = _el(cab, "loginSenhaPrestador")
        _el(login, "loginPrestador", convenio.ws_login)
        # O padrão TISS pede a senha em MD5
        _el(login, "senhaPrestador", hashlib.md5(convenio.ws_senha.encode()).hexdigest())
    return cab


# ---------------------------------------------------------------------------
# SOAP
# ---------------------------------------------------------------------------
def _soap(url, elemento_ws, mensagem_xml, soap_action=""):
    """Embrulha a mensagem TISS no envelope SOAP e envia. Devolve a raiz XML da resposta."""
    raiz_msg = ET.fromstring(mensagem_xml.split("?>", 1)[-1].strip())
    env = ET.Element(f"{{{SOAP}}}Envelope")
    ET.SubElement(env, f"{{{SOAP}}}Header")
    corpo = ET.SubElement(env, f"{{{SOAP}}}Body")
    ws = ET.SubElement(corpo, f"{{{NS}}}{elemento_ws}")
    for filho in list(raiz_msg):
        ws.append(filho)
    dados = ('<?xml version="1.0" encoding="ISO-8859-1"?>' + ET.tostring(env, encoding="unicode")).encode(
        "iso-8859-1", errors="replace")
    req = urllib.request.Request(url, data=dados, method="POST", headers={
        "Content-Type": "text/xml; charset=ISO-8859-1", "SOAPAction": soap_action,
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return ET.fromstring(resp.read())
    except urllib.error.HTTPError as erro:
        corpo_erro = erro.read()[:500]
        raise TissErro(f"Operadora respondeu HTTP {erro.code}: {corpo_erro!r}") from erro
    except urllib.error.URLError as erro:
        raise TissErro(f"Sem conexão com o webservice: {erro}") from erro
    except ET.ParseError as erro:
        raise TissErro("Resposta da operadora não é um XML válido.") from erro


def _primeiro(raiz, *nomes):
    for e in raiz.iter():
        if _local(e.tag) in nomes and e.text and e.text.strip():
            return e.text.strip()
    return ""


def _erros(raiz):
    msgs = []
    for e in raiz.iter():
        if _local(e.tag) in ("mensagemErro", "descricaoGlosa", "descricaoErro", "faultstring"):
            texto = " ".join(t.strip() for t in e.itertext() if t.strip())
            if texto:
                msgs.append(texto)
    return msgs


def enviar_lote_webservice(lote, enviar=None):
    """Envia o lote pelo webservice da operadora e devolve o protocolo."""
    convenio = lote.convenio
    if not convenio.ws_url_lote:
        raise TissErro(f"O convênio {convenio} não tem webservice de lote cadastrado.")
    resposta = (enviar or _soap)(convenio.ws_url_lote, "loteGuiasWS", lote.xml, "tissLoteGuias")
    protocolo = _primeiro(resposta, "numeroProtocolo", "protocoloRecebimento", "nrProtocolo")
    if not protocolo:
        erros = _erros(resposta)
        raise TissErro("A operadora não devolveu protocolo. " + ("; ".join(erros) if erros else ""))
    lote.protocolo = protocolo
    lote.enviado_em = timezone.now()
    lote.save(update_fields=["protocolo", "enviado_em"])
    from ..models import Guia
    lote.guias.filter(status=Guia.EM_LOTE).update(status=Guia.ENVIADA)
    return protocolo


# ---------------------------------------------------------------------------
# Demonstrativo de análise de conta / pagamento
# ---------------------------------------------------------------------------
def _dec(texto):
    try:
        return Decimal((texto or "0").strip().replace(",", "."))
    except InvalidOperation:
        return Decimal("0")


def ler_demonstrativo(xml_texto):
    """
    Devolve {numero_guia: {"pago": Decimal, "glosado": Decimal, "motivos": [..], "operadora": "..."}}.
    Procura qualquer bloco que tenha numeroGuiaPrestador e soma os valores liberados e glosados dele.
    """
    try:
        raiz = ET.fromstring(xml_texto.encode("iso-8859-1", errors="replace") if isinstance(xml_texto, str) else xml_texto)
    except ET.ParseError as erro:
        raise TissErro("Arquivo não é um XML válido.") from erro
    pais = {filho: pai for pai in raiz.iter() for filho in pai}
    resultado = {}
    for num in raiz.iter():
        if _local(num.tag) != "numeroGuiaPrestador" or not (num.text or "").strip():
            continue
        bloco = pais.get(num)
        # sobe até o bloco que contém os valores da guia
        while bloco is not None and not any(_local(e.tag) in ("valorLiberado", "valorLiberadoGuia",
                                                               "valorGlosa", "valorGlosaGuia")
                                            for e in bloco.iter()):
            bloco = pais.get(bloco)
        if bloco is None:
            continue
        numero = num.text.strip()
        info = resultado.setdefault(numero, {"pago": Decimal(0), "glosado": Decimal(0), "motivos": [],
                                             "operadora": ""})
        totais = {_local(e.tag): e.text for e in bloco.iter() if _local(e.tag) in (
            "valorLiberadoGuia", "valorGlosaGuia", "valorProcessadoGuia")}
        if "valorLiberadoGuia" in totais or "valorGlosaGuia" in totais:
            info["pago"] = _dec(totais.get("valorLiberadoGuia"))
            info["glosado"] = _dec(totais.get("valorGlosaGuia"))
        else:
            info["pago"] = sum((_dec(e.text) for e in bloco.iter() if _local(e.tag) == "valorLiberado"), Decimal(0))
            info["glosado"] = sum((_dec(e.text) for e in bloco.iter() if _local(e.tag) == "valorGlosa"), Decimal(0))
        for e in bloco.iter():
            if _local(e.tag) in ("codigoGlosa", "tipoGlosa") and e.text and e.text.strip():
                info["motivos"].append(f"Glosa TISS {e.text.strip()}")
            if _local(e.tag) in ("descricaoGlosa", "motivoGlosa") and e.text and e.text.strip():
                info["motivos"].append(e.text.strip())
            if _local(e.tag) == "numeroGuiaOperadora" and e.text:
                info["operadora"] = e.text.strip()
    return resultado


def importar_demonstrativo_xml(xml_texto, convenio=None):
    from ..models import Guia
    from ..servicos import registrar_retorno
    ok, erros = 0, []
    for numero, info in ler_demonstrativo(xml_texto).items():
        qs = Guia.objects.filter(numero_guia_prestador=numero)
        if convenio is not None:
            qs = qs.filter(convenio=convenio)
        guia = qs.first()
        if guia is None:
            erros.append(f"guia {numero} não encontrada")
            continue
        try:
            motivo = "; ".join(dict.fromkeys(info["motivos"]))[:255]
            registrar_retorno(guia, info["pago"], info["glosado"], motivo)
            ok += 1
        except ValueError as erro:
            erros.append(f"guia {numero}: {erro}")
    if not ok and not erros:
        erros.append("Nenhuma guia encontrada no arquivo. Confira se é o demonstrativo do convênio.")
    return ok, erros


# ---------------------------------------------------------------------------
# Recurso de glosa
# ---------------------------------------------------------------------------
def gerar_xml_recurso(recurso):
    convenio = recurso.convenio
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    _cabecalho(raiz, "RECURSO_GLOSA", recurso.numero, convenio)
    corpo = _el(_el(raiz, "prestadorParaOperadora"), "recursoGlosa")
    for guia in recurso.guias.select_related("lote", "paciente").prefetch_related("itens__procedimento"):
        g = _el(corpo, "guiaRecursoGlosa")
        _el(g, "registroANS", convenio.registro_ans)
        _el(g, "numeroGuiaRecGlosaPrestador", f"{recurso.numero:04d}{guia.pk:06d}")
        _el(g, "nomeOperadora", convenio.nome[:70])
        _el(g, "objetoRecurso", "2")  # 2 = recurso de guia (confira a tabela de domínio da versão)
        _el(g, "numeroGuiaOperadora", guia.numero_guia_operadora or guia.numero_guia_prestador)
        if guia.lote and guia.lote.protocolo:
            _el(g, "numeroProtocolo", guia.lote.protocolo)
        _el(g, "numeroGuiaPrestador", guia.numero_guia_prestador)
        rec = _el(g, "recursoGuia")
        _el(rec, "justificativaGuia", (guia.justificativa_recurso or "")[:500])
        for item in guia.itens.all():
            it = _el(rec, "itensGuia")
            _el(it, "dataInicio", guia.data_atendimento.strftime("%Y-%m-%d"))
            proc = _el(it, "procRecurso")
            _el(proc, "codigoTabela", item.codigo_tabela)
            _el(proc, "codigoProcedimento", item.procedimento.codigo)
            _el(proc, "descricaoProcedimento", item.procedimento.descricao[:150])
        _el(g, "valorTotalRecursado", f"{guia.valor_glosado or 0:.2f}")
        _el(g, "dataRecurso", timezone.localdate().strftime("%Y-%m-%d"))
    return _finalizar(raiz)


# ---------------------------------------------------------------------------
# Solicitação de autorização (SP/SADT)
# ---------------------------------------------------------------------------
def gerar_xml_solicitacao(sol):
    convenio, prof, pac = sol.convenio, sol.profissional, sol.paciente
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    _cabecalho(raiz, "SOLICITACAO_PROCEDIMENTOS", sol.pk, convenio)
    corpo = _el(_el(raiz, "prestadorParaOperadora"), "solicitacaoProcedimento")
    g = _el(corpo, "solicitacaoSP-SADT")
    cab = _el(g, "cabecalhoSolicitacao")
    _el(cab, "registroANS", convenio.registro_ans)
    _el(cab, "numeroGuiaPrestador", f"S{sol.pk:07d}")
    ben = _el(g, "dadosBeneficiario")
    _el(ben, "numeroCarteira", pac.numero_carteirinha)
    _el(ben, "atendimentoRN", "N")
    _el(ben, "nomeBeneficiario", pac.nome[:70])
    sol_el = _el(g, "dadosSolicitante")
    _el(_el(sol_el, "contratadoSolicitante"), "codigoPrestadorNaOperadora", convenio.codigo_prestador)
    _el(sol_el, "nomeContratadoSolicitante", settings.CLINICA["nome"][:70])
    ps = _el(sol_el, "profissionalSolicitante")
    _el(ps, "nomeProfissional", (sol.medico_solicitante or prof.nome)[:70])
    # ATENÇÃO: conselho e UF vão como CÓDIGOS das tabelas de domínio TISS
    _el(ps, "conselhoProfissional", prof.conselho)
    _el(ps, "numeroConselhoProfissional", prof.numero_conselho)
    _el(ps, "UF", prof.uf_conselho)
    _el(ps, "CBOS", prof.cbo)
    dados = _el(g, "dadosSolicitacao")
    _el(dados, "caraterAtendimento", "1")  # 1 = eletivo
    _el(dados, "dataSolicitacao", timezone.localdate().strftime("%Y-%m-%d"))
    _el(dados, "indicacaoClinica", sol.indicacao_clinica[:500])
    if sol.cid:
        _el(dados, "cid", sol.cid)
    procs = _el(g, "procedimentosSolicitados")
    proc = _el(procs, "procedimento")
    _el(proc, "codigoTabela", "22")
    _el(proc, "codigoProcedimento", sol.procedimento.codigo)
    _el(proc, "descricaoProcedimento", sol.procedimento.descricao[:150])
    _el(procs, "quantidadeSolicitada", sol.quantidade)
    _el(_el(g, "dadosExecutante"), "CNES", settings.CLINICA["cnes"] or "9999999")
    return _finalizar(raiz)


STATUS_TISS = {"1": "autorizada", "2": "em_analise", "3": "negada", "4": "em_analise", "5": "negada", "6": "autorizada"}


def ler_resposta_solicitacao(raiz):
    """Lê a resposta de autorização (por nome das tags, independe da versão)."""
    status_cod = _primeiro(raiz, "statusSolicitacao", "situacaoAutorizacao")
    senha = _primeiro(raiz, "senha")
    return {
        "status": STATUS_TISS.get(status_cod, "autorizada" if senha else "em_analise"),
        "senha": senha,
        "numero_guia_operadora": _primeiro(raiz, "numeroGuiaOperadora"),
        "validade": _primeiro(raiz, "dataValidadeSenha"),
        "quantidade": _primeiro(raiz, "quantidadeAutorizada"),
        "protocolo": _primeiro(raiz, "numeroProtocolo", "nrProtocolo"),
        "mensagens": _erros(raiz),
    }


def enviar_solicitacao_webservice(sol, enviar=None):
    convenio = sol.convenio
    if not convenio.ws_url_solicitacao:
        raise TissErro(f"O convênio {convenio} não tem webservice de autorização cadastrado.")
    raiz = (enviar or _soap)(convenio.ws_url_solicitacao, "solicitacaoProcedimentoWS", sol.xml,
                             "tissSolicitacaoProcedimento")
    return ler_resposta_solicitacao(raiz)



# ---------------------------------------------------------------------------
# Elegibilidade (a carteirinha está ativa?) e situação de um pedido em análise
# ---------------------------------------------------------------------------
def gerar_xml_elegibilidade(paciente, convenio, sequencial=1):
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    _cabecalho(raiz, "VERIFICA_ELEGIBILIDADE", sequencial, convenio)
    corpo = _el(_el(raiz, "prestadorParaOperadora"), "verificaElegibilidade")
    _el(_el(corpo, "dadosPrestador"), "codigoPrestadorNaOperadora", convenio.codigo_prestador)
    ben = _el(corpo, "dadosBeneficiario")
    _el(ben, "numeroCarteira", paciente.numero_carteirinha)
    _el(ben, "atendimentoRN", "N")
    _el(ben, "nomeBeneficiario", paciente.nome[:70])
    return _finalizar(raiz)


def ler_resposta_elegibilidade(raiz):
    """{'elegivel': True/False/None, 'mensagens': [...]} (None = a operadora não disse)."""
    resposta = _primeiro(raiz, "respostaSolicitacao", "elegivel", "indicadorElegibilidade").upper()
    elegivel = True if resposta in ("S", "SIM", "TRUE", "1") else False if resposta in ("N", "NAO", "NÃO", "FALSE", "0") else None
    mensagens = _erros(raiz)
    motivo = _primeiro(raiz, "motivoNegativa", "descricaoMotivo")
    if motivo:
        mensagens.append(motivo)
    return {"elegivel": elegivel, "mensagens": mensagens}


def verificar_elegibilidade_webservice(paciente, convenio, enviar=None):
    if not convenio.ws_url_elegibilidade:
        raise TissErro(f"O convênio {convenio} não tem webservice de elegibilidade cadastrado.")
    raiz = (enviar or _soap)(convenio.ws_url_elegibilidade, "verificaElegibilidadeWS",
                             gerar_xml_elegibilidade(paciente, convenio), "tissVerificaElegibilidade")
    return ler_resposta_elegibilidade(raiz)


def gerar_xml_status(sol):
    convenio = sol.convenio
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    _cabecalho(raiz, "SOLIC_STATUS_AUTORIZACAO", sol.pk, convenio)
    corpo = _el(_el(raiz, "prestadorParaOperadora"), "solicitacaoStatusAutorizacao")
    _el(_el(corpo, "identificacaoPrestador"), "codigoPrestadorNaOperadora", convenio.codigo_prestador)
    _el(_el(corpo, "dadosBeneficiario"), "numeroCarteira", sol.paciente.numero_carteirinha)
    _el(corpo, "numeroGuiaPrestador", f"S{sol.pk:07d}")
    if sol.protocolo:
        _el(corpo, "numeroProtocolo", sol.protocolo)
    return _finalizar(raiz)


def consultar_status_webservice(sol, enviar=None):
    if not sol.convenio.ws_url_status:
        raise TissErro(f"O convênio {sol.convenio} não tem webservice de situação cadastrado.")
    raiz = (enviar or _soap)(sol.convenio.ws_url_status, "solicitacaoStatusAutorizacaoWS",
                             gerar_xml_status(sol), "tissSolicitacaoStatusAutorizacao")
    return ler_resposta_solicitacao(raiz)


# ---------------------------------------------------------------------------
# Operadora simulada (só no ambiente de teste, para ver o fluxo inteiro sem convênio real)
# Regras do teste, pelo número da carteirinha:
#   0000           -> carteirinha inativa (não elegível)
#   termina em 9   -> o pedido fica "em análise" e sai autorizado na consulta seguinte
#   qualquer outro -> autorizado na hora
# ---------------------------------------------------------------------------
def _resposta_simulada_xml(sol, status):
    import secrets
    from datetime import timedelta
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    resp = _el(_el(raiz, "operadoraParaPrestador"), "autorizacaoServico")
    _el(resp, "numeroGuiaPrestador", f"S{sol.pk:07d}")
    _el(resp, "numeroProtocolo", f"PROT{sol.pk:06d}")
    _el(resp, "statusSolicitacao", status)
    if status == "1":
        _el(resp, "numeroGuiaOperadora", f"SIM{sol.pk:07d}")
        _el(resp, "senha", f"{secrets.randbelow(10**8):08d}")
        _el(resp, "dataValidadeSenha", (timezone.localdate() + timedelta(days=30)).isoformat())
        _el(resp, "quantidadeAutorizada", sol.quantidade)
    return ler_resposta_solicitacao(raiz)


def resposta_simulada(sol):
    """Resposta ao pedido de autorização."""
    carteira = (sol.paciente.numero_carteirinha or "").strip()
    return _resposta_simulada_xml(sol, "2" if carteira.endswith("9") else "1")


def status_simulado(sol):
    """Resposta à consulta da situação: o que estava em análise sai autorizado."""
    return _resposta_simulada_xml(sol, "1")


def elegibilidade_simulada(paciente):
    raiz = ET.Element(f"{{{NS}}}mensagemTISS")
    resp = _el(_el(raiz, "operadoraParaPrestador"), "respostaElegibilidade")
    inativa = (paciente.numero_carteirinha or "").strip() == "0000"
    _el(resp, "respostaSolicitacao", "N" if inativa else "S")
    if inativa:
        _el(resp, "motivoNegativa", "Beneficiário inativo na operadora (simulação)")
    return ler_resposta_elegibilidade(raiz)
