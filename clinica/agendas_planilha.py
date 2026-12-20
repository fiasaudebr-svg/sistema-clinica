"""
Importa as agendas da clínica a partir da planilha "AGENDAS.xlsx"
(abas "Agenda revisada" e "Realizado por unidade", geradas do relatório do sistema anterior).

- "Agenda revisada": horários cadastrados por dia da semana, intervalo e pacientes por horário.
- "Realizado por unidade": em que unidade cada agenda atendeu em cada dia (e o intervalo
  e os pacientes por horário de cada unidade).

O resultado é um "plano" (lista de agendas com os horários por unidade) que pode ser
salvo em JSON, conferido e aplicado no banco. Aplicar de novo não duplica nada.
"""
import json
import math
import re
import unicodedata
from collections import defaultdict
from datetime import time
from pathlib import Path

DIAS = ["Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo"]

# Nome da unidade na planilha -> (nome no sistema, unidade de referência para o endereço, ativa no online)
UNIDADES = {
    "BIG CENTER": ("Águas Claras · Big Center", None, True),
    "ALBANY": ("Águas Claras · Albany", None, True),
    "VICENTE PIRES": ("Vicente Pires", None, True),
    "ALBANY - VIVACE KIDS": ("Águas Claras · Albany · Vivace Kids", "Águas Claras · Albany", True),
    # "Procedimentos" aparece no relatório como local de atendimento, sem endereço: fica fora do online
    "PROCEDIMENTOS": ("Procedimentos", None, False),
    "ON-LINE": ("Atendimento on-line", None, True),
}

# Agendas que a clínica informou atender de outro jeito do que o relatório mostra:
# {agenda: {unidade no relatório: unidade de verdade}}
UNIDADE_INFORMADA = {
    "ERIKA DINIZ": {"PROCEDIMENTOS": "ON-LINE"},  # atende só on-line (informado pela clínica)
}

# Especialidades que a clínica informou atender só on-line: todos os horários vão para o
# "Atendimento on-line", menos os do espaço infantil (Vivace Kids), que continuam presenciais.
SO_ONLINE = {"Psicologia"}
PRESENCIAL_SEMPRE = {"Águas Claras · Albany · Vivace Kids"}

# Endereço das unidades sem endereço físico
ENDERECOS = {"Atendimento on-line": "Consulta por vídeo"}

ESPECIALIDADES = {
    "NUTRICIONISTA": "Nutrição",
    "CONSULTA INICIAL/ REAVALIACAO": "Avaliação de Fisioterapia",
    "AVALIACAO FISIO ESPECIAL": "Avaliação de Fisioterapia",
    "FISIOTERAPIA ESPECIAL": "Fisioterapia Especial",
    "FISIOTERAPIA UROGINECOLOGICA": "Fisioterapia Uroginecológica",
    "PSICOLOGIA": "Psicologia",
    "PSICOLOGIA - VIVACE KIDS": "Psicologia Infantil (Vivace Kids)",
    "TERAPEUTA OCUPACIONAL": "Terapia Ocupacional",
    "ACUPUNTURA": "Acupuntura",
    "ENTREVISTA PAIS- VIVACE KIDS": "Entrevista Inicial (Vivace Kids)",
    "FISIOTERAPIA": "Fisioterapia",
    "FISIOTERAPEUTA": "Fisioterapia",
    "SESSAO": "Fisioterapia",
    "PILATES": "Pilates",
    "ORTOPEDISTA": "Ortopedia",
    "CLINICO/GASTROENTEROLOGISTA": "Clínica Médica e Gastroenterologia",
    "CLINICA MEDICA": "Clínica Médica",
    "FONOAUDIOLOGIA": "Fonoaudiologia",
    "RPG": "RPG",
    "PSICOPEDAGOGA": "Psicopedagogia",
    "GINECOLOGIA E OBSTETRICIA": "Ginecologia e Obstetrícia",
    "MUSICOTERAPIA": "Musicoterapia",
    "PSICOMOTRICIDADE-FISIO": "Psicomotricidade",
}

# Conselho de classe só quando a especialidade não deixa dúvida; o resto fica "a preencher"
CONSELHOS = {
    "Psicologia": "CRP", "Psicologia Infantil (Vivace Kids)": "CRP",
    "Fisioterapia": "CREFITO", "Fisioterapia Especial": "CREFITO", "Fisioterapia Uroginecológica": "CREFITO",
    "Avaliação de Fisioterapia": "CREFITO", "Terapia Ocupacional": "CREFITO", "Psicomotricidade": "CREFITO",
    "RPG": "CREFITO",
    "Fonoaudiologia": "CRFa", "Nutrição": "CRN",
    "Clínica Médica": "CRM", "Clínica Médica e Gastroenterologia": "CRM", "Ortopedia": "CRM",
    "Ginecologia e Obstetrícia": "CRM", "Saúde do Idoso": "CRM",
}

# Código CBO (usado no XML TISS) só quando a especialidade aponta uma ocupação sem dúvida.
# Acupuntura, Pilates e entrevistas dependem da formação do profissional: ficam em branco.
CBOS = {
    "Fisioterapia": "223605", "Fisioterapia Especial": "223605", "Fisioterapia Uroginecológica": "223605",
    "Avaliação de Fisioterapia": "223605", "Psicomotricidade": "223605", "RPG": "223605",
    "Psicologia": "251510", "Psicologia Infantil (Vivace Kids)": "251510",
    "Nutrição": "223710", "Fonoaudiologia": "223810", "Terapia Ocupacional": "223905",
    "Clínica Médica": "225125", "Saúde do Idoso": "225125", "Clínica Médica e Gastroenterologia": "225165",
    "Ortopedia": "225270", "Ginecologia e Obstetrícia": "225250",
    "Psicopedagogia": "239425", "Musicoterapia": "226305",
}

# Telefone/WhatsApp de agendamento da clínica, para as unidades sem telefone próprio
TELEFONE_CLINICA = "(61) 3436-1280"

# Agendas internas (não são para o paciente marcar sozinho)
INTERNAS = ("INTERNA",)

SIGLAS = {"BC", "AL", "VP", "VIP", "RPG", "URO"}
LIGACOES = {"DE", "DA", "DO", "DAS", "DOS", "E"}


def chave(texto):
    texto = unicodedata.normalize("NFD", str(texto or ""))
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", texto.upper()).strip()


def nome_bonito(texto):
    """'ADRIANA MARIANO REGO' -> 'Adriana Mariano Rego'; mantém siglas (BC, VIP, RPG)."""
    texto = re.sub(r"\s*-\s*", " - ", str(texto).strip())
    partes = []
    for i, p in enumerate(texto.split()):
        base = chave(p).strip(".")
        if base in SIGLAS:
            partes.append(p.upper())
        elif base == "DRA":
            partes.append("Dra.")
        elif base == "DR":
            partes.append("Dr.")
        elif base in LIGACOES and i > 0:
            partes.append(p.lower())
        else:
            partes.append("/".join(x[:1].upper() + x[1:].lower() for x in p.split("/")))
    return " ".join(partes)


def especialidade_de(nome_agenda, especialidade):
    if "SAUDE DO IDOSO" in chave(nome_agenda):
        return "Saúde do Idoso"
    if not especialidade:
        if "PILATES" in chave(nome_agenda):
            return "Pilates"
        return "A definir"
    return ESPECIALIDADES.get(chave(especialidade), nome_bonito(especialidade))


def _minutos(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _hora(minutos):
    minutos = min(minutos, 23 * 60 + 59)
    return f"{minutos // 60:02d}:{minutos % 60:02d}"


def ler_faixas(celula):
    """'07:20 - 11:20\\n13:20 - 17:20\\nExtra: 15:20' -> ([(440, 680), (800, 1040)], ['15:20'])"""
    faixas, extras = [], []
    for linha in str(celula or "").splitlines():
        linha = linha.strip()
        if not linha:
            continue
        if linha.lower().startswith("extra"):
            extras += re.findall(r"\d{1,2}:\d{2}", linha)
            continue
        horas = re.findall(r"\d{1,2}:\d{2}", linha)
        if len(horas) >= 2:
            faixas.append((_minutos(horas[0]), _minutos(horas[1])))
        elif len(horas) == 1:
            faixas.append((_minutos(horas[0]), _minutos(horas[0])))
    return faixas, extras


def _numero(valor):
    """Intervalo: 40 -> 40; '10 / 30' -> None (varia por unidade); 'A confirmar' -> None."""
    if isinstance(valor, (int, float)):
        return int(valor)
    texto = str(valor or "").strip()
    return int(texto) if texto.isdigit() else None


def _linhas(aba):
    """Linhas de dados (depois do cabeçalho 'Profissional') como dicionários pelo nome da coluna."""
    cabecalho, linhas = None, []
    for valores in aba.iter_rows(values_only=True):
        valores = list(valores)
        if cabecalho is None:
            if any(str(v).strip() == "Profissional" for v in valores if v is not None):
                cabecalho = [str(v).strip() if v is not None else "" for v in valores]
            continue
        registro = dict(zip(cabecalho, valores))
        if registro.get("Profissional") and str(registro["Profissional"]).strip() != "Profissional":
            linhas.append(registro)
    return linhas


def ler_planilha(caminho):
    import openpyxl
    livro = openpyxl.load_workbook(caminho, data_only=True, read_only=True)
    cadastro = realizado = None
    for aba in livro.worksheets:
        linhas = _linhas(aba)
        if not linhas:
            continue
        if "Unidade" in linhas[0]:
            realizado = linhas
        else:
            cadastro = linhas
    if cadastro is None or realizado is None:
        raise ValueError("A planilha precisa das abas 'Agenda revisada' e 'Realizado por unidade'.")
    return cadastro, realizado


def _fim_da_faixa(inicio, fim, duracao):
    """
    Na planilha o fim é o último horário de início (ex.: 07:20 - 11:20 de 60 em 60 min tem
    atendimento às 11:20). Quando não fecha com o intervalo (ex.: 08:00 - 11:59), o fim é o limite.
    Devolve o fim do último atendimento.
    """
    total = fim - inicio
    if total % duracao == 0:
        vagas = total // duracao + 1
    else:
        vagas = math.ceil(total / duracao)
    return inicio + max(vagas, 1) * duracao


def _para_online(horarios):
    """Leva os horários para o atendimento on-line, juntando faixas do mesmo dia que se encostam."""
    online = UNIDADES["ON-LINE"][0]
    ficam = [h for h in horarios if h["unidade"] in PRESENCIAL_SEMPRE]
    por_dia = defaultdict(list)
    for h in horarios:
        if h["unidade"] not in PRESENCIAL_SEMPRE:
            por_dia[h["dia_semana"]].append(dict(h, unidade=online))
    for d in sorted(por_dia):
        juntos = []
        for h in sorted(por_dia[d], key=lambda h: h["inicio"]):
            if juntos and h["inicio"] <= juntos[-1]["fim"]:
                juntos[-1]["fim"] = max(juntos[-1]["fim"], h["fim"])
                juntos[-1]["vagas"] = max(juntos[-1]["vagas"], h["vagas"])
            else:
                juntos.append(h)
        ficam += juntos
    return sorted(ficam, key=lambda h: (h["dia_semana"], h["inicio"], h["unidade"]))


def planejar(cadastro, realizado):
    """Monta o plano: uma agenda por linha da 'Agenda revisada', com os horários por unidade."""
    por_nome = defaultdict(list)
    for r in realizado:
        por_nome[chave(r["Profissional"])].append(r)

    plano, avisos = [], []
    for linha in cadastro:
        nome_original = str(linha["Profissional"]).strip()
        unidades_da_agenda = por_nome.get(chave(nome_original), [])
        especialidade = especialidade_de(nome_original, linha.get("Especialidade"))
        intervalo_geral = _numero(linha.get("Intervalo estimado (min)"))
        a_confirmar = chave(linha.get("Intervalo estimado (min)")) == "A CONFIRMAR"
        interna = any(p in chave(nome_original) for p in INTERNAS)
        agenda = {
            "nome_original": nome_original,
            "nome": nome_bonito(nome_original),
            "especialidade": especialidade,
            "especialidade_original": linha.get("Especialidade") or "",
            "conselho": CONSELHOS.get(especialidade, "a preencher"),
            "cbo": CBOS.get(especialidade, ""),
            "intervalo_planilha": str(linha.get("Intervalo estimado (min)") or ""),
            "pacientes_por_horario_planilha": str(linha.get("Pacientes/horário (est.)") or ""),
            "registros_por_unidade": {},
            "agendamento_online": not (a_confirmar or interna),
            "motivo_fora_do_online": "intervalo a confirmar" if a_confirmar else ("agenda interna" if interna else ""),
            "horarios": [],
            "extras": {},
        }
        if not unidades_da_agenda:
            avisos.append(f"{agenda['nome']}: sem unidade no 'Realizado por unidade'; agenda não cadastrada.")
            continue

        # Por unidade: intervalo, vagas e horários realizados em cada dia da semana
        info = {}
        for r in unidades_da_agenda:
            nome_unidade = chave(r.get("Unidade"))
            nome_unidade = UNIDADE_INFORMADA.get(chave(nome_original), {}).get(nome_unidade, nome_unidade)
            if nome_unidade not in UNIDADES:
                avisos.append(f"{agenda['nome']}: unidade '{r.get('Unidade')}' desconhecida; ignorada.")
                continue
            duracao = _numero(r.get("Intervalo estimado (min)")) or intervalo_geral
            info[nome_unidade] = {
                "registros": int(r.get("Registros") or 0),
                "duracao": duracao,
                "vagas": max(int(r.get("Pacientes/horário (est.)") or 1), 1),
                "dias": {d: ler_faixas(r.get(d))[0] for d in DIAS},
            }
        if not info:
            continue
        agenda["registros_por_unidade"] = {UNIDADES[u][0]: info[u]["registros"] for u in
                                           sorted(info, key=lambda u: -info[u]["registros"])}
        principal = max(info, key=lambda u: info[u]["registros"])

        faixas_por_unidade_dia = defaultdict(list)
        for d, dia in enumerate(DIAS):
            faixas, extras = ler_faixas(linha.get(dia))
            if extras:
                agenda["extras"][dia] = extras
            for ini, fim in faixas:
                # unidade: a que mais atendeu dentro dessa faixa naquele dia
                def pontos(u):
                    feitos = info[u]["dias"][dia]
                    return (sum(1 for a, b in feitos if a <= fim + 30 and b >= ini - 30), info[u]["registros"])
                com_registro = [u for u in info if info[u]["dias"][dia]]
                unidade = max(com_registro, key=pontos) if com_registro else principal
                faixas_por_unidade_dia[(unidade, d)].append((ini, fim))

        for (unidade, d), faixas in sorted(faixas_por_unidade_dia.items(), key=lambda x: (x[0][1], x[0][0])):
            u = info[unidade]
            duracao = u["duracao"] or 30
            if u["duracao"] is None and agenda["agendamento_online"]:
                agenda["agendamento_online"] = False
                agenda["motivo_fora_do_online"] = "intervalo a confirmar"
            blocos = sorted((ini, _fim_da_faixa(ini, fim, duracao)) for ini, fim in faixas)
            juntos = []
            for ini, fim in blocos:  # junta faixas que se sobrepõem ou se encostam
                if juntos and ini <= juntos[-1][1]:
                    juntos[-1] = (juntos[-1][0], max(juntos[-1][1], fim))
                else:
                    juntos.append((ini, fim))
            for ini, fim in juntos:
                agenda["horarios"].append({
                    "unidade": UNIDADES[unidade][0], "dia_semana": d, "inicio": _hora(ini), "fim": _hora(fim),
                    "duracao_minutos": duracao, "vagas": u["vagas"],
                })

        if especialidade in SO_ONLINE:
            agenda["horarios"] = _para_online(agenda["horarios"])

        # Mesma agenda em duas unidades no mesmo horário: avisa
        por_dia = defaultdict(list)
        for h in agenda["horarios"]:
            por_dia[h["dia_semana"]].append(h)
        for d, lista in por_dia.items():
            lista.sort(key=lambda h: h["inicio"])
            for a, b in zip(lista, lista[1:]):
                if b["inicio"] < a["fim"] and a["unidade"] != b["unidade"]:
                    avisos.append(f"{agenda['nome']}: {DIAS[d]} {a['unidade']} e {b['unidade']} se sobrepõem "
                                  f"({a['inicio']}-{a['fim']} / {b['inicio']}-{b['fim']}).")
        if not agenda["horarios"]:
            avisos.append(f"{agenda['nome']}: nenhum horário cadastrado na planilha.")
        plano.append(agenda)
    return plano, avisos


def observacoes(agenda):
    """Tudo o que a planilha diz da agenda e não tem campo próprio no cadastro."""
    nomes_dias = {d[:3].lower(): d for d in DIAS}
    linhas = [f"Importado da planilha de agendas (AGENDAS.xlsx) como \"{agenda['nome_original']}\"."]
    if agenda.get("especialidade_original"):
        linhas.append(f"Especialidade na planilha: {agenda['especialidade_original']}.")
    if agenda.get("intervalo_planilha"):
        linhas.append(f"Intervalo na planilha: {agenda['intervalo_planilha']} min; "
                      f"pacientes por horário (estimado): {agenda.get('pacientes_por_horario_planilha') or '-'}.")
    if agenda.get("registros_por_unidade"):
        linhas.append("Atendimentos registrados no sistema anterior: " + "; ".join(
            f"{u}: {n}" for u, n in agenda["registros_por_unidade"].items()) + ".")
    if agenda.get("extras"):
        linhas.append("Horários extras na planilha (não entram na agenda): " + "; ".join(
            f"{dia} {', '.join(h)}" for dia, h in agenda["extras"].items()) + ".")
    if any(h["unidade"] == "Atendimento on-line" for h in agenda.get("horarios", [])):
        linhas.append("Atende on-line (consulta por vídeo), informado pela clínica; "
                      "no relatório aparecia como \"Procedimentos\".")
    if agenda.get("motivo_fora_do_online"):
        linhas.append(f"Fora do agendamento online: {agenda['motivo_fora_do_online']}.")
    if agenda.get("conselho") == "a preencher" or not agenda.get("cbo"):
        linhas.append("Conferir: nº do conselho" + ("" if agenda.get("cbo") else " e CBO") + ".")
    else:
        linhas.append("Conferir: nº do conselho.")
    return "\n".join(linhas)


def plano_da_planilha(caminho):
    return planejar(*ler_planilha(caminho))


def salvar_json(plano, caminho):
    Path(caminho).write_text(json.dumps(plano, ensure_ascii=False, indent=1), encoding="utf-8")


def ler_json(caminho):
    return json.loads(Path(caminho).read_text(encoding="utf-8"))


def aplicar(plano, apelidos=None):
    """
    Grava o plano no banco. Cada agenda é identificada pelo nome na planilha (codigo_origem),
    então aplicar de novo atualiza em vez de duplicar. Os horários de cada agenda importada
    são substituídos pelos da planilha; agendamentos já marcados não mudam.
    `apelidos`: {nome_original: nome de um profissional já cadastrado} para aproveitar o cadastro
    (login, sala) de quem já existia.
    Devolve um resumo {criadas, atualizadas, horarios, unidades_criadas, especialidades_criadas}.
    """
    from django.db import transaction

    from .models import Especialidade, HorarioAtendimento, Profissional, Unidade

    apelidos = apelidos or {}
    resumo = {"criadas": 0, "atualizadas": 0, "horarios": 0, "unidades_criadas": 0, "especialidades_criadas": 0}
    with transaction.atomic():
        unidades = {}
        for nome, referencia, ativa in UNIDADES.values():
            u, criada = Unidade.objects.get_or_create(nome=nome, defaults={"ativa": ativa})
            if not u.endereco and nome in ENDERECOS:
                u.endereco = ENDERECOS[nome]
                u.save(update_fields=["endereco"])
            if ativa and not u.telefone:
                u.telefone = TELEFONE_CLINICA
                u.save(update_fields=["telefone"])
            if criada:
                resumo["unidades_criadas"] += 1
                if referencia:
                    ref = Unidade.objects.filter(nome=referencia).first()
                    if ref and ref.endereco:
                        u.endereco = ref.endereco
                        u.save(update_fields=["endereco"])
            unidades[nome] = u

        for agenda in plano:
            esp, criada = Especialidade.objects.get_or_create(nome=agenda["especialidade"])
            resumo["especialidades_criadas"] += int(criada)
            codigo = f"agenda:{chave(agenda['nome_original'])}"[:60]
            prof = Profissional.objects.filter(codigo_origem=codigo).first()
            if prof is None and agenda["nome_original"] in apelidos:
                prof = Profissional.objects.filter(nome=apelidos[agenda["nome_original"]]).first()
            campos = {
                "nome": agenda["nome"], "especialidade": esp, "codigo_origem": codigo,
                "agendamento_online": agenda["agendamento_online"], "ativo": True,
                "observacoes": observacoes(agenda),
            }
            if prof is None:
                prof = Profissional.objects.create(
                    conselho=agenda["conselho"], numero_conselho="a preencher", uf_conselho="DF",
                    cbo=agenda.get("cbo", ""), **campos)
                resumo["criadas"] += 1
            else:
                for k, v in campos.items():
                    setattr(prof, k, v)
                if not prof.conselho or prof.conselho == "a preencher":
                    prof.conselho = agenda["conselho"]
                if agenda.get("cbo"):
                    prof.cbo = agenda["cbo"]
                if not prof.uf_conselho:
                    prof.uf_conselho = "DF"
                prof.save()
                resumo["atualizadas"] += 1
            prof.horarios.all().delete()
            HorarioAtendimento.objects.bulk_create([
                HorarioAtendimento(
                    profissional=prof, unidade=unidades[h["unidade"]], dia_semana=h["dia_semana"],
                    inicio=time(*map(int, h["inicio"].split(":"))), fim=time(*map(int, h["fim"].split(":"))),
                    duracao_minutos=h["duracao_minutos"], vagas=h["vagas"],
                ) for h in agenda["horarios"]
            ])
            resumo["horarios"] += len(agenda["horarios"])
    return resumo


def relatorio(plano, avisos):
    """Texto para conferir antes de aplicar."""
    linhas = [f"{len(plano)} agendas, {sum(len(a['horarios']) for a in plano)} faixas de horário."]
    fora = [a for a in plano if not a["agendamento_online"]]
    if fora:
        linhas.append(f"Fora do agendamento online ({len(fora)}): "
                      + "; ".join(f"{a['nome']} ({a['motivo_fora_do_online']})" for a in fora))
    grupos = sorted({(a["nome"], h["vagas"]) for a in plano for h in a["horarios"] if h["vagas"] > 1},
                    key=lambda x: -x[1])
    if grupos:
        linhas.append("Várias pessoas no mesmo horário: " + "; ".join(f"{n} ({v})" for n, v in grupos))
    for aviso in avisos:
        linhas.append("Aviso: " + aviso)
    return "\n".join(linhas)
