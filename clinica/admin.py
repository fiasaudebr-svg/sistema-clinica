"""
Telas de cadastro (em /admin/). É aqui que se cadastram profissionais,
horários, convênios, procedimentos e valores, e onde a recepção pode
marcar um paciente que ligou ou mandou mensagem.
"""
from django.contrib import admin
from django.utils import timezone
from django.utils.html import format_html
from django.urls import reverse

from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Convenio, DocumentoPaciente, Especialidade, Evolucao,
    Guia, HorarioAtendimento, ItemGuia, ListaEspera, Lote, Paciente, Procedimento, Profissional,
    ValorConvenio,
)


@admin.register(Convenio)
class ConvenioAdmin(admin.ModelAdmin):
    list_display = ["nome", "registro_ans", "codigo_prestador", "versao_tiss", "ativo"]
    list_filter = ["ativo"]
    search_fields = ["nome"]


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
    list_display = ["nome", "especialidade", "conselho", "numero_conselho", "agendamento_online", "ativo"]
    list_filter = ["especialidade", "ativo", "agendamento_online"]
    search_fields = ["nome"]
    inlines = [HorarioInline, BloqueioInline]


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
    list_display = ["inicio_local", "paciente", "profissional", "convenio", "status", "origem"]
    list_filter = ["status", "origem", "profissional", "convenio"]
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
    list_display = ["agendamento", "profissional", "finalizada_em"]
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
