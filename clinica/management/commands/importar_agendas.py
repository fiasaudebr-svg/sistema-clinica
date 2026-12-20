"""
Cadastra as agendas da clínica a partir da planilha AGENDAS.xlsx (ou do JSON já convertido).

    python manage.py importar_agendas AGENDAS.xlsx              # só mostra o que vai ser feito
    python manage.py importar_agendas AGENDAS.xlsx --aplicar    # grava no banco
    python manage.py importar_agendas AGENDAS.xlsx --salvar-json clinica/dados/agendas_vivace.json

Sem arquivo, usa clinica/dados/agendas_vivace.json (a planilha da clínica já convertida).
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from clinica import agendas_planilha

PADRAO = Path(__file__).resolve().parents[2] / "dados" / "agendas_vivace.json"


class Command(BaseCommand):
    help = "Cadastra profissionais, unidades e horários a partir da planilha de agendas"

    def add_arguments(self, parser):
        parser.add_argument("arquivo", nargs="?", default=str(PADRAO), help=".xlsx ou .json")
        parser.add_argument("--aplicar", action="store_true", help="Grava no banco (sem isso só mostra)")
        parser.add_argument("--salvar-json", help="Salva o plano convertido neste arquivo JSON")

    def handle(self, arquivo, aplicar, salvar_json, **opcoes):
        caminho = Path(arquivo)
        if not caminho.exists():
            raise CommandError(f"Arquivo não encontrado: {caminho}")
        if caminho.suffix.lower() == ".json":
            plano, avisos = agendas_planilha.ler_json(caminho), []
        else:
            try:
                plano, avisos = agendas_planilha.plano_da_planilha(caminho)
            except ValueError as erro:
                raise CommandError(str(erro))
        self.stdout.write(agendas_planilha.relatorio(plano, avisos))
        if salvar_json:
            agendas_planilha.salvar_json(plano, salvar_json)
            self.stdout.write(f"Plano salvo em {salvar_json}")
        if not aplicar:
            self.stdout.write(self.style.WARNING("Nada foi gravado. Use --aplicar para cadastrar."))
            return
        resumo = agendas_planilha.aplicar(plano)
        self.stdout.write(self.style.SUCCESS(
            f"Agendas criadas: {resumo['criadas']}, atualizadas: {resumo['atualizadas']}, "
            f"faixas de horário: {resumo['horarios']}, unidades novas: {resumo['unidades_criadas']}, "
            f"especialidades novas: {resumo['especialidades_criadas']}."
        ))
