"""
Cria (ou atualiza) os grupos de acesso: Recepção, Profissional e Faturamento.
Seguro para rodar em produção: não cria usuários nem senhas.
Uso:  python manage.py configurar_grupos
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

PERMISSOES = {
    # Recepção usa o /admin/ para marcar pacientes, editar cadastros e autorizações
    "Recepção": [
        "view_paciente", "add_paciente", "change_paciente",
        "view_documentopaciente", "add_documentopaciente",
        "view_agendamento", "add_agendamento", "change_agendamento",
        "view_profissional", "view_procedimento", "view_convenio", "view_especialidade",
        "view_autorizacao", "add_autorizacao", "change_autorizacao",
        "view_listaespera", "add_listaespera", "change_listaespera",
    ],
    "Faturamento": [
        "view_guia", "change_guia", "view_itemguia", "add_itemguia", "change_itemguia",
        "delete_itemguia", "view_procedimento", "view_lote", "view_paciente",
        "view_autorizacao", "add_autorizacao", "change_autorizacao",
        "view_convenio", "view_especialidade",
    ],
    "Profissional": [],
}


def configurar():
    grupos = {}
    for nome, codigos in PERMISSOES.items():
        grupo, _ = Group.objects.get_or_create(name=nome)
        grupo.permissions.set(Permission.objects.filter(
            content_type__app_label="clinica", codename__in=codigos,
        ))
        grupos[nome] = grupo
    return grupos


class Command(BaseCommand):
    help = "Cria os grupos de acesso (Recepção, Profissional, Faturamento) com as permissões certas"

    def handle(self, *args, **opts):
        configurar()
        self.stdout.write(self.style.SUCCESS("Grupos Recepção, Profissional e Faturamento prontos."))
