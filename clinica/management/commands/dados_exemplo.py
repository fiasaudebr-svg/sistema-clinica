"""
Cria grupos de acesso, usuários de teste e alguns cadastros para experimentar.
Uso:  python manage.py dados_exemplo
NÃO rode em produção com estas senhas.
"""
from datetime import time

from django.contrib.auth.models import Group, Permission, User
from django.core.management.base import BaseCommand

from clinica.models import (
    Convenio, Especialidade, HorarioAtendimento, Procedimento, Profissional, ValorConvenio,
)


class Command(BaseCommand):
    help = "Cria dados de exemplo para testar o sistema"

    def handle(self, *args, **opts):
        recepcao, _ = Group.objects.get_or_create(name="Recepção")
        profissional_g, _ = Group.objects.get_or_create(name="Profissional")
        faturamento, _ = Group.objects.get_or_create(name="Faturamento")

        # Recepção pode usar o admin para marcar pacientes e editar cadastros
        recepcao.permissions.set(Permission.objects.filter(
            content_type__app_label="clinica",
            codename__in=[
                "view_paciente", "add_paciente", "change_paciente",
                "view_documentopaciente", "add_documentopaciente",
                "view_agendamento", "add_agendamento", "change_agendamento",
                "view_profissional", "view_procedimento", "view_convenio",
            ],
        ))
        faturamento.permissions.set(Permission.objects.filter(
            content_type__app_label="clinica",
            codename__in=[
                "view_guia", "change_guia", "view_itemguia", "add_itemguia", "change_itemguia",
                "delete_itemguia", "view_procedimento", "view_lote",
            ],
        ))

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

        self.stdout.write(self.style.SUCCESS(
            "Pronto. Usuários (senha clinica123): admin, recepcao, faturamento, ana.fisio, bruno.psi"
        ))
