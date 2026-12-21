"""
Conversa de agendamento pelo WhatsApp: o mesmo caminho do agendamento online, por mensagens.

    unidade -> especialidade -> período (manhã/tarde/noite) -> profissional -> dia -> horário
    -> aceite LGPD -> CPF (e nome/nascimento, ou nascimento para conferir) -> convênio -> carteirinha
    -> fotos (documento, carteirinha, guia) -> confirmação

`processar(telefone, entrada)` recebe o que o paciente mandou e devolve as respostas da clínica.
Entrada: {"tipo": "texto" | "botao" | "arquivo", "valor": "...", "arquivo": File (só no tipo arquivo)}.
Resposta (uma lista), cada item:
    {"tipo": "texto", "texto": ...}
    {"tipo": "botoes", "texto": ..., "opcoes": [{"id", "titulo"}]}               (até 3 botões)
    {"tipo": "lista", "texto": ..., "botao": ..., "opcoes": [{"id", "titulo", "descricao"}]}  (até 10)
Os limites são os do WhatsApp: título da lista até 24 letras, descrição até 72, botão até 20.
O mesmo formato é usado pelo simulador (views.simulador_whatsapp) e pelo envio real (whatsapp.enviar_resposta).
"""
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import servicos
from .agendas_planilha import chave
from .models import (
    Agendamento, Convenio, ConversaWhatsApp, DocumentoPaciente, Especialidade, Paciente, Profissional,
    SolicitacaoAutorizacao, Unidade,
)

DIAS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
POR_PAGINA = 9  # + "Ver mais" = 10 linhas, o máximo de uma lista do WhatsApp
EXPIRA_HORAS = 3  # conversa parada há mais tempo recomeça do início
PALAVRAS_MENU = {"menu", "inicio", "início", "recomecar", "recomeçar", "cancelar", "0"}
PALAVRAS_VOLTAR = {"voltar", "volta", "anterior"}
EXTENSOES = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".webp"}


# ---------------------------------------------------------------------------
# Mensagens
# ---------------------------------------------------------------------------
def texto(t):
    return {"tipo": "texto", "texto": t}


def botoes(t, opcoes):
    return {"tipo": "botoes", "texto": t, "opcoes": [{"id": i, "titulo": tit[:20]} for i, tit in opcoes]}


def lista(t, opcoes, botao="Ver opções"):
    linhas = []
    for i, titulo, descricao in opcoes:
        if len(titulo) > 24:  # nome longo: título cortado e o nome inteiro na descrição
            descricao = f"{titulo} · {descricao}" if descricao else titulo
            titulo = titulo[:23] + "…"
        linhas.append({"id": i, "titulo": titulo, "descricao": (descricao or "")[:72]})
    return {"tipo": "lista", "texto": t, "botao": botao[:20], "opcoes": linhas}


def _quando(inicio):
    local = timezone.localtime(inicio)
    return f"{DIAS[local.weekday()]} {local:%d/%m} às {local:%H:%M}"


def _dia(d):
    return f"{DIAS[d.weekday()]} {d:%d/%m}"


# ---------------------------------------------------------------------------
# Estado
# ---------------------------------------------------------------------------
def _conversa(telefone, simulada=False):
    conv, _ = ConversaWhatsApp.objects.get_or_create(telefone=telefone, defaults={"simulada": simulada})
    if conv.etapa not in ("inicio", "atendente") and conv.atualizada_em < timezone.now() - timedelta(hours=EXPIRA_HORAS):
        conv.etapa, conv.dados = "inicio", {}
    return conv


def _telefone_local(telefone):
    num = servicos.so_numeros(telefone)
    return num[2:] if num.startswith("55") and len(num) >= 12 else num


def _obj(modelo, pk, **filtros):
    return modelo.objects.filter(pk=pk, **filtros).first() if pk else None


def _unidade(d):
    return _obj(Unidade, d.get("unidade"), ativa=True)


def _profissionais(d):
    """Profissionais do online na unidade e especialidade escolhidas."""
    qs = Profissional.objects.filter(ativo=True, agendamento_online=True).select_related("especialidade")
    if d.get("unidade"):
        qs = qs.filter(horarios__unidade_id=d["unidade"])
    if d.get("especialidade"):
        qs = qs.filter(especialidade_id=d["especialidade"])
    return qs.distinct().order_by("nome")


def _paginar(conv, itens):
    """Corta a lista na página atual e acrescenta "Ver mais" quando passa de 9."""
    pagina = conv.dados.get("pagina", 0)
    trecho = itens[pagina * POR_PAGINA:(pagina + 1) * POR_PAGINA]
    if len(itens) > (pagina + 1) * POR_PAGINA:
        trecho.append(("mais", "Ver mais opções", f"Mais {len(itens) - (pagina + 1) * POR_PAGINA}"))
    elif pagina:
        trecho.append(("inicio_lista", "Voltar ao começo", ""))
    return trecho


# ---------------------------------------------------------------------------
# Perguntas (cada etapa sabe se perguntar; devolve as mensagens)
# ---------------------------------------------------------------------------
def perguntar(conv, etapa, aviso=None):
    conv.etapa = etapa
    conv.dados.setdefault("pilha", [])
    if not conv.dados["pilha"] or conv.dados["pilha"][-1] != etapa:
        conv.dados["pilha"].append(etapa)
    msgs = [texto(aviso)] if aviso else []
    resultado = PERGUNTAS[etapa](conv)
    if resultado is None:  # etapa não se aplica (ex.: só uma unidade): pula
        conv.dados["pilha"].pop()
        return msgs + perguntar(conv, PROXIMA[etapa](conv))
    conv.dados["opcoes"] = [o["id"] for o in resultado.get("opcoes", [])]
    conv.dados["titulos"] = [o["titulo"].rstrip("…").lower() for o in resultado.get("opcoes", [])]
    return msgs + [resultado]


def p_menu(conv):
    recesso = servicos.aviso_recesso()
    return botoes(
        f"Olá! Aqui é a {settings.CLINICA['nome']}. Como podemos ajudar?\n"
        + (f"📅 {recesso}\n" if recesso else "") +
        "A qualquer momento, escreva *menu* para recomeçar ou *voltar* para a etapa anterior.",
        [("c:marcar", "Marcar consulta"), ("c:minhas", "Minhas consultas"), ("c:atendente", "Falar com atendente")],
    )


def p_unidade(conv):
    unidades = list(Unidade.objects.filter(
        ativa=True, horarios__profissional__ativo=True, horarios__profissional__agendamento_online=True,
    ).distinct().order_by("nome"))
    if len(unidades) <= 1:
        conv.dados["unidade"] = unidades[0].id if unidades else None
        return None
    return lista("Em qual unidade você quer ser atendido(a)?",
                 _paginar(conv, [(f"u:{u.id}", u.nome, u.endereco) for u in unidades]), "Unidades")


def p_especialidade(conv):
    d = dict(conv.dados, especialidade=None)
    contagem = {}
    for p in _profissionais(d):
        contagem.setdefault(p.especialidade, 0)
        contagem[p.especialidade] += 1
    if not contagem:
        return texto("No momento não há agenda online nesta unidade. Escreva *voltar* ou *atendente*.")
    itens = [(f"e:{e.id}", e.nome, f"{n} profissionais" if n > 1 else "1 profissional")
             for e, n in sorted(contagem.items(), key=lambda x: x[0].nome)]
    return lista("Qual especialidade?", _paginar(conv, itens), "Especialidades")


def _proximos(conv):
    """Próximo horário de cada profissional em cada período (calculado uma vez por especialidade)."""
    unidade = _unidade(conv.dados)
    return [(p, servicos.proximos_por_periodo(p, unidade=unidade)) for p in _profissionais(conv.dados)]


def p_periodo(conv):
    proximos = _proximos(conv)
    itens = [("p:", "Qualquer horário", f"{sum(1 for _p, x in proximos if x)} com vaga")]
    for chave, nome, faixa, _de, _ate in servicos.PERIODOS:
        n = sum(1 for _p, x in proximos if chave in x)
        itens.append((f"p:{chave}", nome, f"{faixa} · {n} com vaga" if n else f"{faixa} · sem vaga"))
    return lista("Qual período você prefere?", itens, "Períodos")


def p_profissional(conv):
    periodo = conv.dados.get("periodo") or ""
    itens = []
    for p, prox in _proximos(conv):
        quando = prox.get(periodo) if periodo else min(prox.values(), default=None)
        if quando:
            itens.append((quando, f"r:{p.id}", p.nome, f"Próximo: {_quando(quando)}"))
    if not itens:
        return texto("Ninguém desta especialidade tem vaga nesse período nos próximos dias. "
                     "Escreva *voltar* para escolher outro período ou *atendente* para falar com a recepção.")
    itens.sort()
    return lista("Com quem? (ordem: quem tem a vaga mais próxima)",
                 _paginar(conv, [i[1:] for i in itens]), "Profissionais")


def p_dia(conv):
    prof = _obj(Profissional, conv.dados.get("profissional"))
    dias = servicos.dias_com_horario(prof, unidade=_unidade(conv.dados), periodo=conv.dados.get("periodo") or None)
    if not dias:
        return texto("Esse profissional não tem mais vaga nesse período. Escreva *voltar* para escolher outro.")
    itens = [(f"d:{d:%Y-%m-%d}", _dia(d).capitalize(), f"{len(h)} horário" + ("s" if len(h) > 1 else ""))
             for d, h in dias]
    return lista(f"Qual dia com {prof.nome}?", _paginar(conv, itens), "Dias")


def _horarios_do_dia(conv):
    prof = _obj(Profissional, conv.dados.get("profissional"))
    dia = date.fromisoformat(conv.dados["dia"])
    livres = servicos.horarios_livres(prof, dia, unidade=_unidade(conv.dados), online=True)
    periodo = conv.dados.get("periodo")
    return [ini for ini, _f in livres if not periodo or servicos.periodo_de(ini) == periodo]


def p_horario(conv):
    horarios = _horarios_do_dia(conv)
    if not horarios:
        return texto("Os horários desse dia acabaram de ser ocupados. Escreva *voltar* para escolher outro dia.")
    itens = [(f"h:{timezone.localtime(h):%H%M}", f"{timezone.localtime(h):%H:%M}", "")
             for h in horarios]
    dia = date.fromisoformat(conv.dados["dia"])
    return lista(f"Qual horário em {_dia(dia)}?", _paginar(conv, itens), "Horários")


def p_lgpd(conv):
    if conv.dados.get("lgpd"):
        return None
    return botoes(
        "Para marcar, precisamos dos seus dados (CPF, nome, nascimento, convênio e fotos dos documentos). "
        "Eles são usados só para o agendamento, o atendimento e a cobrança do convênio, conforme a LGPD. "
        "Você autoriza?",
        [("c:aceito", "Autorizo"), ("c:nao_aceito", "Não autorizo")],
    )


def p_cpf(conv):
    return texto("Qual é o seu CPF? (só os números)")


def p_nome(conv):
    return texto("Qual é o seu nome completo?")


def p_nascimento(conv):
    if conv.dados.get("paciente_existente"):
        return texto("Encontramos um cadastro com esse CPF. Para conferir que é você, "
                     "qual é a sua data de nascimento? (dd/mm/aaaa)")
    return texto("Qual é a sua data de nascimento? (dd/mm/aaaa)")


def _convenios(conv):
    """Convênios que a clínica atende na especialidade escolhida."""
    return list(servicos.convenios_aceitos(_obj(Especialidade, conv.dados.get("especialidade"))))


def _buscar_convenios(conv, termo):
    termo = chave(termo)
    return [c for c in _convenios(conv) if termo and termo in chave(c.nome)]


def p_convenio(conv):
    busca = conv.dados.get("busca_convenio")
    if busca:
        itens = [(f"v:{c.id}", c.nome, "convênio") for c in _buscar_convenios(conv, busca)]
        itens.append(("v:todos", "Ver todos", "lista completa de convênios"))
        return lista(f"Encontramos estes convênios com “{busca.lower()}”. Qual é o seu?",
                     _paginar(conv, itens), "Convênios")
    itens = [("v:", "Particular", "sem convênio")]
    itens += [(f"v:{c.id}", c.nome, "convênio") for c in _convenios(conv)]
    return lista("Vai ser pelo convênio ou particular? Escolha na lista ou *escreva o nome do seu convênio* "
                 "(ex.: Cassi, Saúde Caixa).", _paginar(conv, itens), "Convênios")


def p_carteirinha(conv):
    if not conv.dados.get("convenio"):
        return None
    atual = conv.dados.get("carteirinha_atual")
    if atual:
        return botoes(f"Qual é o número da sua carteirinha? A que temos termina em {atual[-4:]}. "
                      "Escreva o número ou toque em *Manter a mesma*.", [("c:manter", "Manter a mesma")])
    return texto("Qual é o número da sua carteirinha do convênio?")


def _tem_documento(conv, tipo):
    return conv.paciente_id and DocumentoPaciente.objects.filter(paciente_id=conv.paciente_id, tipo=tipo).exists()


def p_doc_identidade(conv):
    if _tem_documento(conv, "identidade"):
        return None
    return texto("Envie uma *foto do seu documento com foto* (RG ou CNH). 📷")


def p_doc_carteirinha(conv):
    if not conv.dados.get("convenio") or conv.dados.get("carteirinha_enviada"):
        return None
    return texto("Agora envie uma *foto da carteirinha do convênio*. 📷")


def p_doc_pedido(conv):
    if not conv.dados.get("convenio"):
        return None
    return botoes("Você tem *guia ou pedido médico*? Envie a foto que já pedimos a autorização ao convênio "
                  "na hora. Se não tiver, toque no botão.", [("c:sem_pedido", "Não tenho")])


def p_confirmar(conv):
    d = conv.dados
    prof = _obj(Profissional, d["profissional"])
    unidade = _unidade(d)
    convenio = _obj(Convenio, d.get("convenio"))
    inicio = datetime.fromisoformat(d["inicio"])
    resumo = (f"Confira:\n*{prof.nome}* ({prof.especialidade})\n📅 {_quando(inicio)}\n"
              + (f"📍 {unidade.nome}{' · ' + unidade.endereco if unidade.endereco else ''}\n" if unidade else "")
              + f"👤 {d.get('nome_paciente', '')}\n"
              + (f"💳 {convenio.nome}" if convenio else "💳 Particular")
              + ("\n📎 Guia enviada: pedimos a autorização ao convênio ao confirmar" if d.get("pedido") else ""))
    return botoes(resumo, [("c:confirmar", "Confirmar"), ("c:menu", "Recomeçar")])


PERGUNTAS = {
    "menu": p_menu, "unidade": p_unidade, "especialidade": p_especialidade, "periodo": p_periodo,
    "profissional": p_profissional, "dia": p_dia, "horario": p_horario, "lgpd": p_lgpd, "cpf": p_cpf,
    "nome": p_nome, "nascimento": p_nascimento, "convenio": p_convenio, "carteirinha": p_carteirinha,
    "doc_identidade": p_doc_identidade, "doc_carteirinha": p_doc_carteirinha, "doc_pedido": p_doc_pedido,
    "confirmar": p_confirmar,
}
ORDEM = ["unidade", "especialidade", "periodo", "profissional", "dia", "horario", "lgpd", "cpf", "nome",
         "nascimento", "convenio", "carteirinha", "doc_identidade", "doc_carteirinha", "doc_pedido", "confirmar"]


def _seguinte(etapa):
    return lambda conv: ORDEM[ORDEM.index(etapa) + 1]


PROXIMA = {e: _seguinte(e) for e in ORDEM[:-1]}
PROXIMA["menu"] = lambda conv: "unidade"
PROXIMA["nome"] = lambda conv: "nascimento"


# ---------------------------------------------------------------------------
# Respostas (o que fazer com o que o paciente mandou em cada etapa)
# ---------------------------------------------------------------------------
def _escolha(conv, entrada):
    """O id da opção escolhida: botão/lista, número digitado ("2") ou o texto da opção."""
    opcoes = conv.dados.get("opcoes", [])
    valor = (entrada.get("valor") or "").strip()
    if entrada["tipo"] == "botao":
        return valor if valor in opcoes else None
    if valor.isdigit() and 1 <= int(valor) <= len(opcoes):
        return opcoes[int(valor) - 1]
    titulos = conv.dados.get("titulos", [])
    if valor.lower() in titulos:
        return opcoes[titulos.index(valor.lower())]
    return None


def _repetir(conv, aviso="Não entendi. Toque numa das opções (ou escreva o número dela)."):
    conv.dados.get("pilha", [None]).pop() if conv.dados.get("pilha") else None
    return perguntar(conv, conv.etapa, aviso)


def _avancar(conv):
    conv.dados["pagina"] = 0
    return perguntar(conv, PROXIMA[conv.etapa](conv))


def _ler_data(texto_data):
    for formato in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d.%m.%Y", "%d%m%Y"):
        try:
            d = datetime.strptime(texto_data.strip(), formato).date()
        except ValueError:
            continue
        if date(1900, 1, 1) <= d <= timezone.localdate():
            return d
    return None


def _salvar_arquivo(conv, entrada, tipo):
    arquivo = entrada.get("arquivo")
    nome = getattr(arquivo, "name", "") or "whatsapp.jpg"
    if Path(nome).suffix.lower() not in EXTENSOES:
        return "Envie uma foto (JPG ou PNG) ou um PDF."
    if arquivo.size > settings.DOCUMENTO_TAMANHO_MAX_MB * 1024 * 1024:
        return f"O arquivo passou de {settings.DOCUMENTO_TAMANHO_MAX_MB} MB. Envie uma foto menor."
    doc = DocumentoPaciente.objects.create(paciente_id=conv.paciente_id, tipo=tipo, arquivo=arquivo,
                                           nome_original=f"WhatsApp: {nome}"[:200])
    if tipo == "pedido":
        conv.dados["pedido"] = doc.id
    return None


def _salvar_paciente(conv):
    """Cria ou atualiza o cadastro assim que temos CPF, nome, nascimento e convênio."""
    d = conv.dados
    convenio = _obj(Convenio, d.get("convenio"))
    if conv.paciente_id:
        p = conv.paciente
        p.convenio = convenio
        if convenio and d.get("carteirinha"):
            p.numero_carteirinha = d["carteirinha"]
        if not p.telefone:
            p.telefone = _telefone_local(conv.telefone)
        if not p.consentimento_lgpd_em:
            p.consentimento_lgpd_em = timezone.now()
        p.save()
        return p
    p = servicos.salvar_paciente({
        "nome": d["nome_paciente"], "cpf": d["cpf"], "data_nascimento": date.fromisoformat(d["nascimento"]),
        "telefone": _telefone_local(conv.telefone), "convenio": convenio,
        "numero_carteirinha": d.get("carteirinha", "") if convenio else "", "aceite_lgpd": True,
    })
    conv.paciente = p
    return p


def _confirmar(conv):
    d = conv.dados
    prof = _obj(Profissional, d["profissional"], ativo=True, agendamento_online=True)
    inicio = datetime.fromisoformat(d["inicio"])
    try:
        with transaction.atomic():
            ag = servicos.agendar(conv.paciente, prof, inicio, origem="whatsapp",
                                  observacoes="Marcado pela conversa no WhatsApp.")
    except servicos.HorarioIndisponivel as erro:
        conv.dados["pilha"] = conv.dados.get("pilha", [])[:ORDEM.index("dia") + 1]
        return perguntar(conv, "dia", f"{erro} Escolha outro dia ou horário.")
    msgs = [texto(f"✅ Consulta marcada!\n*{prof.nome}* · {_quando(ag.inicio)}"
                  + (f"\n📍 {ag.unidade.nome}{' · ' + ag.unidade.endereco if ag.unidade.endereco else ''}"
                     if ag.unidade else "")
                  + f"\n\nPara confirmar presença ou cancelar: {servicos.link_confirmacao(ag)}")]
    pedido = _obj(DocumentoPaciente, d.get("pedido"))
    if ag.convenio_id and pedido:
        resultado = servicos.solicitar_autorizacao_automatica(ag, pedido)
        senha = getattr(resultado, "senha", "") or getattr(getattr(resultado, "autorizacao", None), "senha", "")
        if senha:
            msgs.append(texto(f"🟢 O convênio autorizou o atendimento. Senha: *{senha}*."))
        elif isinstance(resultado, SolicitacaoAutorizacao):
            msgs.append(texto("📨 A guia foi enviada ao convênio. Avisamos você por aqui quando sair a autorização."))
        else:
            msgs.append(texto("📨 Recebemos a guia. A recepção cuida da autorização do convênio."))
    elif ag.convenio_id:
        msgs.append(texto("Lembre-se de trazer a guia ou o pedido médico no dia, para a autorização do convênio."))
    conv.etapa, conv.dados = "inicio", {"lgpd": True}
    msgs.append(botoes("Posso ajudar em mais alguma coisa?",
                       [("c:marcar", "Marcar outra"), ("c:minhas", "Minhas consultas")]))
    conv.dados["opcoes"] = ["c:marcar", "c:minhas"]
    conv.dados["titulos"] = ["marcar outra", "minhas consultas"]
    return msgs


def _minhas(conv):
    pacientes = Paciente.objects.filter(pk=conv.paciente_id) if conv.paciente_id else None
    if pacientes is None:
        from .automacoes import pacientes_do_telefone
        pacientes = pacientes_do_telefone(conv.telefone)
    proximos = list(Agendamento.objects.filter(
        paciente__in=pacientes, inicio__gte=timezone.now(),
        status__in=[Agendamento.AGENDADO, Agendamento.CONFIRMADO],
    ).select_related("profissional", "unidade").order_by("inicio")[:5])
    if not proximos:
        msg = "Não encontramos consultas marcadas para este número."
    else:
        msg = "Suas próximas consultas:\n" + "\n".join(
            f"• {_quando(a.inicio)} · {a.profissional.nome}{' · ' + a.unidade.nome if a.unidade else ''}"
            f" ({a.get_status_display().lower()})\n  Confirmar ou cancelar: {servicos.link_confirmacao(a)}"
            for a in proximos)
    return [texto(msg)] + perguntar(conv, "menu")


def responder(conv, entrada):
    d = conv.dados
    etapa = conv.etapa
    valor = (entrada.get("valor") or "").strip()
    escolha = _escolha(conv, entrada)

    if escolha == "mais":
        d["pagina"] = d.get("pagina", 0) + 1
        d["pilha"].pop()
        return perguntar(conv, etapa)
    if escolha == "inicio_lista":
        d["pagina"] = 0
        d["pilha"].pop()
        return perguntar(conv, etapa)

    if etapa == "menu":
        if escolha == "c:marcar":
            return _avancar(conv)
        if escolha == "c:minhas":
            return _minhas(conv)
        if escolha == "c:atendente":
            return _atendente(conv)
        return _repetir(conv)

    if etapa in ("unidade", "especialidade", "profissional", "dia", "convenio", "periodo"):
        prefixo = {"unidade": "u:", "especialidade": "e:", "profissional": "r:", "dia": "d:",
                   "convenio": "v:", "periodo": "p:"}[etapa]
        if etapa == "convenio" and escolha == "v:todos":
            d.pop("busca_convenio", None)
            d["pagina"] = 0
            d["pilha"].pop()
            return perguntar(conv, etapa)
        if etapa == "convenio" and not escolha and entrada["tipo"] == "texto" and valor:
            achados = _buscar_convenios(conv, valor)
            if chave(valor) in ("PARTICULAR", "SEM CONVENIO", "NAO TENHO CONVENIO"):
                escolha = "v:"
            elif len(achados) == 1:
                escolha = f"v:{achados[0].id}"
            elif achados:
                d["busca_convenio"], d["pagina"] = chave(valor), 0
                d["pilha"].pop()
                return perguntar(conv, etapa)
            else:
                esp = _obj(Especialidade, d.get("especialidade"))
                return _repetir(conv, f"Não encontramos “{valor}” entre os convênios atendidos"
                                      f"{' em ' + esp.nome if esp else ''}. Confira o nome, escolha na lista "
                                      "ou escreva *atendente* para falar com a recepção.")
        if not escolha or not escolha.startswith(prefixo):
            return _repetir(conv)
        valor_escolhido = escolha[len(prefixo):]
        if etapa == "dia":
            d["dia"] = valor_escolhido
        elif etapa == "periodo":
            d["periodo"] = valor_escolhido
        else:
            d[etapa] = int(valor_escolhido) if valor_escolhido else None
        if etapa == "convenio":
            atual = conv.paciente
            d["carteirinha_atual"] = (atual.numero_carteirinha if atual and atual.convenio_id == d["convenio"]
                                      and atual.numero_carteirinha else "")
            d.pop("busca_convenio", None)
            if not d["convenio"]:
                _salvar_paciente(conv)  # particular: já dá para gravar o cadastro
            convenio = _obj(Convenio, d["convenio"])
            if convenio and convenio.aviso_paciente:
                return [texto(f"⚠ {convenio.nome}: {convenio.aviso_paciente}")] + _avancar(conv)
        return _avancar(conv)

    if etapa == "horario":
        if not escolha or not escolha.startswith("h:"):
            return _repetir(conv)
        hhmm = escolha[2:]
        inicio = next((h for h in _horarios_do_dia(conv) if timezone.localtime(h).strftime("%H%M") == hhmm), None)
        if inicio is None:
            return _repetir(conv, "Esse horário acabou de ser ocupado. Escolha outro.")
        d["inicio"] = inicio.isoformat()
        return _avancar(conv)

    if etapa == "lgpd":
        if escolha == "c:aceito":
            d["lgpd"] = True
            return _avancar(conv)
        if escolha == "c:nao_aceito":
            conv.etapa, conv.dados = "inicio", {}
            return [texto("Tudo bem. Sem a autorização não conseguimos marcar por aqui. "
                          f"Se preferir, ligue para a clínica: {settings.CLINICA.get('whatsapp', '')}.")]
        return _repetir(conv)

    if etapa == "cpf":
        cpf = servicos.so_numeros(valor)
        if not servicos.cpf_valido(cpf):
            return _repetir(conv, "CPF inválido. Confira e escreva de novo (11 números).")
        d["cpf"] = cpf
        existente = Paciente.objects.filter(cpf=cpf).first()
        d["paciente_existente"] = bool(existente)
        conv.dados["pagina"] = 0
        return perguntar(conv, "nascimento" if existente else "nome")

    if etapa == "nome":
        if len(valor.split()) < 2:
            return _repetir(conv, "Escreva o nome completo (nome e sobrenome).")
        d["nome_paciente"] = " ".join(valor.split())[:150]
        return _avancar(conv)

    if etapa == "nascimento":
        nascimento = _ler_data(valor)
        if nascimento is None:
            return _repetir(conv, "Data inválida. Escreva assim: 25/03/1980.")
        if d.get("paciente_existente"):
            existente = Paciente.objects.filter(cpf=d["cpf"]).first()
            if existente is None or existente.data_nascimento != nascimento:
                d["tentativas"] = d.get("tentativas", 0) + 1
                if d["tentativas"] >= 2:
                    return [texto("Os dados não conferem com o cadastro.")] + _atendente(conv)
                return _repetir(conv, "A data não confere com o cadastro deste CPF. Tente de novo.")
            conv.paciente = existente
            d["nome_paciente"] = existente.nome
        d["nascimento"] = nascimento.isoformat()
        return _avancar(conv)

    if etapa == "carteirinha":
        if escolha == "c:manter" and d.get("carteirinha_atual"):
            d["carteirinha"] = d["carteirinha_atual"]
        elif len(servicos.so_numeros(valor)) >= 3 or len(valor) >= 3:
            d["carteirinha"] = valor[:30]
        else:
            return _repetir(conv, "Escreva o número da carteirinha.")
        _salvar_paciente(conv)
        return _avancar(conv)

    if etapa in ("doc_identidade", "doc_carteirinha", "doc_pedido"):
        if etapa == "doc_pedido" and escolha == "c:sem_pedido":
            return _avancar(conv)
        if entrada["tipo"] != "arquivo":
            return _repetir(conv, "Envie a foto pelo clipe 📎 ou pela câmera 📷 do WhatsApp.")
        if not conv.paciente_id:
            _salvar_paciente(conv)
        erro = _salvar_arquivo(conv, entrada, {"doc_identidade": "identidade", "doc_carteirinha": "carteirinha",
                                               "doc_pedido": "pedido"}[etapa])
        if erro:
            return _repetir(conv, erro)
        if etapa == "doc_carteirinha":
            d["carteirinha_enviada"] = True
        return [texto("Recebido ✅")] + _avancar(conv)

    if etapa == "confirmar":
        if escolha == "c:confirmar":
            _salvar_paciente(conv)
            return _confirmar(conv)
        if escolha == "c:menu":
            return _menu(conv)
        return _repetir(conv)

    return _menu(conv)


def _menu(conv):
    conv.dados = {"lgpd": conv.dados.get("lgpd", False)}
    return perguntar(conv, "menu")


def _atendente(conv):
    conv.etapa = "atendente"
    conv.pediu_atendente_em = timezone.now()
    return [texto("Certo! Uma pessoa da recepção vai responder por aqui no horário de atendimento. "
                  "Se quiser voltar ao atendimento automático, escreva *menu*.")]


def _voltar(conv):
    pilha = conv.dados.get("pilha", [])
    if len(pilha) < 2:
        return _menu(conv)
    pilha.pop()
    anterior = pilha.pop()
    conv.dados["pagina"] = 0
    return perguntar(conv, anterior)


def processar(telefone, entrada, simulada=False):
    """Trata uma mensagem do paciente e devolve as respostas da clínica (lista de mensagens)."""
    conv = _conversa(telefone, simulada=simulada)
    valor = (entrada.get("valor") or "").strip().lower()
    if entrada["tipo"] == "texto" and valor in PALAVRAS_MENU:
        msgs = _menu(conv)
    elif entrada["tipo"] == "texto" and valor in ("atendente", "recepcao", "recepção", "humano"):
        msgs = _atendente(conv)
    elif conv.etapa == "atendente":
        msgs = []  # a recepção está cuidando: o robô fica quieto até o paciente pedir o menu
    elif entrada["tipo"] == "texto" and valor in PALAVRAS_VOLTAR and conv.etapa != "inicio":
        msgs = _voltar(conv)
    elif conv.etapa == "inicio":
        escolha = _escolha(conv, entrada) if conv.dados.get("opcoes") else None
        if escolha in ("c:marcar", "c:minhas"):
            conv.etapa = "menu"
            msgs = responder(conv, {"tipo": "botao", "valor": escolha})
        else:
            msgs = _menu(conv)
    else:
        msgs = responder(conv, entrada)
    conv.save()
    return msgs


def conversa_ativa(telefone):
    """Há uma conversa de agendamento em andamento com esse número?"""
    conv = ConversaWhatsApp.objects.filter(telefone=telefone).first()
    return bool(conv and conv.etapa not in ("inicio", "atendente")
                and conv.atualizada_em >= timezone.now() - timedelta(hours=EXPIRA_HORAS))
