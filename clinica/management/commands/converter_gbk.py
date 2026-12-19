"""
Lê o backup do Konsist (arquivo .gbk do Firebird) e traz os dados para o sistema.

Uso (no computador que tem o Firebird — normalmente o mesmo do Konsist):
    python manage.py converter_gbk C:\\Backup\\konsist.gbk                 # converte e SIMULA
    python manage.py converter_gbk C:\\Backup\\konsist.gbk --confirmar     # grava

Opções:
    --saida PASTA          onde salvar estrutura.txt e as tabelas em CSV (padrão: konsist_convertido)
    --tabela tipo=TABELA   escolhe a tabela de um tipo (ex.: --tabela pacientes=CAD_PACIENTE)
                           tipos: pacientes, convenios, profissionais, procedimentos, agenda,
                                  prontuario, autorizacoes, guias
    --usuario/--senha      login do Firebird (padrão SYSDBA / masterkey)
    --gbak CAMINHO         caminho do gbak.exe, se não for achado sozinho
    --charset              codificação do banco (padrão WIN1252)

O arquivo estrutura.txt tem só nomes de tabelas e colunas (nenhum dado de paciente):
é ele que você pode enviar para ajustar a leitura, se algo não for reconhecido.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from clinica import importacao
from clinica.integracoes import firebird


class Command(BaseCommand):
    help = "Converte o backup .gbk do Konsist (Firebird) e importa. Sem --confirmar, só simula."

    def add_arguments(self, parser):
        parser.add_argument("arquivo", help="Backup .gbk/.fbk ou banco .fdb")
        parser.add_argument("--saida", default="konsist_convertido")
        parser.add_argument("--tabela", action="append", default=[], metavar="TIPO=TABELA")
        parser.add_argument("--usuario", default=firebird.USUARIO_PADRAO)
        parser.add_argument("--senha", default=firebird.SENHA_PADRAO)
        parser.add_argument("--gbak")
        parser.add_argument("--charset", default="WIN1252")
        parser.add_argument("--sem-csv", action="store_true", help="Não grava as tabelas em CSV.")
        parser.add_argument("--confirmar", action="store_true", help="Grava de verdade (sem isso, só simula).")

    def handle(self, *args, **o):
        arquivo = Path(o["arquivo"])
        if not arquivo.is_file():
            raise CommandError(f"Não achei o arquivo {arquivo}")
        forcadas = {}
        for item in o["tabela"]:
            tipo, _, nome = item.partition("=")
            if tipo not in importacao.COLUNAS or not nome:
                raise CommandError(f"--tabela {item}: use tipo=TABELA, tipos: {', '.join(importacao.COLUNAS)}")
            forcadas[tipo] = nome.strip().upper()
        self.stdout.write("Restaurando e lendo o backup (pode demorar alguns minutos)...")
        try:
            tabelas, escolhidas, saida = firebird.converter(
                arquivo, o["saida"], gbak=o["gbak"], usuario=o["usuario"], senha=o["senha"],
                charset=o["charset"], forcadas=forcadas, gravar_csv=not o["sem_csv"],
            )
        except firebird.FirebirdErro as erro:
            raise CommandError(str(erro))
        total = sum(t.total for t in tabelas)
        self.stdout.write(f"{len(tabelas)} tabelas, {total} registros. Estrutura em {saida / 'estrutura.txt'}")
        if not o["sem_csv"]:
            self.stdout.write(f"Tabelas em CSV (com dados — guarde com cuidado): {saida / 'tabelas'}")
        self.stdout.write("Tabelas escolhidas: " + (", ".join(f"{k} ← {v}" for k, v in escolhidas.items()) or "nenhuma"))
        if not escolhidas:
            self.stdout.write(self.style.WARNING(
                "Nenhuma tabela reconhecida. Abra estrutura.txt e indique com --tabela tipo=TABELA."))
            return
        pacote = firebird.para_pacote(tabelas, escolhidas, nome_arquivo=arquivo.name)
        rel = importacao.importar(pacote, simular=not o["confirmar"])
        self.stdout.write("\n" + rel.texto())
        if o["confirmar"]:
            self.stdout.write(self.style.SUCCESS("\nDados gravados."))
        else:
            self.stdout.write(self.style.WARNING("\nNada foi gravado. Se estiver certo, rode de novo com --confirmar."))
