from pathlib import Path

from django import forms
from django.conf import settings
from django.db.models import Q

from .models import Convenio, Evolucao, Guia, Procedimento, SolicitacaoAutorizacao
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

    doc_identidade = forms.FileField(label="Documento com foto (RG ou CNH)")
    doc_carteirinha = forms.FileField(label="Foto da carteirinha do convênio", required=False)
    doc_pedido = forms.FileField(label="Guia ou pedido médico (para autorização do convênio)", required=False)

    aceite_lgpd = forms.BooleanField(
        label="Autorizo a clínica a usar meus dados e documentos para agendamento, "
              "atendimento e cobrança do convênio, conforme a LGPD.",
    )
    aceita_mensagens = forms.BooleanField(
        required=False,
        label="Quero receber mensagens da clínica pelo WhatsApp (pesquisa de satisfação, aniversário, "
              "avisos). Posso sair quando quiser respondendo SAIR.",
    )

    def __init__(self, *args, especialidade=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .servicos import convenios_aceitos
        self.fields["convenio"].queryset = convenios_aceitos(especialidade)
        self.fields["convenio"].help_text = "Não encontrou o seu? Fale com a recepção pelo WhatsApp."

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
        if dados.get("convenio"):
            if not dados.get("numero_carteirinha"):
                self.add_error("numero_carteirinha", "Informe o número da carteirinha do convênio.")
            if not dados.get("doc_carteirinha") and "doc_carteirinha" not in self.errors:
                self.add_error("doc_carteirinha", "Para atendimento pelo convênio, envie a foto da carteirinha.")
        return dados


class MarcarConsultaForm(forms.Form):
    """A recepção marca a consulta: o CPF identifica o paciente (novo ou já cadastrado)."""
    cpf = forms.CharField(label="CPF do paciente", max_length=14)
    nome = forms.CharField(label="Nome completo", max_length=150, required=False)
    data_nascimento = forms.DateField(
        label="Data de nascimento", required=False, widget=forms.DateInput(attrs={"type": "date"}),
    )
    telefone = forms.CharField(label="Celular com DDD (WhatsApp)", max_length=20, required=False)
    convenio = forms.ModelChoiceField(
        label="Convênio", required=False, queryset=Convenio.objects.filter(ativo=True),
        empty_label="Particular (sem convênio)",
    )
    numero_carteirinha = forms.CharField(label="Nº da carteirinha", required=False, max_length=30)
    doc_identidade = forms.FileField(label="Documento com foto (RG ou CNH)", required=False)
    doc_carteirinha = forms.FileField(label="Foto da carteirinha do convênio", required=False)
    observacoes = forms.CharField(label="Observações", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_doc_identidade(self):
        return validar_arquivo(self.cleaned_data.get("doc_identidade"))

    def clean_doc_carteirinha(self):
        return validar_arquivo(self.cleaned_data.get("doc_carteirinha"))

    def _tem_documento(self, tipo):
        return bool(self.paciente and self.paciente.documentos.filter(tipo=tipo).exists())

    def clean_cpf(self):
        cpf = so_numeros(self.cleaned_data["cpf"])
        if not cpf_valido(cpf):
            raise forms.ValidationError("CPF inválido.")
        return cpf

    def clean_telefone(self):
        tel = so_numeros(self.cleaned_data.get("telefone") or "")
        if tel and len(tel) not in (10, 11):
            raise forms.ValidationError("Informe DDD + número.")
        return tel

    def clean(self):
        from .models import Paciente
        dados = super().clean()
        cpf = dados.get("cpf")
        if not cpf:
            return dados
        self.paciente = Paciente.objects.filter(cpf=cpf).first()
        if self.paciente is None:
            for campo, msg in [("nome", "Informe o nome."), ("data_nascimento", "Informe a data de nascimento."),
                               ("telefone", "Informe o celular.")]:
                if not dados.get(campo) and campo not in self.errors:
                    self.add_error(campo, msg)
        convenio = dados.get("convenio")
        if convenio and not (dados.get("numero_carteirinha") or (
                self.paciente and self.paciente.convenio_id == convenio.id and self.paciente.numero_carteirinha)):
            self.add_error("numero_carteirinha", "Convênio exige o número da carteirinha.")
        # Documentos obrigatórios: só pede o que o cadastro do paciente ainda não tem
        if (not dados.get("doc_identidade") and "doc_identidade" not in self.errors
                and not self._tem_documento("identidade")):
            self.add_error("doc_identidade", "Envie o documento com foto do paciente.")
        if (convenio and not dados.get("doc_carteirinha") and "doc_carteirinha" not in self.errors
                and not self._tem_documento("carteirinha")):
            self.add_error("doc_carteirinha", "Para atendimento pelo convênio, envie a foto da carteirinha.")
        return dados


class EvolucaoForm(forms.ModelForm):
    senha_certificado = forms.CharField(
        label="Senha do certificado digital", required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text="Necessária para assinar e finalizar. Não fica guardada.",
    )

    class Meta:
        model = Evolucao
        fields = ["texto", "procedimentos"]
        labels = {"texto": "Evolução", "procedimentos": "Procedimentos realizados"}
        widgets = {
            "texto": forms.Textarea(attrs={"rows": 10}),
            "procedimentos": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, especialidade=None, com_certificado=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not com_certificado:
            del self.fields["senha_certificado"]
        qs = Procedimento.objects.all()
        if especialidade:
            qs = qs.filter(Q(especialidade=especialidade) | Q(especialidade__isnull=True))
        self.fields["procedimentos"].queryset = qs


class GuiaForm(forms.ModelForm):
    class Meta:
        model = Guia
        fields = ["numero_carteirinha", "numero_guia_operadora", "senha_autorizacao", "observacoes"]
        widgets = {"observacoes": forms.Textarea(attrs={"rows": 3})}


class ListaEsperaForm(forms.Form):
    """O paciente que não achou horário bom entra na lista de espera."""
    nome = forms.CharField(label="Nome completo", max_length=150)
    telefone = forms.CharField(label="Celular com DDD (WhatsApp)", max_length=20)
    periodo = forms.ChoiceField(
        label="Melhor período", required=False,
        choices=[("", "Qualquer horário"), ("manha", "Manhã"), ("tarde", "Tarde")],
    )
    observacoes = forms.CharField(
        label="Algo que a clínica deva saber? (opcional)", required=False,
        widget=forms.Textarea(attrs={"rows": 2}), max_length=500,
    )
    # Campo escondido: pessoas não preenchem, robôs sim.
    site = forms.CharField(required=False, widget=forms.HiddenInput)
    aceite_lgpd = forms.BooleanField(
        label="Autorizo a clínica a guardar meu nome e telefone para me avisar de horários, conforme a LGPD.",
    )

    def clean_telefone(self):
        tel = so_numeros(self.cleaned_data["telefone"])
        if len(tel) not in (10, 11):
            raise forms.ValidationError("Informe DDD + número.")
        return tel


class ImportarRetornoForm(forms.Form):
    arquivo = forms.FileField(
        label="Demonstrativo (XML TISS ou CSV)",
        help_text="XML do portal da operadora, ou CSV com: guia ; valor pago ; valor glosado ; motivo",
    )


class SolicitacaoForm(forms.ModelForm):
    class Meta:
        model = SolicitacaoAutorizacao
        fields = ["paciente", "convenio", "profissional", "procedimento", "quantidade", "cid",
                  "medico_solicitante", "indicacao_clinica"]
        widgets = {"indicacao_clinica": forms.Textarea(attrs={"rows": 3})}


class RespostaSolicitacaoForm(forms.Form):
    status = forms.ChoiceField(choices=[("autorizada", "Autorizada"), ("negada", "Negada"),
                                        ("em_analise", "Em análise")])
    senha = forms.CharField(required=False, max_length=20)
    numero_guia_operadora = forms.CharField(label="Nº da guia (operadora)", required=False, max_length=20)
    validade = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    quantidade = forms.IntegerField(label="Sessões autorizadas", required=False, min_value=1)
    protocolo = forms.CharField(required=False, max_length=50)
    observacao = forms.CharField(label="Observação", required=False, max_length=500)
