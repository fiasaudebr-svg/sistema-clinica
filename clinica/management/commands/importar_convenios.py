"""
Cadastra os convênios atendidos a partir da planilha de orientações de autorização
(ou do JSON já convertido, sem nenhuma senha: clinica/dados/convenios_vivace.json).

    python manage.py importar_convenios ORIENTACOES.xlsx                 # só mostra o que vai ser feito
    python manage.py importar_convenios ORIENTACOES.xlsx --aplicar       # grava no banco
    python manage.py importar_convenios ORIENTACOES.xlsx --salvar-json clinica/dados/convenios_vivace.json

A coluna "ORIENTAÇÕES PARA AUTORIZAÇÃO" e a aba FATURAMENTO (logins e senhas dos portais)
nunca são lidas.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from clinica import convenios_planilha

PADRAO = Path(__file__).resolve().parents[2] / "dados" / "convenios_vivace.json"


class Command(BaseCommand):
    help = "Cadastra os convênios atendidos, por especialidade, e as regras de autorização"

    def add_arguments(self, parser):
        parser.add_argument("arquivo", nargs="?", default=str(PADRAO), help=".xlsx ou .json")
        parser.add_argument("--aplicar", action="store_true", help="Grava no banco (sem isso só mostra)")
        parser.add_argument("--salvar-json", help="Salva os dados convertidos neste arquivo JSON")

    def handle(self, arquivo, aplicar, salvar_json, **opcoes):
        caminho = Path(arquivo)
        if not caminho.exists():
            raise CommandError(f"Arquivo não encontrado: {caminho}")
        if caminho.suffix.lower() == ".json":
            dados, avisos = convenios_planilha.ler_json(caminho), []
        else:
            dados, avisos = convenios_planilha.ler_planilha(caminho)
        self.stdout.write(convenios_planilha.relatorio(dados, avisos))
        if salvar_json:
            convenios_planilha.salvar_json(dados, salvar_json)
            self.stdout.write(f"Dados salvos em {salvar_json}")
        if not aplicar:
            self.stdout.write(self.style.WARNING("Nada foi gravado. Use --aplicar para cadastrar."))
            return
        resumo = convenios_planilha.aplicar(dados)
        self.stdout.write(self.style.SUCCESS(
            f"Convênios criados: {resumo['criados']}, atualizados: {resumo['atualizados']}, "
            f"orientações: {resumo['orientacoes']}."
        ))
        if resumo["descartados"]:
            self.stdout.write("Convênios descartados: " + ", ".join(resumo["descartados"]))
        for linha in resumo["conselhos"]:
            self.stdout.write(f"Nº do conselho preenchido: {linha}")
