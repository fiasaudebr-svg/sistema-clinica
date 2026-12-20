"""
Cria (ou atualiza) os grupos de acesso: Recepção, Profissional, Faturamento e Gestão.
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
        "view_solicitacaoautorizacao", "add_solicitacaoautorizacao", "change_solicitacaoautorizacao",
        "view_cobranca", "view_envioautomatico", "view_pesquisasatisfacao",
    ],
    "Faturamento": [
        "view_guia", "change_guia", "view_itemguia", "add_itemguia", "change_itemguia",
        "delete_itemguia", "view_procedimento", "view_lote", "view_paciente",
        "view_autorizacao", "add_autorizacao", "change_autorizacao",
        "view_convenio", "view_especialidade",
        "view_recursoglosa", "view_solicitacaoautorizacao", "view_cobranca",
    ],
    # O profissional pode criar e ajustar os próprios modelos de evolução
    "Profissional": ["view_modeloevolucao", "add_modeloevolucao", "change_modeloevolucao"],
    # Gestão só enxerga o painel de indicadores (/gestao/); não altera nada
    "Gestão": [],
}


def configurar():
    grupos = {}
    for nome, codigos in PERMISSOES.items():
        grupo, _ = Group.objects.get_or_create(name=nome)
        grupo.permissions.set(Permission.objects.filter(
            content_type__app_label="clinica", codename__in=codigos,
        ))
        grupos[nome] = grupo
    criar_modelos_padrao()
    return grupos


MODELOS_PADRAO = [
    ("Sessão de fisioterapia", "Fisioterapia",
     "Queixa: ___\nDor (0-10): ___\nConduta: ___\nResposta ao tratamento: ___\nOrientações: ___"),
    ("Sessão de fonoaudiologia", "Fonoaudiologia",
     "Objetivo da sessão: ___\nAtividades: ___\nDesempenho: ___\nOrientações à família: ___"),
    ("Sessão de psicologia", "Psicologia",
     "Demanda trazida: ___\nIntervenções: ___\nObservações: ___\nPlano para próxima sessão: ___"),
    ("Sessão de terapia ocupacional", "Terapia Ocupacional",
     "Objetivo: ___\nAtividades realizadas: ___\nDesempenho/autonomia: ___\nOrientações: ___"),
    ("Evolução livre (SOAP)", None,
     "S (subjetivo): ___\nO (objetivo): ___\nA (avaliação): ___\nP (plano): ___"),
]


def criar_modelos_padrao():
    """Cria os modelos de evolução de exemplo que ainda não existem (não mexe nos editados)."""
    from clinica.models import Especialidade, ModeloEvolucao
    for nome, especialidade, texto in MODELOS_PADRAO:
        if ModeloEvolucao.objects.filter(nome=nome).exists():
            continue
        esp = None
        if especialidade:
            esp = Especialidade.objects.filter(nome__iexact=especialidade).first()
            if esp is None:
                continue
        ModeloEvolucao.objects.create(nome=nome, especialidade=esp, texto=texto)


class Command(BaseCommand):
    help = "Cria os grupos de acesso (Recepção, Profissional, Faturamento) com as permissões certas"

    def handle(self, *args, **opts):
        configurar()
        self.stdout.write(self.style.SUCCESS("Grupos Recepção, Profissional e Faturamento prontos."))
