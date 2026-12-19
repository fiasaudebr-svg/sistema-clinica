"""
Importação dos dados do sistema anterior.

Aceita planilhas (.csv, .xlsx) — uma por assunto, ou uma planilha com várias abas — e
arquivos .zip com tudo junto (inclusive uma pasta "documentos/" com os anexos dos pacientes).

Cada planilha é reconhecida pelo nome (ex.: "pacientes.csv", aba "Agenda") ou pelas colunas.
As colunas também são reconhecidas pelo nome, com ou sem acento, em vários jeitos comuns
("Dt. Nascimento", "data_nasc", "Nascimento"...). Veja COLUNAS abaixo.

Regras importantes:
- Pode rodar quantas vezes quiser: o que já foi importado é atualizado, não duplicado
  (usa o código do sistema anterior, o CPF ou o nome para reconhecer cada registro).
- Sempre dá para SIMULAR primeiro: tudo roda e no fim é desfeito, só sobra o relatório.
- Uma linha com problema não impede as outras: ela aparece no relatório com o motivo.
"""
import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from .models import (
    Agendamento, Autorizacao, Convenio, DocumentoPaciente, Especialidade, Evolucao, Guia, ItemGuia, Paciente,
    Procedimento, Profissional, ValorConvenio,
)


class ImportacaoErro(Exception):
    pass


class _Desfazer(Exception):
    """Usada para desfazer tudo no modo simulação."""


# ---------------------------------------------------------------------------
# Normalização de textos, datas e números
# ---------------------------------------------------------------------------
def chave(texto):
    """'Dt. Nascimento' -> 'dtnascimento'."""
    texto = re.sub(r"[ºª°]", "", str(texto or ""))  # "Nº Guia" -> "N Guia"
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    palavras = [p for p in re.split(r"[^a-z0-9]+", texto) if p and p not in _LIGACOES]
    return "".join(palavras)


# "Data de nascimento" e "Data nascimento" viram a mesma chave
_LIGACOES = {"de", "da", "do", "das", "dos", "na", "no", "nas", "nos", "e"}


def texto(valor):
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)  # 12345.0 vindo do Excel
    return str(valor).strip()


def so_numeros(valor):
    return re.sub(r"\D", "", texto(valor))


FORMATOS_DATA = ["%d/%m/%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d", "%d%m%Y", "%Y%m%d"]
FORMATOS_HORA = ["%H:%M", "%H:%M:%S", "%Hh%M", "%Hh", "%H%M"]


def ler_data(valor):
    if valor in (None, ""):
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    t = texto(valor).split(" ")[0].split("T")[0]
    for fmt in FORMATOS_DATA:
        try:
            d = datetime.strptime(t, fmt).date()
            if d.year < 100:
                d = d.replace(year=d.year + 1900)
            return d
        except ValueError:
            continue
    raise ValueError(f"data '{valor}' não reconhecida")


def ler_hora(valor):
    if valor in (None, ""):
        return None
    if isinstance(valor, datetime):
        return valor.time()
    if isinstance(valor, time):
        return valor
    if isinstance(valor, (int, float)) and 0 <= valor < 1:  # fração do dia (Excel)
        minutos = round(valor * 24 * 60)
        return time(minutos // 60 % 24, minutos % 60)
    t = texto(valor).lower().replace(" ", "")
    for fmt in FORMATOS_HORA:
        try:
            return datetime.strptime(t, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"hora '{valor}' não reconhecida")


def ler_data_hora(valor, hora=None):
    """Aceita '25/03/2024 14:30', datetime do Excel ou data + coluna de hora separada."""
    if valor in (None, ""):
        return None
    if isinstance(valor, datetime) and hora in (None, ""):
        dt = valor
    else:
        partes = texto(valor).replace("T", " ").split(" ") if not isinstance(valor, (date, datetime)) else []
        dia = ler_data(valor)
        h = ler_hora(hora) if hora not in (None, "") else (ler_hora(partes[1][:8]) if len(partes) > 1 and partes[1] else time(0, 0))
        dt = datetime.combine(dia, h)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def ler_valor(valor):
    if valor in (None, ""):
        return None
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor)).quantize(Decimal("0.01"))
    t = re.sub(r"[^\d,.\-]", "", texto(valor))
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")  # 1.234,56
    try:
        return Decimal(t).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"valor '{valor}' não reconhecido")


def ler_inteiro(valor, padrao=None):
    n = so_numeros(texto(valor).split(",")[0].split(".")[0])
    return int(n) if n else padrao


# ---------------------------------------------------------------------------
# Colunas aceitas por tipo de planilha (o primeiro nome é o "oficial", usado no modelo)
# ---------------------------------------------------------------------------
_PAC = ["paciente", "nomepaciente", "nomedopaciente", "cliente"]
_PAC_COD = ["codpaciente", "codigopaciente", "idpaciente", "pacienteid", "prontuario", "nprontuario",
            "numeroprontuario", "codcliente"]
_PROF = ["profissional", "nomeprofissional", "medico", "terapeuta", "prestador", "atendente", "executante"]
_PROF_COD = ["codprofissional", "codigoprofissional", "idprofissional", "codmedico", "idmedico", "codprestador"]
_CONV = ["convenio", "nomeconvenio", "plano", "operadora", "planodesaude"]
_CONV_COD = ["codconvenio", "codigoconvenio", "idconvenio", "codplano"]

COLUNAS = {
    "convenios": {
        "codigo": ["codigo", "cod", "id", "codconvenio", "idconvenio"],
        "nome": ["nome", "convenio", "operadora", "razaosocial", "descricao", "plano"],
        "registro_ans": ["registroans", "ans", "codigoans", "regans"],
        "codigo_prestador": ["codigoprestador", "codigonaoperadora", "codprestador", "codigocontratado"],
        "versao_tiss": ["versaotiss", "tiss", "versao"],
    },
    "profissionais": {
        "codigo": ["codigo", "cod", "id", "codprofissional", "idprofissional", "codmedico"],
        "nome": ["nome", "profissional", "medico", "nomeprofissional"],
        "especialidade": ["especialidade", "area", "especialidades"],
        "conselho": ["conselho", "tipoconselho", "siglaconselho"],
        "numero_conselho": ["numeroconselho", "nconselho", "registro", "crm", "crefito", "crp", "crfa", "crn",
                            "numeroregistro", "registroconselho", "numconselho", "nrconselho", "numregistro"],
        "uf_conselho": ["ufconselho", "uf", "estado"],
        "cbo": ["cbo", "codigocbo", "cbos"],
    },
    "procedimentos": {
        "codigo": ["codigo", "codigotuss", "tuss", "cod", "codprocedimento", "codigoprocedimento"],
        "descricao": ["descricao", "procedimento", "nome", "descricaoprocedimento"],
        "especialidade": ["especialidade", "area"],
        "valor_particular": ["valorparticular", "particular", "valor", "preco", "valorpadrao"],
        "convenio": _CONV,
        "valor_convenio": ["valorconvenio", "valorplano", "valornoconvenio"],
    },
    "pacientes": {
        "codigo": ["codigo", "cod", "id", "prontuario", "nprontuario", "numeroprontuario"] + _PAC_COD,
        "nome": ["nome", "nomecompleto"] + _PAC,
        "cpf": ["cpf", "cpfpaciente", "documento", "nrcpf"],
        "data_nascimento": ["datanascimento", "nascimento", "dtnascimento", "dtnasc", "datanasc", "datadenascimento",
                            "nasc"],
        "sexo": ["sexo", "genero"],
        "telefone": ["celular", "telefone", "whatsapp", "fone", "telcelular", "telefone1", "telefonecelular",
                     "tel", "contato", "telefones"],
        "telefone2": ["telefone2", "telresidencial", "telefoneresidencial", "fonefixo", "residencial"],
        "email": ["email", "mail"],
        "convenio": _CONV,
        "convenio_codigo": _CONV_COD,
        "numero_carteirinha": ["carteirinha", "numerocarteirinha", "ncarteirinha", "matricula", "carteira",
                               "numerocarteira", "matriculaconvenio", "codbeneficiario"],
        "validade_carteirinha": ["validadecarteirinha", "validade", "validadecarteira", "dtvalidade"],
    },
    "agenda": {
        "codigo": ["codigo", "cod", "id", "codagendamento", "idagendamento", "idagenda", "codagenda"],
        "paciente": _PAC + ["nome"],
        "paciente_codigo": _PAC_COD,
        "cpf": ["cpf", "cpfpaciente"],
        "profissional": _PROF,
        "profissional_codigo": _PROF_COD,
        "data": ["data", "dataatendimento", "dataagendamento", "dia", "dataconsulta", "datahora", "inicio",
                 "dtagenda", "dtatendimento", "horario"],
        "hora": ["hora", "horainicio", "horaatendimento", "horaagendamento", "hrinicio"],
        "hora_fim": ["horafim", "horatermino", "fim", "hrfim"],
        "duracao": ["duracao", "duracaominutos", "tempo", "minutos"],
        "status": ["status", "situacao", "estado", "compareceu"],
        "convenio": _CONV,
        "convenio_codigo": _CONV_COD,
        "procedimento": ["procedimento", "codigoprocedimento", "codprocedimento", "tuss", "servico"],
        "observacoes": ["observacoes", "observacao", "obs", "anotacoes"],
    },
    "prontuario": {
        "codigo": ["codigo", "cod", "id", "codevolucao", "idevolucao", "idatendimento", "codatendimento"],
        "paciente": _PAC + ["nome"],
        "paciente_codigo": _PAC_COD,
        "cpf": ["cpf", "cpfpaciente"],
        "profissional": _PROF,
        "profissional_codigo": _PROF_COD,
        "data": ["data", "dataatendimento", "dataevolucao", "datahora", "dia", "dtatendimento", "dtevolucao"],
        "hora": ["hora", "horaatendimento"],
        "texto": ["evolucao", "texto", "descricao", "anotacao", "anotacoes", "historico", "conteudo", "prontuario",
                  "relato", "anamnese", "observacao", "observacoes"],
        "procedimento": ["procedimento", "codigoprocedimento", "codprocedimento", "tuss"],
    },
    "autorizacoes": {
        "codigo": ["codigo", "cod", "id", "idautorizacao"],
        "paciente": _PAC + ["nome"],
        "paciente_codigo": _PAC_COD,
        "cpf": ["cpf", "cpfpaciente"],
        "convenio": _CONV,
        "convenio_codigo": _CONV_COD,
        "especialidade": ["especialidade", "area"],
        "profissional": _PROF,
        "senha": ["senha", "senhaautorizacao", "nsenha"],
        "numero_guia_operadora": ["guiaoperadora", "numeroguiaoperadora", "nguiaoperadora", "guia", "numeroguia"],
        "data_autorizacao": ["dataautorizacao", "data", "autorizadaem", "dtautorizacao"],
        "validade": ["validade", "validadesenha", "datavalidade", "validaate", "dtvalidade"],
        "sessoes": ["sessoes", "sessoesautorizadas", "quantidade", "qtd", "qtde", "quantidadeautorizada"],
        "sessoes_usadas": ["sessoesusadas", "sessoesrealizadas", "realizadas", "utilizadas", "usadas"],
        "observacoes": ["observacoes", "observacao", "obs"],
    },
    "guias": {
        "codigo": ["codigo", "cod", "id", "idguia", "codguia"],
        "numero_guia_prestador": ["numeroguiaprestador", "guiaprestador", "nguiaprestador", "numeroguia", "guia",
                                  "nguia"],
        "numero_guia_operadora": ["numeroguiaoperadora", "guiaoperadora", "nguiaoperadora"],
        "paciente": _PAC + ["nome"],
        "paciente_codigo": _PAC_COD,
        "cpf": ["cpf", "cpfpaciente"],
        "convenio": _CONV,
        "convenio_codigo": _CONV_COD,
        "profissional": _PROF,
        "profissional_codigo": _PROF_COD,
        "data": ["dataatendimento", "data", "dataexecucao", "dtatendimento", "datarealizacao"],
        "senha": ["senha", "senhaautorizacao"],
        "carteirinha": ["carteirinha", "numerocarteirinha", "matricula", "carteira"],
        "procedimento": ["procedimento", "codigoprocedimento", "codprocedimento", "tuss", "codigotuss"],
        "descricao_procedimento": ["descricaoprocedimento", "descricao", "nomeprocedimento"],
        "quantidade": ["quantidade", "qtd", "qtde"],
        "valor": ["valor", "valorunitario", "valorcobrado", "valortotal", "valorapresentado"],
        "valor_pago": ["valorpago", "pago", "valorrecebido", "recebido", "valorliberado"],
        "valor_glosado": ["valorglosado", "glosa", "valorglosa", "glosado"],
        "motivo_glosa": ["motivoglosa", "motivo", "descricaoglosa"],
        "status": ["status", "situacao"],
        "data_pagamento": ["datapagamento", "dtpagamento", "pagoem", "dataretorno"],
    },
}

ORDEM = ["convenios", "profissionais", "procedimentos", "pacientes", "autorizacoes", "agenda", "prontuario",
         "guias"]

NOMES_TIPO = {
    "convenios": "Convênios", "profissionais": "Profissionais", "procedimentos": "Procedimentos",
    "pacientes": "Pacientes", "agenda": "Agenda", "prontuario": "Prontuário (evoluções)",
    "autorizacoes": "Autorizações", "guias": "Guias / faturamento", "documentos": "Documentos dos pacientes",
}

# Palavras no nome do arquivo/aba que indicam o tipo
PISTAS_NOME = [
    ("prontuario", ["prontuario", "evoluc", "evolucoes", "anotac", "historicoclinico", "atendimentos"]),
    ("autorizacoes", ["autoriza", "senhas"]),
    ("guias", ["guia", "faturamento", "faturas", "conta"]),
    ("agenda", ["agenda", "agendamento", "consulta", "marcac", "horarios"]),
    ("procedimentos", ["procedimento", "tabela", "servicos", "tuss"]),
    ("profissionais", ["profissiona", "medico", "terapeuta", "prestador", "equipe"]),
    ("convenios", ["convenio", "planos", "operadora"]),
    ("pacientes", ["paciente", "cliente", "cadastro"]),
]


def mapear_colunas(cabecalho, tipo):
    """Devolve ({campo: índice_da_coluna}, [colunas não usadas])."""
    chaves = [chave(c) for c in cabecalho]
    mapa = {}
    for campo, apelidos in COLUNAS[tipo].items():
        for apelido in apelidos:
            if apelido in chaves and chaves.index(apelido) not in mapa.values():
                mapa[campo] = chaves.index(apelido)
                break
    # 2ª tentativa: nome de coluna mais comprido que contém um apelido (ex.: "Código do prestador na operadora")
    for campo, apelidos in COLUNAS[tipo].items():
        if campo in mapa:
            continue
        for apelido in (a for a in apelidos if len(a) >= 8):
            achado = next((i for i, k in enumerate(chaves) if apelido in k and i not in mapa.values()), None)
            if achado is not None:
                mapa[campo] = achado
                break
    nao_usadas = [cabecalho[i] for i in range(len(cabecalho)) if i not in mapa.values() and texto(cabecalho[i])]
    return mapa, nao_usadas


def adivinhar_tipo(nome, cabecalho):
    n = chave(Path(nome).stem)
    for tipo, pistas in PISTAS_NOME:
        if any(p in n for p in pistas):
            return tipo
    # Pelo conteúdo: o tipo cujas colunas mais "batem"
    melhor, pontos = None, 0
    for tipo in COLUNAS:
        mapa, _ = mapear_colunas(cabecalho, tipo)
        p = len(mapa) + (3 if tipo == "prontuario" and "texto" in mapa else 0)
        if p > pontos:
            melhor, pontos = tipo, p
    return melhor if pontos >= 2 else None


# ---------------------------------------------------------------------------
# Leitura dos arquivos
# ---------------------------------------------------------------------------
@dataclass
class Tabela:
    nome: str           # nome do arquivo ou "arquivo.xlsx › Aba"
    cabecalho: list
    linhas: list        # lista de listas
    tipo: str = None


def _decodificar(dados):
    for cod in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return dados.decode(cod)
        except UnicodeDecodeError:
            continue
    return dados.decode("latin-1", errors="replace")


def ler_csv(nome, dados):
    conteudo = _decodificar(dados)
    amostra = conteudo[:20000]
    try:
        dialeto = csv.Sniffer().sniff(amostra, delimiters=";,\t|")
        sep = dialeto.delimiter
    except csv.Error:
        sep = ";" if amostra.count(";") >= amostra.count(",") else ","
    linhas = [l for l in csv.reader(io.StringIO(conteudo), delimiter=sep) if any(c.strip() for c in l)]
    if not linhas:
        return []
    return [Tabela(nome, linhas[0], linhas[1:])]


def ler_xlsx(nome, dados):
    try:
        import openpyxl
    except ImportError as erro:  # pragma: no cover
        raise ImportacaoErro("Para ler Excel instale o pacote openpyxl (pip install openpyxl).") from erro
    try:
        livro = openpyxl.load_workbook(io.BytesIO(dados), read_only=True, data_only=True)
    except Exception as erro:  # noqa: BLE001 - arquivo corrompido ou de outro formato
        raise ImportacaoErro(f"{nome}: não consegui abrir como Excel (.xlsx).") from erro
    tabelas = []
    for aba in livro.worksheets:
        linhas = [list(l) for l in aba.iter_rows(values_only=True) if any(c not in (None, "") for c in l)]
        if not linhas:
            continue
        cab = [texto(c) for c in linhas[0]]
        nome_tab = f"{nome} › {aba.title}" if len(livro.worksheets) > 1 else nome
        t = Tabela(nome_tab, cab, linhas[1:])
        # O nome da aba ajuda a descobrir o tipo
        t._pista = aba.title if len(livro.worksheets) > 1 else nome
        tabelas.append(t)
    livro.close()
    return tabelas


@dataclass
class Pacote:
    tabelas: list = field(default_factory=list)
    documentos: list = field(default_factory=list)   # [(chave_paciente, nome_arquivo, bytes)]
    avisos: list = field(default_factory=list)


EXTENSOES_DOC = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".doc", ".docx", ".tif", ".tiff", ".gif",
                 ".bmp", ".txt", ".rtf", ".odt"}


def ler_arquivo(nome, dados, pacote=None):
    """Lê um .csv, .xlsx ou .zip e junta tudo num Pacote."""
    pacote = pacote or Pacote()
    ext = Path(nome).suffix.lower()
    if ext in (".csv", ".txt", ".tsv"):
        pacote.tabelas += ler_csv(nome, dados)
    elif ext in (".xlsx", ".xlsm"):
        pacote.tabelas += ler_xlsx(nome, dados)
    elif ext in (".gbk", ".fbk", ".fdb"):
        _ler_firebird(nome, dados, pacote)
    elif ext == ".xls":
        raise ImportacaoErro(f"{nome}: é Excel antigo (.xls). Abra no Excel e use 'Salvar como' → .xlsx ou .csv.")
    elif ext == ".zip":
        try:
            z = zipfile.ZipFile(io.BytesIO(dados))
        except zipfile.BadZipFile as erro:
            raise ImportacaoErro(f"{nome}: arquivo .zip danificado.") from erro
        for info in z.infolist():
            if info.is_dir() or "__MACOSX" in info.filename or PurePosixPath(info.filename).name.startswith("."):
                continue
            partes = PurePosixPath(info.filename).parts
            pasta_docs = [i for i, p in enumerate(partes) if chave(p) in ("documentos", "anexos", "arquivos")]
            if pasta_docs and len(partes) > pasta_docs[0] + 2:
                # documentos/<código ou CPF do paciente>/<arquivo>
                pacote.documentos.append((partes[pasta_docs[0] + 1], partes[-1], z.read(info)))
                continue
            sub = PurePosixPath(info.filename).suffix.lower()
            if sub in (".csv", ".tsv", ".xlsx", ".xlsm", ".xls"):
                try:
                    ler_arquivo(PurePosixPath(info.filename).name, z.read(info), pacote)
                except ImportacaoErro as erro:
                    pacote.avisos.append(str(erro))
            elif sub not in EXTENSOES_DOC:
                pacote.avisos.append(f"{info.filename}: ignorado (formato não reconhecido).")
    else:
        raise ImportacaoErro(
            f"{nome}: formato '{ext or 'sem extensão'}' ainda não é lido diretamente. "
            "Exporte em planilha (.xlsx ou .csv) ou envie o arquivo para análise."
        )
    return pacote


def _ler_firebird(nome, dados, pacote):
    """Backup do Konsist (Firebird). Usa o gbak do Firebird instalado no computador."""
    import os
    import tempfile
    from .integracoes import firebird
    with tempfile.TemporaryDirectory(prefix="backup_") as pasta:
        caminho = Path(pasta) / Path(nome).name
        caminho.write_bytes(dados)
        try:
            tabelas, escolhidas, _ = firebird.converter(
                caminho, usuario=os.environ.get("FIREBIRD_USUARIO", firebird.USUARIO_PADRAO),
                senha=os.environ.get("FIREBIRD_SENHA", firebird.SENHA_PADRAO),
                charset=os.environ.get("FIREBIRD_CHARSET", "WIN1252"),
            )
        except firebird.FirebirdErro as erro:
            raise ImportacaoErro(f"{nome}: {erro}") from erro
    firebird.para_pacote(tabelas, escolhidas, pacote, nome_arquivo=Path(nome).name)


# ---------------------------------------------------------------------------
# Relatório
# ---------------------------------------------------------------------------
@dataclass
class ResultadoTabela:
    nome: str
    tipo: str
    colunas: dict = field(default_factory=dict)       # campo -> nome da coluna
    nao_usadas: list = field(default_factory=list)
    criados: int = 0
    atualizados: int = 0
    iguais: int = 0
    erros: list = field(default_factory=list)          # (linha, mensagem)
    avisos: list = field(default_factory=list)

    @property
    def total(self):
        return self.criados + self.atualizados + self.iguais + len(self.erros)

    @property
    def nome_tipo(self):
        return NOMES_TIPO.get(self.tipo, self.tipo or "não reconhecido")


@dataclass
class Relatorio:
    simulacao: bool
    tabelas: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    criados_automaticamente: dict = field(default_factory=dict)   # "Profissionais" -> [nomes]

    def anotar_criado(self, tipo, nome):
        lista = self.criados_automaticamente.setdefault(tipo, [])
        if nome not in lista:
            lista.append(nome)

    @property
    def total_erros(self):
        return sum(len(t.erros) for t in self.tabelas)

    def texto(self):
        linhas = [("SIMULAÇÃO (nada foi gravado)" if self.simulacao else "IMPORTAÇÃO CONCLUÍDA")]
        for t in self.tabelas:
            linhas.append(f"\n{t.nome} → {t.nome_tipo}")
            if t.tipo:
                linhas.append(f"  novos {t.criados} · atualizados {t.atualizados} · já existiam {t.iguais} · "
                              f"com erro {len(t.erros)}")
                linhas.append("  colunas: " + ", ".join(f"{c} ← '{n}'" for c, n in t.colunas.items()))
                if t.nao_usadas:
                    linhas.append("  colunas ignoradas: " + ", ".join(map(str, t.nao_usadas)))
            for a in t.avisos:
                linhas.append(f"  aviso: {a}")
            for linha, msg in t.erros[:30]:
                linhas.append(f"  linha {linha}: {msg}")
            if len(t.erros) > 30:
                linhas.append(f"  ... e mais {len(t.erros) - 30} linha(s) com erro")
        for tipo, nomes in self.criados_automaticamente.items():
            linhas.append(f"\n{tipo} criados automaticamente (confira em Cadastros): " + ", ".join(nomes[:30]))
        for a in self.avisos:
            linhas.append(f"\nAviso: {a}")
        return "\n".join(linhas)


# ---------------------------------------------------------------------------
# Importador
# ---------------------------------------------------------------------------
class Importador:
    def __init__(self, relatorio):
        self.rel = relatorio
        self._aviso_linha = None
        self._ultimo_pk = None
        self._guias_desta_tabela = set()

    # --- Procurar ou criar registros relacionados ---------------------------------
    def especialidade(self, nome):
        nome = texto(nome) or "Não informada"
        esp = Especialidade.objects.filter(nome__iexact=nome).first()
        if esp is None:
            esp = Especialidade.objects.create(nome=nome[:80])
            self.rel.anotar_criado("Especialidades", esp.nome)
        return esp

    def convenio(self, nome=None, codigo=None):
        nome, codigo = texto(nome), texto(codigo)
        if not nome and not codigo:
            return None
        if chave(nome) in ("particular", "part", "naotem", "nenhum", "semconvenio", "privado", "0"):
            return None
        if codigo in ("0", "-1"):
            codigo = ""
            if not nome:
                return None
        c = None
        if codigo:
            c = Convenio.objects.filter(codigo_origem=codigo).first()
        if c is None and nome:
            c = Convenio.objects.filter(nome__iexact=nome).first()
        if c is None and nome:
            c = Convenio.objects.create(nome=nome[:120], codigo_origem=codigo)
            self.rel.anotar_criado("Convênios", c.nome)
        return c

    def profissional(self, nome=None, codigo=None, obrigatorio=True):
        nome, codigo = texto(nome), texto(codigo)
        p = None
        if codigo:
            p = Profissional.objects.filter(codigo_origem=codigo).first()
        if p is None and nome:
            p = Profissional.objects.filter(nome__iexact=nome).first()
        if p is None and nome:
            p = Profissional.objects.create(
                nome=nome[:120], codigo_origem=codigo, especialidade=self.especialidade(""),
                conselho="", numero_conselho="", uf_conselho="", agendamento_online=False,
            )
            self.rel.anotar_criado("Profissionais", p.nome)
        if p is None and obrigatorio:
            raise ValueError("profissional não informado")
        return p

    def procedimento(self, codigo=None, descricao=None, especialidade=None):
        codigo, descricao = texto(codigo), texto(descricao)
        if not codigo and not descricao:
            return None
        p = None
        if codigo:
            p = (Procedimento.objects.filter(codigo=codigo).first()
                 or Procedimento.objects.filter(codigo_origem=codigo).first())
        if p is None and descricao:
            p = Procedimento.objects.filter(descricao__iexact=descricao).first()
        if p is None and codigo and not so_numeros(codigo) and not descricao:
            # Veio só o nome do procedimento (ex.: "Sessão de fisioterapia")
            p = Procedimento.objects.filter(descricao__iexact=codigo).first()
            if p is None:
                descricao, codigo = codigo, ""
        if p is None:
            p = Procedimento.objects.create(codigo=(codigo or "00000000")[:20], descricao=(descricao or codigo)[:200],
                                            especialidade=especialidade, codigo_origem=codigo)
            self.rel.anotar_criado("Procedimentos", f"{p.codigo} {p.descricao}")
        return p

    def paciente(self, dados):
        """Acha o paciente pelo código antigo, CPF ou nome (nessa ordem)."""
        codigo = texto(dados.get("paciente_codigo"))
        cpf = so_numeros(dados.get("cpf"))
        nome = texto(dados.get("paciente"))
        p = None
        if codigo:
            p = Paciente.objects.filter(codigo_origem=codigo).first()
        if p is None and len(cpf) == 11:
            p = Paciente.objects.filter(cpf=cpf).first()
        if p is None and nome:
            achados = list(Paciente.objects.filter(nome__iexact=nome)[:2])
            if len(achados) > 1:
                raise ValueError(f"há mais de um paciente chamado '{nome}': inclua o código ou CPF")
            p = achados[0] if achados else None
        if p is None and nome and not codigo and so_numeros(nome) == nome:
            p = Paciente.objects.filter(codigo_origem=nome).first()  # coluna "paciente" com o código
        if p is None:
            raise ValueError(f"paciente não encontrado ({nome or codigo or cpf or 'em branco'}): "
                             "importe a planilha de pacientes antes")
        return p

    # --- Uma função por tipo de planilha ------------------------------------------
    def convenios(self, d):
        nome = texto(d.get("nome"))
        if not nome:
            raise ValueError("convênio sem nome")
        codigo = texto(d.get("codigo"))
        c = (Convenio.objects.filter(codigo_origem=codigo).first() if codigo else None) \
            or Convenio.objects.filter(nome__iexact=nome).first()
        campos = {"nome": nome[:120], "registro_ans": so_numeros(d.get("registro_ans"))[:20],
                  "codigo_prestador": texto(d.get("codigo_prestador"))[:20]}
        if texto(d.get("versao_tiss")):
            campos["versao_tiss"] = texto(d.get("versao_tiss"))[:10]
        return self._salvar(Convenio, c, campos, codigo)

    def profissionais(self, d):
        nome = texto(d.get("nome"))
        if not nome:
            raise ValueError("profissional sem nome")
        codigo = texto(d.get("codigo"))
        p = (Profissional.objects.filter(codigo_origem=codigo).first() if codigo else None) \
            or Profissional.objects.filter(nome__iexact=nome).first()
        campos = {"nome": nome[:120]}
        if texto(d.get("especialidade")) or p is None:
            campos["especialidade"] = self.especialidade(d.get("especialidade"))
        for c, tam in (("conselho", 20), ("numero_conselho", 20), ("uf_conselho", 2), ("cbo", 10)):
            v = texto(d.get(c))
            if v or p is None:
                campos[c] = (v.upper() if c in ("conselho", "uf_conselho") else v)[:tam]
        if p is None:
            campos["agendamento_online"] = False  # liga depois de conferir horários
        return self._salvar(Profissional, p, campos, codigo)

    def procedimentos(self, d):
        codigo, descricao = texto(d.get("codigo")), texto(d.get("descricao"))
        if not codigo and not descricao:
            raise ValueError("procedimento sem código e sem descrição")
        p = (Procedimento.objects.filter(codigo=codigo).first() if codigo else None) \
            or (Procedimento.objects.filter(descricao__iexact=descricao).first() if descricao else None)
        campos = {"codigo": (codigo or "00000000")[:20], "descricao": (descricao or codigo)[:200]}
        if texto(d.get("especialidade")):
            campos["especialidade"] = self.especialidade(d.get("especialidade"))
        valor = ler_valor(d.get("valor_particular"))
        conv = self.convenio(d.get("convenio"))
        if valor is not None and not (conv and d.get("valor_convenio") in (None, "")):
            campos["valor_particular"] = valor
        res = self._salvar(Procedimento, p, campos, codigo)
        proc = p or Procedimento.objects.get(pk=self._ultimo_pk)
        valor_conv = ler_valor(d.get("valor_convenio"))
        if valor_conv is None and conv and valor is not None:
            valor_conv = valor  # planilha "procedimento; convênio; valor"
        if conv and valor_conv is not None:
            ValorConvenio.objects.update_or_create(procedimento=proc, convenio=conv, defaults={"valor": valor_conv})
        return res

    def pacientes(self, d):
        nome = texto(d.get("nome"))
        if not nome:
            raise ValueError("paciente sem nome")
        codigo = texto(d.get("codigo"))
        cpf = so_numeros(d.get("cpf"))
        if cpf and len(cpf) < 11 and len(cpf) >= 9:
            cpf = cpf.zfill(11)  # CPF que perdeu o zero à esquerda no Excel
        if cpf and len(cpf) != 11:
            self._aviso_linha = f"CPF '{d.get('cpf')}' inválido: importado sem CPF"
            cpf = ""
        nasc = ler_data(d.get("data_nascimento"))
        p = None
        if codigo:
            p = Paciente.objects.filter(codigo_origem=codigo).first()
        if p is None and cpf:
            p = Paciente.objects.filter(cpf=cpf).first()
        if p is None:
            # Mesmo nome, ainda sem CPF (ex.: importado antes de outra planilha que tem o CPF)
            filtro = Paciente.objects.filter(nome__iexact=nome, cpf__isnull=True)
            p = filtro.filter(data_nascimento=nasc).first() if nasc else (filtro.first() if not cpf else None)
        if cpf and p is not None and p.cpf != cpf and Paciente.objects.filter(cpf=cpf).exclude(pk=p.pk).exists():
            raise ValueError(f"CPF {cpf} já pertence a outro paciente")
        telefone = so_numeros(d.get("telefone")) or so_numeros(d.get("telefone2"))
        if len(telefone) > 13:  # "61999990000 / 6133330000"
            telefone = telefone[:11]
        campos = {"nome": nome[:150]}
        if cpf:
            campos["cpf"] = cpf
        if nasc:
            campos["data_nascimento"] = nasc
        if telefone:
            campos["telefone"] = telefone[:20]
        sexo = chave(d.get("sexo"))[:1].upper()
        if sexo in ("M", "F"):
            campos["sexo"] = sexo
        email = texto(d.get("email"))
        if email and "@" in email:
            campos["email"] = email[:254]
        if texto(d.get("convenio")) or texto(d.get("convenio_codigo")):
            campos["convenio"] = self.convenio(d.get("convenio"), d.get("convenio_codigo"))
        if texto(d.get("numero_carteirinha")):
            campos["numero_carteirinha"] = texto(d.get("numero_carteirinha"))[:30]
        if d.get("validade_carteirinha") not in (None, ""):
            campos["validade_carteirinha"] = ler_data(d.get("validade_carteirinha"))
        return self._salvar(Paciente, p, campos, codigo)

    STATUS_AGENDA = [
        (Agendamento.AGENDADO, ["naoconfirm", "aconfirmar"]),
        (Agendamento.FALTOU, ["falt", "naocompareceu", "ausente", "naoveio"]),
        (Agendamento.CANCELADO, ["cancel", "desmarc", "excluid", "remarcad"]),
        (Agendamento.ATENDIDO, ["atendid", "realizad", "compareceu", "finaliz", "concluid", "presente",
                                "executad"]),
        (Agendamento.CONFIRMADO, ["confirm"]),
        (Agendamento.CHEGOU, ["chegou", "aguard", "emespera"]),
        (Agendamento.AGENDADO, ["agend", "marcad", "pendente", "aberto"]),
    ]

    def _status_agenda(self, valor, inicio):
        k = chave(valor)
        if k in ("nao", "n"):      # coluna "Compareceu?"
            return Agendamento.FALTOU
        if k in ("sim", "s", "ok"):
            return Agendamento.ATENDIDO
        if k:
            for status, pistas in self.STATUS_AGENDA:
                if any(k.startswith(p) for p in pistas):
                    if status == Agendamento.CHEGOU and inicio.date() < timezone.localdate():
                        return Agendamento.ATENDIDO
                    return status
        return Agendamento.AGENDADO

    def _inicio(self, d):
        inicio = ler_data_hora(d.get("data"), d.get("hora"))
        if inicio is None:
            raise ValueError("sem data")
        return inicio

    def agenda(self, d):
        paciente = self.paciente(d)
        prof = self.profissional(d.get("profissional"), d.get("profissional_codigo"))
        inicio = self._inicio(d)
        if d.get("hora_fim") not in (None, ""):
            fim = timezone.make_aware(datetime.combine(timezone.localtime(inicio).date(), ler_hora(d.get("hora_fim"))))
        else:
            fim = inicio + timedelta(minutes=ler_inteiro(d.get("duracao"), 0) or 30)
        if fim <= inicio:
            fim = inicio + timedelta(minutes=30)
        codigo = texto(d.get("codigo"))
        a = (Agendamento.objects.filter(codigo_origem=codigo).first() if codigo else None) or \
            Agendamento.objects.filter(paciente=paciente, profissional=prof, inicio=inicio).first()
        campos = {
            "paciente": paciente, "profissional": prof, "inicio": inicio, "fim": fim,
            "status": self._status_agenda(d.get("status"), inicio),
            "convenio": (self.convenio(d.get("convenio"), d.get("convenio_codigo"))
                         if texto(d.get("convenio")) or texto(d.get("convenio_codigo")) else paciente.convenio),
        }
        if texto(d.get("procedimento")):
            campos["procedimento"] = self.procedimento(d.get("procedimento"), especialidade=prof.especialidade)
        if texto(d.get("observacoes")):
            campos["observacoes"] = texto(d.get("observacoes"))
        if a is None:
            campos["origem"] = "importado"
            # Lembrete de horários futuros: não reenviar o que o sistema antigo já mandou
        elif a.status in (Agendamento.ATENDIDO,) and campos["status"] == Agendamento.AGENDADO:
            campos.pop("status")  # não "desfaz" um atendimento já registrado
        return self._salvar(Agendamento, a, campos, codigo)

    def prontuario(self, d):
        conteudo = texto(d.get("texto"))
        if not conteudo:
            raise ValueError("evolução em branco")
        paciente = self.paciente(d)
        prof = self.profissional(d.get("profissional"), d.get("profissional_codigo"))
        inicio = self._inicio(d)
        codigo = texto(d.get("codigo"))
        ev = Evolucao.objects.filter(codigo_origem=codigo).first() if codigo else None
        if ev is not None:
            if ev.texto == conteudo:
                return "igual"
            ev.texto = conteudo
            ev.save(update_fields=["texto"])
            return "atualizado"
        # Junta com o agendamento do mesmo dia (vindo da planilha da agenda), se houver
        dia = timezone.localtime(inicio).date()
        ag = Agendamento.objects.filter(paciente=paciente, profissional=prof, inicio=inicio).first()
        if ag is None and timezone.localtime(inicio).time() == time(0, 0):
            ag = Agendamento.objects.filter(paciente=paciente, profissional=prof, inicio__date=dia).order_by("inicio").first()
        if ag is not None and hasattr(ag, "evolucao"):
            existente = ag.evolucao
            if conteudo in existente.texto:
                return "igual"
            if existente.finalizada and existente.assinatura_p7s:
                ag = None  # evolução assinada não se altera: cria outro registro no mesmo dia
            else:
                existente.texto = existente.texto.rstrip() + "\n\n---\n" + conteudo
                existente.save(update_fields=["texto"])
                return "atualizado"
        if ag is None:
            ag = Agendamento.objects.create(
                paciente=paciente, profissional=prof, inicio=inicio, fim=inicio + timedelta(minutes=30),
                status=Agendamento.ATENDIDO, origem="importado", convenio=paciente.convenio,
            )
        elif ag.status != Agendamento.ATENDIDO:
            ag.status = Agendamento.ATENDIDO
            ag.save(update_fields=["status"])
        ev = Evolucao.objects.create(agendamento=ag, profissional=prof, texto=conteudo, codigo_origem=codigo)
        Evolucao.objects.filter(pk=ev.pk).update(finalizada_em=inicio)  # finalizada: prontuário não muda mais
        if texto(d.get("procedimento")):
            ev.procedimentos.add(self.procedimento(d.get("procedimento"), especialidade=prof.especialidade))
        return "criado"

    def autorizacoes(self, d):
        paciente = self.paciente(d)
        conv = self.convenio(d.get("convenio"), d.get("convenio_codigo")) or paciente.convenio
        if conv is None:
            raise ValueError("autorização sem convênio")
        if texto(d.get("especialidade")):
            esp = self.especialidade(d.get("especialidade"))
        elif texto(d.get("profissional")):
            esp = self.profissional(d.get("profissional")).especialidade
        else:
            raise ValueError("informe a especialidade (ou o profissional) da autorização")
        data_aut = ler_data(d.get("data_autorizacao")) or timezone.localdate()
        senha = texto(d.get("senha"))[:20]
        codigo = texto(d.get("codigo"))
        a = (Autorizacao.objects.filter(codigo_origem=codigo).first() if codigo else None) or \
            Autorizacao.objects.filter(paciente=paciente, convenio=conv, senha=senha, data_autorizacao=data_aut).first()
        campos = {
            "paciente": paciente, "convenio": conv, "especialidade": esp, "senha": senha,
            "numero_guia_operadora": texto(d.get("numero_guia_operadora"))[:20], "data_autorizacao": data_aut,
            "validade": ler_data(d.get("validade")), "sessoes_autorizadas": ler_inteiro(d.get("sessoes"), 1) or 1,
        }
        obs = texto(d.get("observacoes"))
        usadas = ler_inteiro(d.get("sessoes_usadas"))
        if usadas:
            obs = (obs + f" (no sistema anterior já tinham sido usadas {usadas} sessões)").strip()
            campos["sessoes_autorizadas"] = max(campos["sessoes_autorizadas"] - usadas, 0)
            if campos["sessoes_autorizadas"] == 0:
                campos["encerrada"] = True
        if obs:
            campos["observacoes"] = obs
        return self._salvar(Autorizacao, a, campos, codigo)

    def guias(self, d):
        paciente = self.paciente(d)
        conv = self.convenio(d.get("convenio"), d.get("convenio_codigo")) or paciente.convenio
        if conv is None:
            raise ValueError("guia sem convênio")
        prof = self.profissional(d.get("profissional"), d.get("profissional_codigo"))
        dia = ler_data(d.get("data"))
        if dia is None:
            raise ValueError("guia sem data de atendimento")
        numero = texto(d.get("numero_guia_prestador"))[:20]
        # Sem número de guia: linhas do mesmo paciente, dia e convênio formam uma guia só
        codigo = texto(d.get("codigo")) or (f"{conv.pk}:{numero}" if numero else f"{conv.pk}:{paciente.pk}:{dia}")
        g = Guia.objects.filter(codigo_origem=codigo).first() if codigo else None
        nova = g is None
        # Guia com vários procedimentos vem em várias linhas: na 1ª linha os valores substituem,
        # nas seguintes somam.
        primeira_linha = nova or g.pk not in self._guias_desta_tabela
        pago, glosa = ler_valor(d.get("valor_pago")), ler_valor(d.get("valor_glosado"))
        st = chave(d.get("status"))
        if g is None:
            g = Guia(paciente=paciente, convenio=conv, profissional=prof, data_atendimento=dia,
                     numero_guia_prestador=numero, codigo_origem=codigo)
        g.numero_guia_operadora = texto(d.get("numero_guia_operadora"))[:20] or g.numero_guia_operadora
        g.senha_autorizacao = texto(d.get("senha"))[:20] or g.senha_autorizacao
        g.numero_carteirinha = texto(d.get("carteirinha"))[:30] or g.numero_carteirinha or paciente.numero_carteirinha
        if pago is not None:
            g.valor_pago = pago if primeira_linha or g.valor_pago is None else g.valor_pago + pago
        if glosa is not None:
            g.valor_glosado = glosa if primeira_linha or g.valor_glosado is None else g.valor_glosado + glosa
        if texto(d.get("motivo_glosa")):
            g.motivo_glosa = texto(d.get("motivo_glosa"))[:255]
        if d.get("data_pagamento") not in (None, ""):
            g.retorno_em = ler_data(d.get("data_pagamento"))
        if any(st.startswith(p) for p in ("glos",)) or (g.valor_glosado or 0) > 0:
            g.status = Guia.GLOSADA
        elif any(st.startswith(p) for p in ("pag", "receb", "liquid", "quit")) or g.valor_pago is not None:
            g.status = Guia.PAGA
        elif any(st.startswith(p) for p in ("pend", "abert", "afatur", "digit")):
            g.status = Guia.PENDENTE
        else:
            g.status = Guia.ENVIADA  # histórico: já faturada no sistema anterior
        if g.status in (Guia.PAGA, Guia.GLOSADA) and g.retorno_em is None:
            g.retorno_em = dia
        g.save()
        proc = self.procedimento(d.get("procedimento"), d.get("descricao_procedimento"), prof.especialidade)
        if proc is not None:
            qtd = ler_inteiro(d.get("quantidade"), 1) or 1
            valor = ler_valor(d.get("valor")) or Decimal("0")
            unitario = (valor / qtd).quantize(Decimal("0.01"))
            item = g.itens.filter(procedimento=proc).first()
            if item is None:
                ItemGuia.objects.create(guia=g, procedimento=proc, quantidade=qtd, valor_unitario=unitario)
            elif primeira_linha:  # reimportação: atualiza
                item.quantidade, item.valor_unitario = qtd, unitario
                item.save()
        self._guias_desta_tabela.add(g.pk)
        return "criado" if nova else "atualizado"

    # --- Utilitários ----------------------------------------------------------------
    def _salvar(self, modelo, obj, campos, codigo):
        if obj is None:
            if codigo:
                campos["codigo_origem"] = codigo[:60]
            obj = modelo.objects.create(**campos)
            self._ultimo_pk = obj.pk
            return "criado"
        self._ultimo_pk = obj.pk
        mudou = [c for c, v in campos.items() if getattr(obj, c) != v]
        if codigo and not obj.codigo_origem:
            obj.codigo_origem = codigo[:60]
            mudou.append("codigo_origem")
        if not mudou:
            return "igual"
        for c in mudou:
            if c != "codigo_origem":
                setattr(obj, c, campos[c])
        obj.save()
        return "atualizado"

    def documentos(self, docs, resultado):
        for i, (chave_paciente, nome, dados) in enumerate(docs, start=1):
            try:
                with transaction.atomic():
                    p = Paciente.objects.filter(codigo_origem=chave_paciente).first() or \
                        Paciente.objects.filter(cpf=so_numeros(chave_paciente) or None).first()
                    if p is None:
                        raise ValueError(f"pasta '{chave_paciente}': nenhum paciente com esse código ou CPF")
                    if DocumentoPaciente.objects.filter(paciente=p, nome_original=nome[:200]).exists():
                        resultado.iguais += 1
                        continue
                    n = chave(nome)
                    tipo = "carteirinha" if "carteir" in n else ("pedido" if any(x in n for x in ("pedido", "encaminh", "guia", "laudo")) else
                                                                ("identidade" if any(x in n for x in ("rg", "cnh", "identidade", "documento")) else "outro"))
                    doc = DocumentoPaciente(paciente=p, tipo=tipo, nome_original=nome[:200])
                    doc.arquivo.save(nome, ContentFile(dados), save=False)
                    doc.save()
                    resultado.criados += 1
            except ValueError as erro:
                resultado.erros.append((i, str(erro)))

    def importar_tabela(self, tabela, resultado):
        mapa, nao_usadas = mapear_colunas(tabela.cabecalho, tabela.tipo)
        resultado.colunas = {c: tabela.cabecalho[i] for c, i in mapa.items()}
        resultado.nao_usadas = nao_usadas
        obrigatorios = {
            "convenios": [["nome"]], "profissionais": [["nome"]], "procedimentos": [["codigo", "descricao"]],
            "pacientes": [["nome"]], "agenda": [["paciente", "paciente_codigo", "cpf"], ["data"]],
            "prontuario": [["paciente", "paciente_codigo", "cpf"], ["data"], ["texto"]],
            "autorizacoes": [["paciente", "paciente_codigo", "cpf"]],
            "guias": [["paciente", "paciente_codigo", "cpf"], ["data"]],
        }[tabela.tipo]
        faltando = [" ou ".join(g) for g in obrigatorios if not any(c in mapa for c in g)]
        if faltando:
            resultado.erros.append((1, "não achei a(s) coluna(s): " + "; ".join(faltando)
                                    + ". Renomeie o cabeçalho da planilha (veja os modelos)."))
            return
        self._guias_desta_tabela = set()
        funcao = getattr(self, tabela.tipo)
        for n, linha in enumerate(tabela.linhas, start=2):
            dados = {c: (linha[i] if i < len(linha) else None) for c, i in mapa.items()}
            if not any(texto(v) for v in dados.values()):
                continue
            self._aviso_linha = None
            try:
                with transaction.atomic():
                    situacao = funcao(dados)
            except ValueError as erro:
                resultado.erros.append((n, str(erro)))
                continue
            except Exception as erro:  # noqa: BLE001 - registra e segue para a próxima linha
                resultado.erros.append((n, f"erro inesperado: {erro}"))
                continue
            if self._aviso_linha:
                resultado.avisos.append(f"linha {n}: {self._aviso_linha}")
            if situacao == "criado":
                resultado.criados += 1
            elif situacao == "atualizado":
                resultado.atualizados += 1
            else:
                resultado.iguais += 1


def importar(pacote, simular=True, tipos=None):
    """
    Importa um Pacote (veja ler_arquivo). `tipos` = {nome_da_tabela: tipo} para forçar o tipo.
    Com simular=True tudo é desfeito no fim; só volta o relatório.
    """
    rel = Relatorio(simulacao=simular, avisos=list(pacote.avisos))
    for t in pacote.tabelas:
        if tipos and tipos.get(t.nome):
            t.tipo = tipos[t.nome]
        elif not t.tipo:
            t.tipo = adivinhar_tipo(getattr(t, "_pista", t.nome), t.cabecalho)
    pendentes = sorted(pacote.tabelas, key=lambda t: ORDEM.index(t.tipo) if t.tipo in ORDEM else 99)
    imp = Importador(rel)
    try:
        with transaction.atomic():
            for t in pendentes:
                res = ResultadoTabela(t.nome, t.tipo)
                rel.tabelas.append(res)
                if t.tipo not in COLUNAS:
                    res.erros.append((1, "não consegui descobrir o que é esta planilha. Escolha o tipo "
                                         "ou renomeie o arquivo (ex.: pacientes.csv, agenda.csv)."))
                    continue
                imp.importar_tabela(t, res)
            if pacote.documentos:
                res = ResultadoTabela(f"{len(pacote.documentos)} arquivo(s) na pasta documentos", "documentos")
                rel.tabelas.append(res)
                imp.documentos(pacote.documentos, res)
            if simular:
                raise _Desfazer
    except _Desfazer:
        pass
    return rel


def modelo_csv(tipo):
    """Planilha vazia com os nomes de coluna recomendados, para o usuário preencher/conferir."""
    saida = io.StringIO()
    csv.writer(saida, delimiter=";").writerow(COLUNAS[tipo].keys())
    return "\ufeff" + saida.getvalue()
