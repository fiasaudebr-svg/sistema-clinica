"""
Roda todas as automações da clínica:
  lembretes de consulta, mensagem depois de falta, aviso de autorização acabando,
  pesquisa de satisfação, aniversário, reativação de pacientes sumidos,
  relatório mensal por e-mail, leitura de documentos com IA e notas fiscais.

Uso:
    python manage.py rotinas              # roda uma vez (agende a cada 15 min)
    python manage.py rotinas --repetir 15 # fica rodando e repete a cada 15 minutos
    python manage.py rotinas --so solicitacoes --repetir 10  # só as guias de autorização

Tudo o que precisa de conta externa (WhatsApp, Asaas, IA, e-mail) fica desligado
ou em modo "simulado" até ser configurado no .env.
"""
import logging
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from clinica import automacoes


class Command(BaseCommand):
    help = "Roda as automações (lembretes, avisos, pesquisas, relatórios, IA, notas fiscais)"

    def add_arguments(self, parser):
        parser.add_argument("--repetir", type=int, default=0, metavar="MINUTOS",
                            help="Repete a cada N minutos até ser interrompido (Ctrl+C).")
        parser.add_argument("--so", nargs="+", metavar="ROTINA", default=None,
                            help="Roda só estas rotinas (ex.: --so solicitacoes).")

    def handle(self, *args, **opts):
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        while True:
            resultado = automacoes.rodar_rotinas(somente=opts["so"])
            agora = timezone.localtime().strftime("%d/%m %H:%M")
            resumo = ", ".join(f"{k} {v}" for k, v in resultado.items())
            self.stdout.write(f"{agora}: {resumo}")
            if not opts["repetir"]:
                break
            time.sleep(opts["repetir"] * 60)
