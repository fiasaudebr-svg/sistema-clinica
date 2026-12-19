"""
Manda pelo WhatsApp o lembrete de confirmação para quem tem atendimento
nas próximas horas (padrão: 24h) e ainda não confirmou.

Uso:
    python manage.py enviar_lembretes              # envia uma vez (agende para rodar a cada 15-30 min)
    python manage.py enviar_lembretes --simular    # só mostra quem receberia
    python manage.py enviar_lembretes --repetir 15 # fica rodando e envia a cada 15 minutos

Sem WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID e WHATSAPP_TEMPLATE no .env,
roda sempre em modo simulação (não envia nada).
"""
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from clinica import servicos


class Command(BaseCommand):
    help = "Envia lembretes de confirmação pelo WhatsApp (API oficial do WhatsApp Business)"

    def add_arguments(self, parser):
        parser.add_argument("--simular", action="store_true", help="Não envia, só lista.")
        parser.add_argument("--repetir", type=int, default=0, metavar="MINUTOS",
                            help="Repete a cada N minutos até ser interrompido (Ctrl+C).")

    def handle(self, *args, **opts):
        if not servicos.whatsapp_configurado() and not opts["simular"]:
            self.stdout.write(self.style.WARNING(
                "WhatsApp não configurado no .env: rodando em modo simulação (nada será enviado)."
            ))
        while True:
            self._rodar(opts["simular"] or None)
            if not opts["repetir"]:
                break
            time.sleep(opts["repetir"] * 60)

    def _rodar(self, simular):
        enviados, falhas, simulados = servicos.enviar_lembretes(simular=simular)
        agora = timezone.localtime().strftime("%d/%m %H:%M")
        for ag in simulados:
            self.stdout.write(f"[simulação] {ag} → {servicos.telefone_internacional(ag.paciente.telefone)}")
        for ag, erro in falhas:
            self.stdout.write(self.style.ERROR(f"[falha] {ag}: {erro}"))
        self.stdout.write(self.style.SUCCESS(
            f"{agora}: {len(enviados)} enviado(s), {len(falhas)} falha(s), {len(simulados)} simulado(s)."
        ))
