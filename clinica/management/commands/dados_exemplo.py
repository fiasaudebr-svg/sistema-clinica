"""
Cria grupos de acesso, usuários de teste e alguns cadastros para experimentar.
Uso:  python manage.py dados_exemplo
NÃO rode em produção com estas senhas.
"""
from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from clinica.models import (
    Agendamento, Autorizacao, Convenio, Especialidade, HorarioAtendimento, ListaEspera, Paciente,
    Procedimento, Profissional, ValorConvenio,
)

from .configurar_grupos import configurar, criar_modelos_padrao


class Command(BaseCommand):
    help = "Cria dados de exemplo para testar o sistema"

    def add_arguments(self, parser):
        parser.add_argument(
            "--demonstracao", action="store_true",
            help="Cria também pacientes, agendamentos, autorizações e lista de espera fictícios.",
        )

    def handle(self, *args, **opts):
        grupos = configurar()
        recepcao, profissional_g, faturamento = (
            grupos["Recepção"], grupos["Profissional"], grupos["Faturamento"],
        )

        def usuario(nome, grupo, staff=False):
            u, criado = User.objects.get_or_create(username=nome, defaults={"is_staff": staff})
            if criado:
                u.set_password("clinica123")
                u.save()
            u.groups.add(grupo)
            return u

        usuario("recepcao", recepcao, staff=True)
        usuario("faturamento", faturamento, staff=True)
        u_fisio = usuario("ana.fisio", profissional_g)
        u_psi = usuario("bruno.psi", profissional_g)
        if not User.objects.filter(username="admin").exists():
            User.objects.create_superuser("admin", "", "clinica123")

        fisio, _ = Especialidade.objects.get_or_create(nome="Fisioterapia")
        psico, _ = Especialidade.objects.get_or_create(nome="Psicologia")
        criar_modelos_padrao()

        conv, _ = Convenio.objects.get_or_create(
            nome="Convênio Exemplo",
            defaults={"registro_ans": "000000", "codigo_prestador": "12345", "versao_tiss": "4.01.00"},
        )

        ana, _ = Profissional.objects.get_or_create(
            nome="Ana Souza", defaults=dict(
                usuario=u_fisio, especialidade=fisio, conselho="CREFITO",
                numero_conselho="12345-F", uf_conselho="DF", cbo="223605"),
        )
        bruno, _ = Profissional.objects.get_or_create(
            nome="Bruno Lima", defaults=dict(
                usuario=u_psi, especialidade=psico, conselho="CRP",
                numero_conselho="01/12345", uf_conselho="DF", cbo="251510"),
        )
        for prof, duracao in [(ana, 40), (bruno, 50)]:
            if not prof.horarios.exists():
                for dia in range(0, 5):
                    HorarioAtendimento.objects.create(profissional=prof, dia_semana=dia,
                                                      inicio=time(8), fim=time(12), duracao_minutos=duracao)
                    HorarioAtendimento.objects.create(profissional=prof, dia_semana=dia,
                                                      inicio=time(14), fim=time(18), duracao_minutos=duracao)

        # Códigos ilustrativos: substitua pelos códigos TUSS que a clínica usa de fato.
        p1, _ = Procedimento.objects.get_or_create(
            codigo="00000001", defaults=dict(descricao="Sessão de fisioterapia (exemplo)",
                                             especialidade=fisio, valor_particular=150))
        p2, _ = Procedimento.objects.get_or_create(
            codigo="00000002", defaults=dict(descricao="Sessão de psicoterapia (exemplo)",
                                             especialidade=psico, valor_particular=200))
        ValorConvenio.objects.get_or_create(procedimento=p1, convenio=conv, defaults={"valor": 60})
        ValorConvenio.objects.get_or_create(procedimento=p2, convenio=conv, defaults={"valor": 80})

        if opts["demonstracao"]:
            self._demonstracao(conv, ana, bruno, p1, p2, fisio)

        self.stdout.write(self.style.SUCCESS(
            "Pronto. Usuários (senha clinica123): admin, recepcao, faturamento, ana.fisio, bruno.psi"
        ))

    def _demonstracao(self, conv, ana, bruno, p1, p2, fisio):
        """Pacientes e agenda fictícios para ver o sistema funcionando (CPFs de teste válidos)."""
        if Agendamento.objects.exists():
            return  # já tem agenda: não mistura dados fictícios com dados reais

        def paciente(nome, cpf, nasc, tel, convenio=None, carteirinha=""):
            p, _ = Paciente.objects.get_or_create(cpf=cpf, defaults=dict(
                nome=nome, data_nascimento=nasc, telefone=tel, convenio=convenio,
                numero_carteirinha=carteirinha, consentimento_lgpd_em=timezone.now()))
            return p

        pacientes = [
            paciente("Maria Exemplo", "52998224725", date(1985, 3, 10), "61999990001", conv, "1001"),
            paciente("João Exemplo", "11144477735", date(1979, 7, 22), "61999990002", conv, "1002"),
            paciente("Carla Exemplo", "39053344705", date(1992, 11, 5), "61999990003"),
        ]
        Autorizacao.objects.create(paciente=pacientes[0], convenio=conv, especialidade=fisio,
                                   senha="SENHA123", numero_guia_operadora="900001",
                                   sessoes_autorizadas=10, validade=timezone.localdate() + timedelta(days=45))
        Autorizacao.objects.create(paciente=pacientes[1], convenio=conv, especialidade=fisio,
                                   senha="SENHA456", sessoes_autorizadas=2,
                                   validade=timezone.localdate() + timedelta(days=4))
        ListaEspera.objects.create(nome="Pedro Espera", telefone="61999990009", especialidade=fisio,
                                   profissional=ana, periodo="manha", consentimento_lgpd_em=timezone.now())

        # Agenda nos próximos 5 dias úteis (a partir de hoje)
        tz = timezone.get_current_timezone()
        dia, criados = timezone.localdate(), 0
        while criados < 5:
            if dia.weekday() < 5:
                for i, (prof, hora, pac, proc) in enumerate([
                    (ana, time(8, 0), pacientes[0], p1),
                    (ana, time(8, 40), pacientes[1], p1),
                    (bruno, time(14, 0), pacientes[2], p2),
                ]):
                    inicio = timezone.make_aware(datetime.combine(dia, hora), tz)
                    duracao = 40 if prof == ana else 50
                    Agendamento.objects.create(
                        paciente=pac, profissional=prof, procedimento=proc, convenio=pac.convenio,
                        inicio=inicio, fim=inicio + timedelta(minutes=duracao),
                        origem="online" if i == 2 else "recepcao",
                        status=Agendamento.CONFIRMADO if i == 0 else Agendamento.AGENDADO,
                    )
                criados += 1
            dia += timedelta(days=1)
