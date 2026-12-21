"""
Telas de cadastro (em /admin/). É aqui que se cadastram profissionais,
horários, convênios, procedimentos e valores, e onde a recepção pode
marcar um paciente que ligou ou mandou mensagem.
"""
from django import forms
from django.contrib import admin
from django.db.models import Count
from django.utils import timezone
from django.utils.html import format_html
from django.urls import reverse

from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Cobranca, Convenio, DocumentoPaciente, EnvioAutomatico,
    ConversaWhatsApp, Especialidade, Evolucao, Guia, HorarioAtendimento, ItemGuia, ListaEspera, Lote, ModeloEvolucao, OrientacaoConvenio, Paciente, RecessoClinica,
    PesquisaSatisfacao, Procedimento, Profissional, RecursoGlosa, SolicitacaoAutorizacao, Unidade, ValorConvenio,
)


class ConvenioForm(forms.ModelForm):
    class Meta:
        model = Convenio
        fields = "__all__"
        widgets = {"ws_senha": forms.PasswordInput(render_value=True)}


class OrientacaoInline(admin.StackedInline):
    model = OrientacaoConvenio
    extra = 0
    classes = ["collapse"]
    fields = ["aba", "especialidade", ("prazo_agendamento", "unidades"), ("contrato", "tipo_guia"), "requisitos",
              ("sessoes", "validade_pedido"), "codigos", "avaliacao", ("limite_semanal", "prazo_retorno")]


@admin.register(Convenio)
class ConvenioAdmin(admin.ModelAdmin):
    form = ConvenioForm
    list_display = ["nome", "aviso_paciente", "atende", "registro_ans", "codigo_prestador", "tem_webservice", "ativo"]
    list_filter = ["ativo", ("especialidades", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["nome", "aviso_paciente"]
    filter_horizontal = ["especialidades"]
    inlines = [OrientacaoInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n_especialidades=Count("especialidades", distinct=True))

    @admin.display(description="especialidades atendidas", ordering="n_especialidades")
    def atende(self, obj):
        return obj.n_especialidades or "todas"

    def get_fieldsets(self, request, obj=None):
        ws = ["ws_url_lote", "ws_url_solicitacao", "ws_login", "ws_senha"]
        outros = [f for f in self.get_fields(request, obj) if f not in ws]
        return [
            (None, {"fields": outros}),
            ("Webservice TISS (opcional: envio automático de lotes e pedidos de autorização)",
             {"fields": ws, "classes": ["collapse"]}),
        ]

    @admin.display(description="webservice", boolean=True)
    def tem_webservice(self, obj):
        return bool(obj.ws_url_lote)


@admin.register(RecessoClinica)
class RecessoClinicaAdmin(admin.ModelAdmin):
    list_display = ["motivo", "inicio", "fim", "marcados_no_periodo"]
    date_hierarchy = "inicio"

    @admin.display(description="consultas já marcadas no período")
    def marcados_no_periodo(self, obj):
        return Agendamento.objects.filter(inicio__date__gte=obj.inicio, inicio__date__lte=obj.fim).exclude(
            status=Agendamento.CANCELADO).count()


@admin.register(OrientacaoConvenio)
class OrientacaoConvenioAdmin(admin.ModelAdmin):
    list_display = ["convenio", "aba", "especialidade", "prazo_agendamento", "contrato", "tipo_guia", "validade_pedido"]
    list_filter = ["aba", ("especialidade", admin.RelatedOnlyFieldListFilter), ("convenio", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["convenio__nome", "aba", "requisitos", "codigos"]
    list_select_related = ["convenio", "especialidade"]


@admin.register(Unidade)
class UnidadeAdmin(admin.ModelAdmin):
    list_display = ["nome", "endereco", "telefone", "ativa"]
    list_filter = ["ativa"]
    search_fields = ["nome", "endereco"]


@admin.register(Especialidade)
class EspecialidadeAdmin(admin.ModelAdmin):
    search_fields = ["nome"]


class HorarioInline(admin.TabularInline):
    model = HorarioAtendimento
    extra = 1


class BloqueioInline(admin.TabularInline):
    model = BloqueioAgenda
    extra = 0


@admin.register(Profissional)
class ProfissionalAdmin(admin.ModelAdmin):
    list_display = ["nome", "especialidade", "unidades", "conselho", "numero_conselho", "agendamento_online", "ativo"]
    list_filter = [("horarios__unidade", admin.RelatedOnlyFieldListFilter), "especialidade", "ativo",
                   "agendamento_online"]
    search_fields = ["nome"]
    inlines = [HorarioInline, BloqueioInline]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("especialidade").prefetch_related("horarios__unidade")

    @admin.display(description="unidades")
    def unidades(self, obj):
        from .agendas_planilha import chave
        nomes = sorted({h.unidade.nome if h.unidade else "Principal" for h in obj.horarios.all()}, key=chave)
        return ", ".join(nomes) or "—"


@admin.register(HorarioAtendimento)
class HorarioAtendimentoAdmin(admin.ModelAdmin):
    """Todos os horários de todas as agendas: filtre por unidade, dia ou especialidade."""
    list_display = ["profissional", "especialidade", "unidade", "dia_semana", "inicio", "fim",
                    "duracao_minutos", "vagas", "online"]
    list_filter = [("unidade", admin.RelatedOnlyFieldListFilter), "dia_semana", "profissional__especialidade",
                   "profissional__agendamento_online", "profissional__ativo"]
    search_fields = ["profissional__nome", "profissional__especialidade__nome"]
    list_select_related = ["profissional__especialidade", "unidade"]
    autocomplete_fields = ["profissional"]
    ordering = ["unidade__nome", "dia_semana", "inicio", "profissional__nome"]
    list_per_page = 100

    @admin.display(description="especialidade", ordering="profissional__especialidade__nome")
    def especialidade(self, obj):
        return obj.profissional.especialidade

    @admin.display(description="online", boolean=True)
    def online(self, obj):
        return obj.profissional.agendamento_online and obj.profissional.ativo and (
            obj.unidade is None or obj.unidade.ativa)


class ValorConvenioInline(admin.TabularInline):
    model = ValorConvenio
    extra = 1


@admin.register(Procedimento)
class ProcedimentoAdmin(admin.ModelAdmin):
    list_display = ["codigo", "descricao", "especialidade", "valor_particular"]
    list_filter = ["especialidade"]
    search_fields = ["codigo", "descricao"]
    inlines = [ValorConvenioInline]


class DocumentoInline(admin.TabularInline):
    model = DocumentoPaciente
    extra = 0
    fields = ["tipo", "arquivo", "link", "enviado_em"]
    readonly_fields = ["link", "enviado_em"]

    @admin.display(description="abrir")
    def link(self, obj):
        if not obj.pk:
            return "-"
        return format_html('<a href="{}">abrir</a>', reverse("baixar_documento", args=[obj.pk]))


@admin.register(Paciente)
class PacienteAdmin(admin.ModelAdmin):
    list_display = ["nome", "cpf_formatado", "telefone", "convenio", "numero_carteirinha"]
    list_filter = ["convenio"]
    search_fields = ["nome", "cpf", "telefone", "numero_carteirinha"]
    readonly_fields = ["consentimento_lgpd_em", "criado_em", "atualizado_em"]
    inlines = [DocumentoInline]


@admin.register(Agendamento)
class AgendamentoAdmin(admin.ModelAdmin):
    list_display = ["inicio_local", "paciente", "profissional", "unidade", "convenio", "status", "origem"]
    list_filter = ["status", "origem", "unidade", "profissional", "convenio"]
    search_fields = ["paciente__nome", "paciente__cpf"]
    date_hierarchy = "inicio"
    autocomplete_fields = ["paciente", "profissional", "procedimento", "convenio"]
    readonly_fields = ["confirmado_em", "chegada_em", "lembrete_enviado_em", "criado_em"]

    @admin.display(description="horário", ordering="inicio")
    def inicio_local(self, obj):
        return timezone.localtime(obj.inicio).strftime("%d/%m/%Y %H:%M")

    def save_model(self, request, obj, form, change):
        # Se a recepção esquecer o convênio, usa o do cadastro do paciente.
        if not change and obj.convenio_id is None:
            obj.convenio = obj.paciente.convenio
        super().save_model(request, obj, form, change)


@admin.register(Evolucao)
class EvolucaoAdmin(admin.ModelAdmin):
    list_display = ["agendamento", "profissional", "finalizada_em", "assinada"]

    @admin.display(description="assinada (ICP-Brasil)", boolean=True)
    def assinada(self, obj):
        return bool(obj.assinatura_p7s)
    search_fields = ["agendamento__paciente__nome"]

    def get_readonly_fields(self, request, obj=None):
        # Evolução finalizada é prontuário: ninguém altera, nem pelo admin.
        if obj and obj.finalizada:
            return [f.name for f in self.model._meta.fields] + ["procedimentos"]
        return []

    def has_delete_permission(self, request, obj=None):
        return False


class ItemGuiaInline(admin.TabularInline):
    model = ItemGuia
    extra = 0
    autocomplete_fields = ["procedimento"]


@admin.register(Guia)
class GuiaAdmin(admin.ModelAdmin):
    list_display = ["numero_guia_prestador", "paciente", "convenio", "data_atendimento", "status", "lote",
                    "valor_pago", "valor_glosado"]
    list_filter = ["status", "convenio"]
    search_fields = ["paciente__nome", "numero_guia_prestador", "numero_guia_operadora"]
    autocomplete_fields = ["autorizacao"]
    inlines = [ItemGuiaInline]


@admin.register(Autorizacao)
class AutorizacaoAdmin(admin.ModelAdmin):
    list_display = ["paciente", "convenio", "especialidade", "senha", "sessoes", "validade", "encerrada"]
    list_filter = ["encerrada", "convenio", "especialidade"]
    search_fields = ["paciente__nome", "paciente__cpf", "senha", "numero_guia_operadora"]
    autocomplete_fields = ["paciente"]
    date_hierarchy = "data_autorizacao"

    @admin.display(description="sessões usadas")
    def sessoes(self, obj):
        return f"{obj.sessoes_usadas} de {obj.sessoes_autorizadas}"


@admin.register(ListaEspera)
class ListaEsperaAdmin(admin.ModelAdmin):
    list_display = ["nome", "telefone", "especialidade", "profissional", "periodo", "criado_em",
                    "avisado_em", "resolvido_em"]
    list_filter = ["especialidade", "profissional", "periodo"]
    search_fields = ["nome", "telefone"]
    autocomplete_fields = ["paciente"]
    readonly_fields = ["consentimento_lgpd_em", "criado_em"]


@admin.register(Lote)
class LoteAdmin(admin.ModelAdmin):
    list_display = ["numero", "convenio", "criado_em", "enviado_em", "protocolo"]
    list_filter = ["convenio"]
    readonly_fields = ["xml"]


@admin.register(ModeloEvolucao)
class ModeloEvolucaoAdmin(admin.ModelAdmin):
    list_display = ["nome", "especialidade"]
    list_filter = ["especialidade"]


@admin.register(SolicitacaoAutorizacao)
class SolicitacaoAutorizacaoAdmin(admin.ModelAdmin):
    list_display = ["paciente", "convenio", "procedimento", "quantidade", "status", "criada_em"]
    list_filter = ["status", "convenio"]
    search_fields = ["paciente__nome"]
    autocomplete_fields = ["paciente"]
    readonly_fields = ["xml", "resposta", "autorizacao"]


@admin.register(RecursoGlosa)
class RecursoGlosaAdmin(admin.ModelAdmin):
    list_display = ["numero", "convenio", "criado_em", "enviado_em", "protocolo"]
    list_filter = ["convenio"]
    readonly_fields = ["xml"]


@admin.register(Cobranca)
class CobrancaAdmin(admin.ModelAdmin):
    list_display = ["paciente", "descricao", "valor", "status", "forma", "pago_em", "nf_numero"]
    list_filter = ["status", "forma"]
    search_fields = ["paciente__nome", "asaas_id"]
    readonly_fields = ["asaas_id", "pix_copia_cola", "pix_qrcode", "nf_id", "nf_status", "nf_numero", "nf_url"]


@admin.register(PesquisaSatisfacao)
class PesquisaSatisfacaoAdmin(admin.ModelAdmin):
    list_display = ["agendamento", "nota", "respondida_em"]
    readonly_fields = ["token"]


@admin.register(EnvioAutomatico)
class EnvioAutomaticoAdmin(admin.ModelAdmin):
    list_display = ["criado_em", "tipo", "paciente", "destino", "status"]
    list_filter = ["tipo", "status", "canal"]
    search_fields = ["destino", "paciente__nome", "chave"]

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ConversaWhatsApp)
class ConversaWhatsAppAdmin(admin.ModelAdmin):
    """Conversas de agendamento no WhatsApp: em que etapa cada número parou e quem pediu atendente."""
    list_display = ["telefone", "paciente", "etapa", "pediu_atendente_em", "atualizada_em", "simulada"]
    list_filter = ["etapa", "simulada", ("pediu_atendente_em", admin.EmptyFieldListFilter)]
    search_fields = ["telefone", "paciente__nome", "paciente__cpf"]
    readonly_fields = ["atualizada_em"]
    autocomplete_fields = ["paciente"]
