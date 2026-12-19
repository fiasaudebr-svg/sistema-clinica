from pathlib import Path

from django import forms
from django.conf import settings
from django.db.models import Q

from .models import Convenio, Evolucao, Guia, Procedimento
from .servicos import cpf_valido, so_numeros

EXTENSOES_PERMITIDAS = {".pdf", ".jpg", ".jpeg", ".png", ".heic"}


def validar_arquivo(arquivo):
    if not arquivo:
        return arquivo
    if Path(arquivo.name).suffix.lower() not in EXTENSOES_PERMITIDAS:
        raise forms.ValidationError("Envie PDF ou foto (JPG, PNG, HEIC).")
    limite = settings.DOCUMENTO_TAMANHO_MAX_MB * 1024 * 1024
    if arquivo.size > limite:
        raise forms.ValidationError(f"Arquivo maior que {settings.DOCUMENTO_TAMANHO_MAX_MB} MB.")
    return arquivo


class CadastroPacienteForm(forms.Form):
    """Formulário que o próprio paciente preenche ao marcar online."""
    nome = forms.CharField(label="Nome completo", max_length=150)
    cpf = forms.CharField(label="CPF", max_length=14)
    data_nascimento = forms.DateField(
        label="Data de nascimento", widget=forms.DateInput(attrs={"type": "date"}),
    )
    sexo = forms.ChoiceField(
        label="Sexo", required=False,
        choices=[("", "—"), ("F", "Feminino"), ("M", "Masculino"), ("I", "Prefiro não informar")],
    )
    telefone = forms.CharField(label="Celular com DDD (WhatsApp)", max_length=20)
    email = forms.EmailField(label="E-mail", required=False)
    convenio = forms.ModelChoiceField(
        label="Convênio", required=False, queryset=Convenio.objects.filter(ativo=True),
        empty_label="Particular (sem convênio)",
    )
    numero_carteirinha = forms.CharField(label="Nº da carteirinha", required=False, max_length=30)

    doc_identidade = forms.FileField(label="Documento com foto", required=False)
    doc_carteirinha = forms.FileField(label="Foto da carteirinha", required=False)
    doc_pedido = forms.FileField(label="Pedido ou encaminhamento médico", required=False)

    aceite_lgpd = forms.BooleanField(
        label="Autorizo a clínica a usar meus dados e documentos para agendamento, "
              "atendimento e cobrança do convênio, conforme a LGPD.",
    )

    def clean_cpf(self):
        cpf = so_numeros(self.cleaned_data["cpf"])
        if not cpf_valido(cpf):
            raise forms.ValidationError("CPF inválido.")
        return cpf

    def clean_telefone(self):
        tel = so_numeros(self.cleaned_data["telefone"])
        if len(tel) not in (10, 11):
            raise forms.ValidationError("Informe DDD + número.")
        return tel

    def clean_doc_identidade(self):
        return validar_arquivo(self.cleaned_data.get("doc_identidade"))

    def clean_doc_carteirinha(self):
        return validar_arquivo(self.cleaned_data.get("doc_carteirinha"))

    def clean_doc_pedido(self):
        return validar_arquivo(self.cleaned_data.get("doc_pedido"))

    def clean(self):
        dados = super().clean()
        if dados.get("convenio") and not dados.get("numero_carteirinha"):
            self.add_error("numero_carteirinha", "Informe o número da carteirinha do convênio.")
        return dados


class EvolucaoForm(forms.ModelForm):
    class Meta:
        model = Evolucao
        fields = ["texto", "procedimentos"]
        labels = {"texto": "Evolução", "procedimentos": "Procedimentos realizados"}
        widgets = {
            "texto": forms.Textarea(attrs={"rows": 10}),
            "procedimentos": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, especialidade=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Procedimento.objects.all()
        if especialidade:
            qs = qs.filter(Q(especialidade=especialidade) | Q(especialidade__isnull=True))
        self.fields["procedimentos"].queryset = qs


class GuiaForm(forms.ModelForm):
    class Meta:
        model = Guia
        fields = ["numero_carteirinha", "numero_guia_operadora", "senha_autorizacao", "observacoes"]
        widgets = {"observacoes": forms.Textarea(attrs={"rows": 3})}
