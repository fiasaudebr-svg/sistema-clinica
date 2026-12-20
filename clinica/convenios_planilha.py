"""
Cadastra os convênios atendidos pela clínica a partir da planilha de orientações de autorização
("ORIENTAÇÕES DE AUTORIZAÇÃO ATUALIZADO 2026.xlsx"): uma aba por especialidade, uma linha por convênio.

O que é aproveitado: o nome do convênio (com os nomes repetidos unificados), em quais
especialidades a clínica atende cada um, os avisos ao paciente ("não atendemos o plano X")
e as regras de autorização (prazo, contrato, tipo de guia, requisitos, sessões, validade do
pedido, códigos, avaliação, limite semanal, prazo de retorno).

SEGURANÇA: a planilha original guarda logins e senhas dos portais das operadoras.
Este módulo NUNCA lê a coluna "ORIENTAÇÕES PARA AUTORIZAÇÃO/ATENDIMENTO", a aba
"FATURAMENTO", a segunda aba "VIVACE KIDS " nem colunas de login; e qualquer célula
que pareça credencial ou endereço de site (senha, login, usuário, http, www, @, .com)
é descartada. O JSON gerado pode ir para o repositório.
"""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .agendas_planilha import chave

# Abas que não são lidas de jeito nenhum (credenciais, tabelas auxiliares)
ABAS_IGNORADAS = {"VIVACE KIDS ", "REDE DE ATENDIMENTOS", "TABELA AUXILIAR FISIO ", "FATURAMENTO"}

# Aba da planilha -> especialidades do sistema (nomes das agendas). Vazio = só guarda as orientações.
ABA_ESPECIALIDADES = {
    "FISIOTERAPIA ORTOPEDICA": ["Fisioterapia", "Avaliação de Fisioterapia"],
    "FISIOTERAPIA ESPECIAL": ["Fisioterapia Especial"],
    "FISIOTERAPIA UROGINECOLOGICA": ["Fisioterapia Uroginecológica"],
    "FONOAUDIOLOGIALASER": ["Fonoaudiologia"],
    "GINECOLOGIA": ["Ginecologia e Obstetrícia"],
    "NUTRICAO": ["Nutrição"],
    "TERAPIA OCUPACIONAL": ["Terapia Ocupacional"],
    "PSICOPEDAGOGIA": ["Psicopedagogia"],
    "PILATES": ["Pilates"],
    "ORTOPEDIA": ["Ortopedia"],
    "PSICOLOGIA": ["Psicologia"],
    "PSICOLOGIA ONLINE": ["Psicologia"],
    "RPG": ["RPG"],
    "ACUPUNTURA": ["Acupuntura"],
    "CLINICA MEDICA GASTRO": ["Clínica Médica e Gastroenterologia", "Clínica Médica", "Saúde do Idoso"],
    "VIVACE KIDS": ["Psicologia Infantil (Vivace Kids)", "Psicomotricidade", "Entrevista Inicial (Vivace Kids)"],
    "AVALIACAO NEUROPSICOLOGICA": [],
    "BIOIMPEDANCIA": [],
    "FISIOTERAPIA DOMICILIAR": [],
    "PEDIATRA": [],
    "ENDOSCOPIA": [],
    "OFTALMOLOGIA": [],
}

# Cabeçalho da coluna (começo, sem acento) -> campo da orientação.
# A coluna "ORIENTAÇÕES PARA AUTORIZAÇÃO" (logins e senhas) não está aqui de propósito.
COLUNAS = [
    ("PRAZO PARA AGEND", "prazo_agendamento"),
    ("UNIDADE", "unidades"),
    ("CONTRATO", "contrato"),
    ("TIPO DE GUIA", "tipo_guia"),
    ("REQUISITO", "requisitos"),
    ("AUTORIZACAO", "requisitos"),
    ("QUANTIDADE DE SESS", "sessoes"),
    ("VALIDADE PEDIDO", "validade_pedido"),
    ("CODIGO", "codigos"),
    ("AVALIACAO", "avaliacao"),
    ("LIMITE", "limite_semanal"),
    ("PRAZO DE RETORNO", "prazo_retorno"),
]
CAMPOS = sorted({c for _, c in COLUNAS})
TAMANHO = {"prazo_agendamento": 120, "unidades": 200, "contrato": 120, "tipo_guia": 200, "sessoes": 200,
           "validade_pedido": 120, "limite_semanal": 120, "prazo_retorno": 120}
COLUNAS_PROFISSIONAL = ("PROFISSIONAL EXEC", "CRM MEDICA")

# Qualquer coisa com cara de credencial ou de endereço de portal fica de fora
SUSPEITO = re.compile(r"senha|login|usu[aá]rio|password|http|www\.|@|\.com", re.I)

# Nome na planilha (sem acento, maiúsculo) -> nome no sistema. A primeira regra que casar vale.
NOMES = [
    (r"^(BNDES|FAPES)", "BNDES (FAPES)"),
    (r"^BRB", "BRB Saúde"),
    (r"^CAM[AE]RA DOS DEPUT", "Câmara dos Deputados"),
    (r"^CAPESESP", "Capesesp / Capesaúde"),
    (r"^CARE P", "Care Plus"),
    (r"^(CASEC|CODEVASF)", "Casec (Codevasf)"),
    (r"^CASSI", "Cassi"),
    (r"^COMANDO DO 7", "Comando do 7º Distrito Naval"),
    (r"^E-VIDA", "E-Vida / Lumiar"),
    (r"^EMBRATEL", "Embratel / Telos"),
    (r"^GDF SAUDE", "GDF Saúde (Inas)"),
    (r"^MEDISERVICE", "Mediservice"),
    (r"^PETROBRAS", "Saúde Petrobras"),
    (r"^PLAN ?ASSISTE", "Plan-Assiste (MPF, MPM, MPT)"),
    (r"^(PF |POLIC)", "Polícia Federal (PF Saúde)"),
    (r"^POSTAL SAUDE", "Postal Saúde"),
    (r"^SAUDE CAIXA", "Saúde Caixa"),
    (r"^SIS", "SIS (Senado)"),
    (r"^STF", "STF-Med"),
    (r"^STJ", "STJ Pró-Ser"),
    (r"^STM", "STM (Plas/JMU)"),
    (r"^T\.?R\.?E\b", "TRE Saúde"),
    (r"^TJDFT", "TJDFT Pró-Saúde"),
    (r"^TRF", "TRF Pró-Social"),
    (r"^TRT", "TRT Saúde"),
    (r"^TST", "TST Saúde"),
    (r"^SULAMERICA", "SulAmérica"),
    (r"^UNIMED VTRP", "Unimed VTRP"),
    (r"^SEGUROS UNIMED", "Seguros Unimed"),
    (r"^BRADESCO", "Bradesco Saúde"),
    (r"^ITAU", "Itaú / Porto"),
    (r"^GAMA SAUDE", "Gama Saúde"),
    (r"^IDEAL SAUDE", "Ideal Saúde"),
    (r"^INTERMEDICA", "Intermédica"),
    (r"^ASETE", "Asete (ASTE)"),
    (r"^CAEME", "Caeme-GO"),
    (r"^CEAM", "Ceam Brasil"),
    (r"^LIFE EMPRESARIAL", "Life Empresarial"),
    (r"^GOLDEN CROSS", "Golden Cross"),
    (r"^PORTO SEGURO", "Porto Seguro"),
    (r"^REAL GRANDEZA", "Real Grandeza"),
    (r"^NOTRE DAME", "Notre Dame"),
    (r"^AFEB BRASAL", "AFEB Brasal"),
    (r"^MEDSENIOR", "MedSênior"),
]
# Siglas que ficam em maiúsculas quando o nome não está na lista acima
SIGLAS = {"AFEB", "AFFEGO", "ANAFE", "BACEN", "CAESAN", "CAMED", "CBMDF", "CNTI", "CONAB", "FACEB",
          "FASCAL", "FUSEX", "FUSMA", "GEAP", "PAME", "PMDF", "PROASA", "SERPRO", "INFRAERO", "OMINT",
          "UNAFISCO", "AMIL", "ALLIANZ", "SOMPO", "LINCX", "MEDIAL", "GRAVIA", "CASEMBRAPA"}
NOMES_PROPRIOS = {"ALLIANZ": "Allianz", "SOMPO": "Sompo", "LINCX": "Lincx", "MEDIAL": "Medial",
                  "GRAVIA": "Gravia", "AMIL": "Amil", "OMINT": "Omint", "INFRAERO": "Infraero",
                  "CASEMBRAPA": "Casembrapa", "UNAFISCO": "Unafisco", "SERPRO": "Serpro", "PROASA": "Proasa"}

# Avisos que a planilha escreve junto do nome do convênio
AVISOS = [
    (r"NACIONAL FLEX", "Não atendemos o plano Nacional Flex. A recepção confere a rede do seu plano."),
    (r"NAO ATENDEMOS BRANCO", "Não atendemos o plano Branco. A recepção confere a rede do seu plano."),
    (r"CASSI VIDA", "Não atendemos o plano Cassi Vida (rede restrita)."),
    (r"0029", "Atendemos só a carteirinha que começa com 0029."),
]

PROFISSIONAL = re.compile(
    r"^(?:DRA?\.?\s+)?(?P<nome>[A-Za-zÀ-ÿ. ]+?)\s*-\s*(?P<conselho>CRM|CREFITO|CRP|CRFA|CRN)\b[/A-Z ]*?\s*"
    r"(?:\d{2}/)?(?P<numero>\d{3,6}(?:-F)?)", re.I)


def limpar(valor):
    """Texto da célula sem espaços sobrando; None se vazio ou com cara de credencial."""
    if valor is None:
        return None
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor).strip()
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n\s*\n+", "\n", texto)
    if not texto or SUSPEITO.search(texto):
        return None
    return texto


def nome_canonico(bruto):
    """('BRADESCO - SEMPRE VERIFICAR... NACIONAL FLEX') -> ('Bradesco Saúde', 'Não atendemos ...')."""
    k = chave(bruto)
    aviso = next((texto for padrao, texto in AVISOS if re.search(padrao, k)), "")
    for padrao, nome in NOMES:
        if re.search(padrao, k):
            return nome, aviso
    base = k.split(" - ")[0].strip()
    if base in NOMES_PROPRIOS:
        return NOMES_PROPRIOS[base], aviso
    if base in SIGLAS:
        return base, aviso
    return base.title(), aviso


def _cabecalho(linhas):
    for i, linha in enumerate(linhas[:15]):
        textos = [chave(v) for v in linha]
        if any(t.startswith("PRAZO PARA AGEND") for t in textos) or (textos and textos[0].startswith("CONVE")):
            return i, textos
    return None, []


def _coluna_convenio(textos):
    for i, t in enumerate(textos):
        if t.startswith("CONVE"):
            return i
    return 0


def ler_planilha(caminho):
    """Devolve (convenios, profissionais, avisos). Nada de credencial entra no resultado."""
    import openpyxl

    livro = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
    convenios = {}
    orientacoes = defaultdict(dict)       # (nome, aba) -> campos
    registros = defaultdict(Counter)      # (nome do profissional, conselho) -> números
    avisos, descartadas = [], 0
    for aba in livro.worksheets:
        if aba.title in ABAS_IGNORADAS:
            continue
        nome_aba = chave(aba.title)
        if nome_aba not in ABA_ESPECIALIDADES:
            avisos.append(f"Aba '{aba.title}' não reconhecida: ignorada.")
            continue
        linhas = [list(l) for l in aba.iter_rows(values_only=True)]
        ini, textos = _cabecalho(linhas)
        if ini is None:
            avisos.append(f"Aba '{aba.title}' sem cabeçalho: ignorada.")
            continue
        col_conv = _coluna_convenio(textos)
        campos_col = {}
        col_prof = None
        for i, t in enumerate(textos):
            campo = next((c for prefixo, c in COLUNAS if t.startswith(prefixo)), None)
            if campo and i != col_conv:
                campos_col[i] = campo
            if any(t.startswith(p) for p in COLUNAS_PROFISSIONAL):
                col_prof = i
        atual = None
        for linha in linhas[ini + 1:]:
            celula = linha[col_conv] if col_conv < len(linha) else None
            bruto = str(celula).strip() if celula is not None else ""
            if bruto:
                if chave(bruto).startswith("PROCEDIMENTOS PARTICULAR") or SUSPEITO.search(bruto):
                    atual = None
                    continue
                nome, aviso = nome_canonico(bruto)
                atual = nome
                c = convenios.setdefault(nome, {"nome": nome, "aviso": "", "especialidades": set(),
                                                "nomes_na_planilha": set()})
                c["nomes_na_planilha"].add(chave(bruto)[:60])
                if aviso and not c["aviso"]:
                    c["aviso"] = aviso
                c["especialidades"].update(ABA_ESPECIALIDADES[nome_aba])
            elif atual is None:
                continue
            # Continuação (célula mesclada) acrescenta ao mesmo convênio
            dados = orientacoes[(atual, aba.title.strip())]
            for i, campo in campos_col.items():
                bruto_campo = linha[i] if i < len(linha) else None
                valor = limpar(bruto_campo)
                if valor is None:
                    if bruto_campo not in (None, ""):
                        descartadas += 1
                    continue
                antes = dados.get(campo, "")
                if valor not in antes.split("\n"):
                    dados[campo] = f"{antes}\n{valor}".strip() if antes else valor
            if col_prof is not None and col_prof < len(linha):
                for parte in str(linha[col_prof] or "").split("\n"):
                    m = PROFISSIONAL.search(parte.strip())
                    if m:
                        registros[(chave(m["nome"]), m["conselho"].upper())][m["numero"].upper()] += 1
    if descartadas:
        avisos.append(f"{descartadas} célula(s) descartada(s) por parecer login, senha ou endereço de site.")

    lista = []
    for nome in sorted(convenios, key=chave):
        c = convenios[nome]
        if not c["especialidades"]:
            # Só aparece em abas sem agenda (endoscopia, pediatria...): a clínica pediu para descartar
            avisos.append(f"{nome}: só em abas sem agenda on-line; descartado.")
            continue
        orient = []
        for (n, aba), dados in sorted(orientacoes.items()):
            if n != nome or not dados:
                continue
            esp = ABA_ESPECIALIDADES[chave(aba)]
            item = {"aba": aba.title() if aba.isupper() else aba, "especialidade": esp[0] if esp else ""}
            for campo in CAMPOS:
                if dados.get(campo):
                    item[campo] = dados[campo][:TAMANHO[campo]] if campo in TAMANHO else dados[campo]
            orient.append(item)
        lista.append({"nome": nome, "aviso": c["aviso"], "especialidades": sorted(c["especialidades"]),
                      "nomes_na_planilha": sorted(c["nomes_na_planilha"]), "orientacoes": orient})
    profissionais = []
    for (nome, conselho), numeros in sorted(registros.items()):
        numero = numeros.most_common(1)[0][0].replace("-F", "")
        profissionais.append({"nome": nome, "conselho": "CRFa" if conselho == "CRFA" else conselho,
                              "numero": numero})
    return {"convenios": lista, "profissionais": profissionais}, avisos


def salvar_json(dados, caminho):
    Path(caminho).write_text(json.dumps(dados, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def ler_json(caminho):
    return json.loads(Path(caminho).read_text(encoding="utf-8"))


def _mesmo_profissional(nome_planilha, nome_sistema):
    """'MARIA MARCIA WIDMER' casa com 'Maria Marcia Soares de Araujo Widmer' (mesmo 1º e último nome)."""
    a, b = chave(nome_planilha).split(), chave(nome_sistema).split()
    if not a or not b or a[0] != b[0] or a[-1] != b[-1]:
        return False
    return set(a) <= set(b)


def _em_uso(convenio):
    """True se algum paciente, agendamento, guia etc. aponta para o convênio."""
    ignorar = {"orientacoes", "especialidades"}
    for rel in convenio._meta.related_objects:
        if rel.get_accessor_name() in ignorar or rel.many_to_many:
            continue
        if rel.related_model.objects.filter(**{rel.field.name: convenio}).exists():
            return True
    return False


def aplicar(dados):
    """Cria/atualiza convênios, especialidades atendidas e orientações. Rodar de novo não duplica."""
    from django.db import transaction

    from .models import Convenio, Especialidade, OrientacaoConvenio, Profissional

    resumo = {"criados": 0, "atualizados": 0, "orientacoes": 0, "conselhos": []}
    especialidades = {e.nome: e for e in Especialidade.objects.all()}
    with transaction.atomic():
        for item in dados["convenios"]:
            origem = f"planilha:{chave(item['nome'])}"[:60]
            conv = Convenio.objects.filter(codigo_origem=origem).first() or \
                Convenio.objects.filter(nome__iexact=item["nome"]).first()
            if conv is None:
                conv = Convenio.objects.create(nome=item["nome"], codigo_origem=origem)
                resumo["criados"] += 1
            else:
                resumo["atualizados"] += 1
            mudou = []
            if conv.codigo_origem != origem:
                conv.codigo_origem = origem
                mudou.append("codigo_origem")
            if item.get("aviso") and conv.aviso_paciente != item["aviso"]:
                conv.aviso_paciente = item["aviso"]
                mudou.append("aviso_paciente")
            if mudou:
                conv.save(update_fields=mudou)
            nomes = item.get("especialidades", [])
            conv.especialidades.add(*[especialidades[n] for n in nomes if n in especialidades])
            OrientacaoConvenio.objects.filter(convenio=conv).delete()
            for o in item.get("orientacoes", []):
                campos = {k: v for k, v in o.items() if k in CAMPOS}
                OrientacaoConvenio.objects.create(
                    convenio=conv, aba=o["aba"][:60],
                    especialidade=especialidades.get(o.get("especialidade") or ""), **campos)
                resumo["orientacoes"] += 1

        # Convênios que vieram da planilha e saíram dela: apaga se ninguém usa; se já foi usado, desativa
        origens = {f"planilha:{chave(i['nome'])}"[:60] for i in dados["convenios"]}
        resumo["descartados"] = []
        for conv in Convenio.objects.filter(codigo_origem__startswith="planilha:").exclude(codigo_origem__in=origens):
            if _em_uso(conv):
                if conv.ativo:
                    conv.ativo = False
                    conv.save(update_fields=["ativo"])
            else:
                conv.delete()
            resumo["descartados"].append(conv.nome)

        # Nº do conselho que a planilha informa, só para quem ainda está "a preencher"
        for p in dados.get("profissionais", []):
            achados = [prof for prof in Profissional.objects.filter(conselho__iexact=p["conselho"])
                       if _mesmo_profissional(p["nome"], prof.nome)]
            if len(achados) != 1:
                continue
            prof = achados[0]
            if prof.numero_conselho in ("", "a preencher"):
                prof.numero_conselho = p["numero"]
                prof.save(update_fields=["numero_conselho"])
                resumo["conselhos"].append(f"{prof.nome}: {p['conselho']} {p['numero']}")
    return resumo


def relatorio(dados, avisos):
    linhas = [f"Convênios: {len(dados['convenios'])}"]
    for c in dados["convenios"]:
        esp = ", ".join(c["especialidades"]) or "(só orientações)"
        aviso = f"  ⚠ {c['aviso']}" if c["aviso"] else ""
        linhas.append(f"- {c['nome']}: {len(c['orientacoes'])} aba(s) · {esp}{aviso}")
    linhas.append("Registros nos conselhos citados na planilha:")
    for p in dados["profissionais"]:
        linhas.append(f"- {p['nome']}: {p['conselho']} {p['numero']}")
    linhas += [f"Aviso: {a}" for a in avisos]
    return "\n".join(linhas)
