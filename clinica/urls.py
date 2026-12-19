from django.urls import path

from . import views

urlpatterns = [
    path("", views.inicio, name="inicio"),

    # Paciente (público)
    path("agendar/", views.agendar_escolher_profissional, name="agendar"),
    path("agendar/<int:profissional_id>/", views.agendar_escolher_horario, name="agendar_horario"),
    path("agendar/<int:profissional_id>/espera/", views.entrar_lista_espera, name="entrar_lista_espera"),
    path("agendar/<int:profissional_id>/<str:horario>/", views.agendar_dados, name="agendar_dados"),
    path("agendado/<str:token>/", views.agendamento_pronto, name="agendamento_pronto"),
    path("c/<str:token>/", views.confirmar_pelo_paciente, name="confirmar_paciente"),

    # Recepção
    path("recepcao/", views.agenda_dia, name="agenda_dia"),
    path("recepcao/<int:pk>/acao/", views.agenda_acao, name="agenda_acao"),
    path("recepcao/espera/", views.lista_espera, name="lista_espera"),
    path("autorizacoes/", views.autorizacoes, name="autorizacoes"),
    path("relatorios/", views.relatorios, name="relatorios"),
    path("pacientes/<int:pk>/", views.ficha_paciente, name="ficha_paciente"),
    path("documentos/<int:pk>/", views.baixar_documento, name="baixar_documento"),

    # Profissional
    path("atendimentos/", views.meus_atendimentos, name="meus_atendimentos"),
    path("atendimentos/<int:pk>/evoluir/", views.evoluir, name="evoluir"),

    # Faturamento
    path("faturamento/", views.faturamento, name="faturamento"),
    path("faturamento/guia/<int:pk>/", views.editar_guia, name="editar_guia"),
    path("faturamento/lote/novo/", views.gerar_lote, name="gerar_lote"),
    path("faturamento/lote/<int:pk>/", views.ver_lote, name="ver_lote"),
    path("faturamento/lote/<int:pk>/xml/", views.baixar_xml, name="baixar_xml"),
]
