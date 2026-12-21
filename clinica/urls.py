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
    path("pesquisa/<str:token>/", views.pesquisa, name="pesquisa"),

    # Webhooks (WhatsApp e Asaas chamam estes endereços)
    path("webhooks/whatsapp/", views.webhook_whatsapp, name="webhook_whatsapp"),
    path("simulador-whatsapp/", views.simulador_whatsapp, name="simulador_whatsapp"),
    path("webhooks/asaas/", views.webhook_asaas, name="webhook_asaas"),

    # Recepção
    path("recepcao/", views.agenda_dia, name="agenda_dia"),
    path("recepcao/<int:pk>/acao/", views.agenda_acao, name="agenda_acao"),
    path("recepcao/espera/", views.lista_espera, name="lista_espera"),
    path("recepcao/marcar/", views.marcar_consulta, name="marcar_consulta"),
    path("pacientes/cpf/", views.paciente_por_cpf, name="paciente_por_cpf"),
    path("autorizacoes/", views.autorizacoes, name="autorizacoes"),
    path("relatorios/", views.relatorios, name="relatorios"),
    path("gestao/", views.painel_gestao, name="painel_gestao"),
    path("buscar/", views.buscar, name="buscar"),
    path("pacientes/<int:pk>/", views.ficha_paciente, name="ficha_paciente"),
    path("documentos/<int:pk>/", views.baixar_documento, name="baixar_documento"),
    path("documentos/<int:pk>/ia/", views.documento_ia, name="documento_ia"),
    path("recepcao/<int:pk>/cobrar/", views.cobrar, name="cobrar"),
    path("cobrancas/", views.cobrancas, name="cobrancas"),
    path("cobrancas/<int:pk>/", views.ver_cobranca, name="ver_cobranca"),
    path("mensagens/", views.mensagens, name="mensagens"),
    path("painel/", views.painel, name="painel"),
    path("painel/dados/", views.painel_dados, name="painel_dados"),
    path("solicitacoes/", views.solicitacoes, name="solicitacoes"),
    path("solicitacoes/nova/", views.nova_solicitacao, name="nova_solicitacao"),
    path("solicitacoes/<int:pk>/", views.ver_solicitacao, name="ver_solicitacao"),

    # Profissional
    path("atendimentos/", views.meus_atendimentos, name="meus_atendimentos"),
    path("atendimentos/<int:pk>/evoluir/", views.evoluir, name="evoluir"),
    path("atendimentos/retroativa/", views.evolucao_retroativa, name="evolucao_retroativa"),
    path("atendimentos/<int:pk>/chamar/", views.chamar_paciente, name="chamar_paciente"),
    path("atendimentos/<int:pk>/organizar/", views.organizar_evolucao, name="organizar_evolucao"),
    path("evolucoes/<int:pk>/assinatura.<str:formato>", views.baixar_assinatura, name="baixar_assinatura"),

    # Faturamento
    path("faturamento/", views.faturamento, name="faturamento"),
    path("faturamento/guia/<int:pk>/", views.editar_guia, name="editar_guia"),
    path("faturamento/lote/novo/", views.gerar_lote, name="gerar_lote"),
    path("faturamento/lote/<int:pk>/", views.ver_lote, name="ver_lote"),
    path("faturamento/lote/<int:pk>/xml/", views.baixar_xml, name="baixar_xml"),
    path("faturamento/glosas/", views.glosas, name="glosas"),

    # Trazer dados do sistema anterior (administrador)
    path("importar/", views.importar_dados, name="importar_dados"),
    path("importar/bloqueios/", views.bloquear_horarios, name="bloquear_horarios"),
    path("importar/modelo/<str:tipo>.csv", views.modelo_planilha, name="modelo_planilha"),
    path("faturamento/recurso/<int:pk>/", views.ver_recurso, name="ver_recurso"),
]
