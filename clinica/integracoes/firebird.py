"""
Leitura de backups do Firebird (.gbk / .fbk) e de bancos Firebird (.fdb) — o formato do Konsist.

Passos:
1. Restaura o .gbk num banco temporário com o "gbak" do Firebird instalado no computador
   (quem usa o Konsist normalmente já tem o Firebird instalado; senão, instale o Firebird 3, 4 ou 5).
2. Lê todas as tabelas, grava cada uma em CSV (para conferência) e um arquivo "estrutura.txt"
   só com nomes de tabelas/colunas e quantidades — sem nenhum dado de paciente.
3. Escolhe as tabelas que interessam (pacientes, agenda, prontuário...) e entrega ao importador.
"""
import csv
import glob
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

USUARIO_PADRAO = "SYSDBA"
SENHA_PADRAO = "masterkey"


class FirebirdErro(Exception):
    pass


# ---------------------------------------------------------------------------
# Onde está o Firebird
# ---------------------------------------------------------------------------
def _candidatos_gbak():
    nomes = ["gbak.exe", "gbak"] if platform.system() == "Windows" else ["gbak"]
    for n in nomes:
        achado = shutil.which(n)
        if achado:
            yield achado
    padroes = [
        r"C:\Program Files\Firebird\Firebird_*\gbak.exe",
        r"C:\Program Files (x86)\Firebird\Firebird_*\gbak.exe",
        r"C:\Program Files\Firebird\Firebird_*\bin\gbak.exe",
        r"C:\Program Files (x86)\Firebird\Firebird_*\bin\gbak.exe",
        r"C:\Firebird*\gbak.exe", r"C:\Firebird*\bin\gbak.exe",
        r"C:\Konsist*\Firebird*\gbak.exe", r"C:\Konsist*\Firebird*\bin\gbak.exe",
        "/opt/firebird/bin/gbak", "/usr/lib/firebird/*/bin/gbak",
        "/Library/Frameworks/Firebird.framework/Resources/bin/gbak",
    ]
    # Versões mais novas primeiro
    for padrao in padroes:
        for achado in sorted(glob.glob(padrao), reverse=True):
            yield achado


def localizar_gbak(caminho=None):
    if caminho:
        if not Path(caminho).is_file():
            raise FirebirdErro(f"Não achei o gbak em {caminho}.")
        return str(caminho)
    for c in _candidatos_gbak():
        return c
    raise FirebirdErro(
        "Não encontrei o Firebird neste computador (programa 'gbak').\n"
        "- Se este é o computador onde o Konsist roda, ele costuma estar em C:\\Program Files\\Firebird.\n"
        "- Senão, instale o Firebird 5 (gratuito): https://firebirdsql.org/en/firebird-5-0/ "
        "(no Windows, opção 'Super Server' e deixe marcado 'copiar a biblioteca do cliente').\n"
        "- Ou informe o caminho com --gbak \"C:\\...\\gbak.exe\"."
    )


def _biblioteca_cliente(gbak):
    """fbclient.dll / libfbclient.so que acompanha o gbak (usado para ler o banco)."""
    pasta = Path(gbak).parent
    for nome in ("fbclient.dll", "libfbclient.so", "libfbclient.dylib"):
        for p in (pasta / nome, pasta.parent / nome, pasta.parent / "lib" / nome):
            if p.is_file():
                return str(p)
    return None


# ---------------------------------------------------------------------------
# Restaurar e ler
# ---------------------------------------------------------------------------
def restaurar(gbk, destino, gbak=None, usuario=USUARIO_PADRAO, senha=SENHA_PADRAO):
    gbak = localizar_gbak(gbak)
    if Path(destino).exists():
        Path(destino).unlink()
    cmd = [gbak, "-c", "-user", usuario, "-password", senha, str(gbk), str(destino)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600, errors="replace")
    except OSError as erro:
        raise FirebirdErro(f"Não consegui rodar o gbak ({gbak}): {erro}") from erro
    if r.returncode != 0 or not Path(destino).exists():
        msg = (r.stderr or r.stdout or "").strip()
        dica = ""
        if "password" in msg.lower() or "user name" in msg.lower():
            dica = "\nDica: informe o usuário/senha do Firebird do Konsist com --usuario e --senha."
        elif "unsupported on-disk structure" in msg.lower() or "ods" in msg.lower():
            dica = "\nDica: o backup é de uma versão mais nova do Firebird. Instale o Firebird 5."
        elif "not a valid" in msg.lower() or "expected backup" in msg.lower():
            dica = "\nDica: o arquivo não parece ser um backup .gbk válido (ou está incompleto)."
        raise FirebirdErro(f"O gbak não conseguiu restaurar o backup:\n{msg[-1500:]}{dica}")
    return gbak


@dataclass
class TabelaBanco:
    nome: str
    colunas: list           # [(nome, tipo)]
    linhas: list = field(default_factory=list)
    total: int = 0


def _valor(v):
    if v is None:
        return ""
    if hasattr(v, "read"):          # BLOB grande
        v = v.read()
    if isinstance(v, (bytes, bytearray)):
        return ""                   # binário (foto, arquivo): não vai para a planilha
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (date, time)):
        return v.isoformat()
    return str(v).strip() if isinstance(v, str) else str(v)


TIPOS_FB = {7: "SMALLINT", 8: "INTEGER", 10: "FLOAT", 12: "DATE", 13: "TIME", 14: "CHAR", 16: "BIGINT",
            27: "DOUBLE", 35: "TIMESTAMP", 37: "VARCHAR", 261: "BLOB", 23: "BOOLEAN"}


def ler_banco(fdb, gbak=None, usuario=USUARIO_PADRAO, senha=SENHA_PADRAO, charset="WIN1252", com_dados=True):
    try:
        from firebird.driver import connect, driver_config
    except ImportError as erro:
        raise FirebirdErro("Falta o pacote firebird-driver (pip install firebird-driver).") from erro
    if gbak:
        lib = _biblioteca_cliente(gbak)
        if lib:
            driver_config.fb_client_library.value = lib
    try:
        con = connect(str(fdb), user=usuario, password=senha, charset=charset)
    except Exception as erro:  # noqa: BLE001 - mensagens do Firebird variam muito
        raise FirebirdErro(f"Não consegui abrir o banco restaurado: {erro}") from erro
    tabelas = []
    try:
        cur = con.cursor()
        cur.execute(
            "SELECT TRIM(r.RDB$RELATION_NAME) FROM RDB$RELATIONS r "
            "WHERE COALESCE(r.RDB$SYSTEM_FLAG, 0) = 0 AND r.RDB$VIEW_BLR IS NULL ORDER BY 1"
        )
        nomes = [n for (n,) in cur.fetchall()]
        for nome in nomes:
            cur.execute(
                "SELECT TRIM(rf.RDB$FIELD_NAME), f.RDB$FIELD_TYPE, f.RDB$FIELD_SUB_TYPE "
                "FROM RDB$RELATION_FIELDS rf JOIN RDB$FIELDS f ON f.RDB$FIELD_NAME = rf.RDB$FIELD_SOURCE "
                "WHERE rf.RDB$RELATION_NAME = ? ORDER BY rf.RDB$FIELD_POSITION", (nome,))
            colunas = []
            for col, tipo, sub in cur.fetchall():
                t = TIPOS_FB.get(tipo, str(tipo))
                if t == "BLOB":
                    t = "BLOB TEXTO" if sub == 1 else "BLOB BINÁRIO"
                colunas.append((col, t))
            ident = '"' + nome.replace('"', '""') + '"'
            cur.execute(f"SELECT COUNT(*) FROM {ident}")
            total = cur.fetchone()[0]
            tab = TabelaBanco(nome, colunas, total=total)
            if com_dados and total:
                cols = ", ".join('"' + c.replace('"', '""') + '"' for c, t in colunas if t != "BLOB BINÁRIO")
                uteis = [c for c, t in colunas if t != "BLOB BINÁRIO"]
                if cols:
                    cur.execute(f"SELECT {cols} FROM {ident}")
                    tab.colunas_dados = uteis
                    for linha in cur:
                        tab.linhas.append([_valor(v) for v in linha])
            else:
                tab.colunas_dados = [c for c, t in colunas if t != "BLOB BINÁRIO"]
            tabelas.append(tab)
        con.commit()
    finally:
        con.close()
    return tabelas


# ---------------------------------------------------------------------------
# Relatório da estrutura (sem dados) e CSVs
# ---------------------------------------------------------------------------
def escrever_estrutura(tabelas, caminho, escolhidas=None):
    escolhidas = escolhidas or {}
    por_tabela = {v: k for k, v in escolhidas.items()}
    with open(caminho, "w", encoding="utf-8") as f:
        f.write("ESTRUTURA DO BANCO (sem dados de pacientes) — pode enviar este arquivo para análise\n\n")
        for t in sorted(tabelas, key=lambda t: -t.total):
            uso = f"  ← usada como {por_tabela[t.nome]}" if t.nome in por_tabela else ""
            f.write(f"{t.nome}  ({t.total} registros){uso}\n")
            for c, tipo in t.colunas:
                f.write(f"    {c}  {tipo}\n")
            f.write("\n")


def escrever_csvs(tabelas, pasta):
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    for t in tabelas:
        if not t.total:
            continue
        with open(pasta / f"{t.nome}.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(t.colunas_dados)
            w.writerows(t.linhas)


# ---------------------------------------------------------------------------
# Quais tabelas importar
# ---------------------------------------------------------------------------
PISTAS_TABELA = {
    "pacientes": ["PACIENTE", "PACIENTES", "CLIENTE", "CLIENTES", "CADPACIENTE", "CAD_PACIENTE", "PAC"],
    "convenios": ["CONVENIO", "CONVENIOS", "PLANO", "PLANOS", "OPERADORA", "CADCONVENIO"],
    "profissionais": ["MEDICO", "MEDICOS", "PROFISSIONAL", "PROFISSIONAIS", "PRESTADOR", "TERAPEUTA", "CADMEDICO"],
    "procedimentos": ["PROCEDIMENTO", "PROCEDIMENTOS", "TABELA_PROCEDIMENTO", "SERVICO", "SERVICOS", "TUSS"],
    "agenda": ["AGENDA", "AGENDAMENTO", "AGENDAMENTOS", "CONSULTA", "CONSULTAS", "MARCACAO"],
    "prontuario": ["EVOLUCAO", "EVOLUCOES", "PRONTUARIO", "PRONTUARIOS", "ATENDIMENTO_EVOLUCAO", "ANOTACAO"],
    "autorizacoes": ["AUTORIZACAO", "AUTORIZACOES", "SENHA", "SENHAS"],
    "guias": ["GUIA", "GUIAS", "FATURAMENTO", "GUIA_ITEM", "GUIAS_ITENS"],
}
IGNORAR = ["LOG", "HIST", "AUDIT", "TEMP", "TMP", "BKP", "BACKUP", "CONFIG", "PARAM", "USUARIO", "PERMISS",
           "FOTO", "IMAGEM", "CIDADE", "ESTADO", "BAIRRO", "CEP", "PAIS"]


def escolher_tabelas(tabelas, forcadas=None):
    """
    Devolve {tipo: nome_da_tabela}. Escolhe pelo nome e, entre várias candidatas,
    a que tem mais colunas reconhecidas (e mais registros).
    """
    from .. import importacao
    forcadas = forcadas or {}
    escolhidas = dict(forcadas)
    por_nome = {t.nome: t for t in tabelas}
    for tipo, pistas in PISTAS_TABELA.items():
        if tipo in escolhidas:
            continue
        candidatas = []
        for t in tabelas:
            if not t.total or t.nome in escolhidas.values():
                continue
            n = t.nome.upper()
            if any(i in n for i in IGNORAR):
                continue
            if any(n == p or n.startswith(p) or n.endswith(p) or f"_{p}" in n for p in pistas):
                mapa, _ = importacao.mapear_colunas(t.colunas_dados, tipo)
                candidatas.append((len(mapa) + (5 if n in pistas else 0), t.total, t.nome))
        if candidatas:
            escolhidas[tipo] = max(candidatas)[2]
    for tipo, nome in list(escolhidas.items()):
        if nome not in por_nome:
            raise FirebirdErro(f"A tabela '{nome}' não existe no banco.")
    return escolhidas


def converter(arquivo, pasta_saida=None, gbak=None, usuario=USUARIO_PADRAO, senha=SENHA_PADRAO,
              charset="WIN1252", forcadas=None, gravar_csv=True):
    """
    Restaura (se for .gbk/.fbk), lê o banco e devolve (tabelas, escolhidas, pasta_saida).
    Na pasta de saída ficam: estrutura.txt e tabelas/*.csv.
    """
    arquivo = Path(arquivo)
    pasta_saida = Path(pasta_saida) if pasta_saida else None
    temp = None
    try:
        if arquivo.suffix.lower() in (".gbk", ".fbk"):
            temp = tempfile.mkdtemp(prefix="restaura_")
            fdb = Path(temp) / "restaurado.fdb"
            gbak = restaurar(arquivo, fdb, gbak=gbak, usuario=usuario, senha=senha)
        else:
            fdb = arquivo
            try:
                gbak = localizar_gbak(gbak)
            except FirebirdErro:
                gbak = None
        tabelas = ler_banco(fdb, gbak=gbak, usuario=usuario, senha=senha, charset=charset)
    finally:
        if temp:
            shutil.rmtree(temp, ignore_errors=True)
    escolhidas = escolher_tabelas(tabelas, forcadas)
    if pasta_saida:
        pasta_saida.mkdir(parents=True, exist_ok=True)
        escrever_estrutura(tabelas, pasta_saida / "estrutura.txt", escolhidas)
        if gravar_csv:
            escrever_csvs(tabelas, pasta_saida / "tabelas")
    return tabelas, escolhidas, pasta_saida


def para_pacote(tabelas, escolhidas, pacote=None, nome_arquivo="backup"):
    """Coloca as tabelas escolhidas num Pacote do importador, com o tipo já definido."""
    from .. import importacao
    pacote = pacote or importacao.Pacote()
    por_nome = {t.nome: t for t in tabelas}
    for tipo, nome in escolhidas.items():
        t = por_nome[nome]
        tab = importacao.Tabela(f"{nome_arquivo} › {nome}", list(t.colunas_dados), t.linhas, tipo=tipo)
        pacote.tabelas.append(tab)
    ignoradas = sorted(t.nome for t in tabelas if t.total and t.nome not in escolhidas.values())
    if ignoradas:
        pacote.avisos.append(
            f"{len(ignoradas)} outra(s) tabela(s) do banco não foram usadas: {', '.join(ignoradas[:40])}"
            + (" …" if len(ignoradas) > 40 else "")
            + ". Se alguma tiver dados importantes, indique o tipo dela (veja estrutura.txt)."
        )
    return pacote


def disponivel():
    try:
        localizar_gbak()
        return True
    except FirebirdErro:
        return False

