"""
Bloqueia os horários que já têm paciente marcado no Konsist, a partir da planilha
"atendimentos agendados" exportada de lá (precisa ter a hora de cada atendimento).

    python manage.py bloquear_horarios AGENDADOS.xlsx              # só mostra o que vai ser feito
    python manage.py bloquear_horarios AGENDADOS.xlsx --aplicar    # grava os bloqueios
    python manage.py bloquear_horarios --desfazer                  # apaga os bloqueios criados por aqui

Não cadastra pacientes nem agendamentos: só impede novas marcações nesses horários.
Rodar de novo com a mesma planilha não duplica nada.
"""
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from clinica import bloqueios_planilha


class Command(BaseCommand):
    help = "Bloqueia na agenda os horários já marcados no Konsist (planilha de agendados)"

    def add_arguments(self, parser):
        parser.add_argument("arquivo", nargs="?", help="Planilha .xlsx exportada do Konsist")
        parser.add_argument("--aplicar", action="store_true", help="Grava no banco (sem isso só mostra)")
        parser.add_argument("--desfazer", action="store_true", help="Apaga os bloqueios criados por este comando")

    def handle(self, arquivo, aplicar, desfazer, **opcoes):
        if desfazer:
            n = bloqueios_planilha.desfazer()
            self.stdout.write(self.style.SUCCESS(f"Bloqueios apagados: {n}."))
            return
        if not arquivo:
            raise CommandError("Informe a planilha.")
        caminho = Path(arquivo)
        if not caminho.exists():
            raise CommandError(f"Arquivo não encontrado: {caminho}")
        try:
            itens = bloqueios_planilha.ler_planilha(caminho)
        except ValueError as erro:
            raise CommandError(str(erro))

        bloqueios, avisos = bloqueios_planilha.planejar(itens)
        dias = Counter(timezone.localtime(b.inicio).date() for b in bloqueios)
        self.stdout.write(f"Linhas lidas: {len(itens)}  ->  horários a bloquear: {len(bloqueios)} "
                          f"em {len({b.profissional_id for b in bloqueios})} agenda(s)")
        for dia, n in sorted(dias.items()):
            self.stdout.write(f"  {dia:%d/%m/%Y}: {n}")
        for aviso in avisos:
            self.stdout.write(self.style.WARNING(f"  ! {aviso}"))
        if not aplicar:
            self.stdout.write(self.style.WARNING("Nada foi gravado. Use --aplicar para bloquear."))
            return
        criados = bloqueios_planilha.aplicar(bloqueios)
        self.stdout.write(self.style.SUCCESS(
            f"Bloqueios criados: {criados} (já existiam: {len(bloqueios) - criados})."
        ))
