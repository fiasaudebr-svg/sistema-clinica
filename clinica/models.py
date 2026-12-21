"""
Modelos (tabelas) do sistema.

Organização, seguindo o fluxo que a clínica já usa no Konsist:
  1. Cadastros: convênios, especialidades, profissionais, procedimentos
  2. Agenda: horários de atendimento, bloqueios, agendamentos
  3. Pacientes e documentos enviados por eles
  4. Atendimento: evolução do paciente
  5. Faturamento: guias, itens da guia e lotes (XML)
"""
import secrets
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


# ---------------------------------------------------------------------------
# 1. Cadastros
# ---------------------------------------------------------------------------
class Convenio(models.Model):
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    nome = models.CharField(max_length=120)
    registro_ans = models.CharField("registro ANS da operadora", max_length=20, blank=True)
    codigo_prestador = models.CharField(
        "código da clínica na operadora", max_length=30, blank=True,
        help_text="Código que a operadora deu à clínica (vai no XML).",
    )
    versao_tiss = models.CharField(
        "versão TISS aceita", max_length=10, blank=True,
        help_text="Confirme com a operadora qual versão ela aceita no portal (ex.: 4.01.00).",
    )
    # Webservice TISS (só para operadoras que oferecem; peça os endereços à operadora)
    ws_url_lote = models.URLField(
        "webservice: envio de lote", blank=True,
        help_text="Endereço do serviço tissLoteGuias da operadora. Em branco = envio pelo portal.",
    )
    ws_url_solicitacao = models.URLField(
        "webservice: solicitação de procedimento", blank=True,
        help_text="Endereço do serviço tissSolicitacaoProcedimento (pedido de autorização online).",
    )
    ws_login = models.CharField("webservice: login do prestador", max_length=60, blank=True)
    ws_senha = models.CharField(
        "webservice: senha do prestador", max_length=120, blank=True,
        help_text="Vai no cabeçalho TISS (loginSenhaPrestador). Só administradores veem.",
    )
    autorizacao_simulada = models.BooleanField(
        "simular a resposta da operadora (só ambiente de teste)", default=False,
        help_text="Para testar o fluxo sem operadora de verdade: a solicitação volta autorizada na hora. "
                  "Só funciona com AMBIENTE_TESTE=1; em produção é ignorado.",
    )
    aviso_paciente = models.CharField(
        "aviso ao paciente", max_length=200, blank=True,
        help_text="Aparece quando o paciente escolhe o convênio. Ex.: Não atendemos o plano Nacional Flex.",
    )
    especialidades = models.ManyToManyField(
        "Especialidade", blank=True, related_name="convenios",
        help_text="Especialidades em que a clínica atende este convênio. Em branco = todas.",
    )
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "convênio"

    def __str__(self):
        return self.nome


class Unidade(models.Model):
    """Endereço onde a clínica atende (ex.: Vicente Pires, Taguatinga)."""
    nome = models.CharField(max_length=80, unique=True)
    endereco = models.CharField("endereço", max_length=200, blank=True)
    telefone = models.CharField(max_length=20, blank=True)
    ativa = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Especialidade(models.Model):
    nome = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Profissional(models.Model):
    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        help_text="Login que o profissional usa para evoluir os pacientes.",
    )
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    nome = models.CharField(max_length=120)
    especialidade = models.ForeignKey(Especialidade, on_delete=models.PROTECT)
    conselho = models.CharField(max_length=20, help_text="Ex.: CRM, CREFITO, CRP, CRFa, CRN")
    numero_conselho = models.CharField("nº no conselho", max_length=20)
    uf_conselho = models.CharField("UF do conselho", max_length=2)
    cbo = models.CharField("código CBO", max_length=10, blank=True, help_text="Usado no XML TISS.")
    agendamento_online = models.BooleanField(
        "aparece no agendamento online", default=True,
    )
    sala = models.CharField(max_length=30, blank=True, help_text="Aparece no painel de chamada. Ex.: Sala 2")
    certificado = models.FileField(
        "certificado digital A1 (.pfx)", upload_to="certificados/", blank=True,
        help_text="Certificado ICP-Brasil do profissional para assinar o prontuário. "
                  "A senha NÃO é guardada: é pedida a cada assinatura.",
    )
    ativo = models.BooleanField(default=True)
    observacoes = models.TextField(
        "observações", blank=True,
        help_text="Notas internas (ex.: o que veio da planilha de agendas do sistema anterior).",
    )

    class Meta:
        ordering = ["nome"]
        verbose_name_plural = "profissionais"

    def __str__(self):
        return f"{self.nome} ({self.especialidade})"

    @property
    def iniciais(self):
        """Iniciais para o avatar, sem o título: "Dra. Rachel Soares" -> "RS"."""
        titulos = {"dr", "dra", "prof", "profa", "psic", "ft", "fisio"}
        partes = [p for p in self.nome.replace(".", " ").split() if p.lower() not in titulos and len(p) > 2]
        if not partes:
            return self.nome[:1].upper()
        return (partes[0][0] + (partes[-1][0] if len(partes) > 1 else "")).upper()

    @property
    def registro(self):
        """Ex.: "CRM 12345/DF". Vazio enquanto o número não foi cadastrado."""
        numero = self.numero_conselho.strip()
        if not numero or "preencher" in numero.lower():
            return ""
        return f"{self.conselho} {numero}/{self.uf_conselho}"


class Procedimento(models.Model):
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    codigo = models.CharField("código TUSS", max_length=20)
    descricao = models.CharField("descrição", max_length=200)
    especialidade = models.ForeignKey(Especialidade, on_delete=models.SET_NULL, null=True, blank=True)
    valor_particular = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        ordering = ["descricao"]

    def __str__(self):
        return f"{self.codigo} - {self.descricao}"

    def valor_para(self, convenio):
        if convenio is None:
            return self.valor_particular
        tabela = self.valores.filter(convenio=convenio).first()
        return tabela.valor if tabela else self.valor_particular


class ValorConvenio(models.Model):
    """Quanto cada convênio paga por um procedimento."""
    procedimento = models.ForeignKey(Procedimento, on_delete=models.CASCADE, related_name="valores")
    convenio = models.ForeignKey(Convenio, on_delete=models.CASCADE)
    valor = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        unique_together = [("procedimento", "convenio")]
        verbose_name = "valor por convênio"
        verbose_name_plural = "valores por convênio"


# ---------------------------------------------------------------------------
# 2. Agenda
# ---------------------------------------------------------------------------
DIAS_SEMANA = [
    (0, "Segunda"), (1, "Terça"), (2, "Quarta"), (3, "Quinta"),
    (4, "Sexta"), (5, "Sábado"), (6, "Domingo"),
]


class HorarioAtendimento(models.Model):
    """Os horários em que o profissional atende em cada dia da semana."""
    profissional = models.ForeignKey(Profissional, on_delete=models.CASCADE, related_name="horarios")
    unidade = models.ForeignKey(
        Unidade, on_delete=models.PROTECT, null=True, blank=True, related_name="horarios",
        help_text="Onde o profissional atende neste horário. Em branco = endereço principal da clínica.",
    )
    dia_semana = models.IntegerField(choices=DIAS_SEMANA)
    inicio = models.TimeField("início")
    fim = models.TimeField()
    duracao_minutos = models.PositiveIntegerField("duração de cada consulta (min)", default=30)
    vagas = models.PositiveIntegerField(
        "pacientes por horário", default=1,
        help_text="Quantos pacientes podem ser atendidos ao mesmo tempo (ex.: fisioterapia em grupo).",
    )

    class Meta:
        ordering = ["profissional", "dia_semana", "inicio"]
        verbose_name = "horário de atendimento"
        verbose_name_plural = "horários de atendimento"

    def clean(self):
        if self.inicio and self.fim and self.fim <= self.inicio:
            raise ValidationError("O fim precisa ser depois do início.")

    def __str__(self):
        return f"{self.get_dia_semana_display()} {self.inicio:%H:%M}-{self.fim:%H:%M}"


class BloqueioAgenda(models.Model):
    """Férias, congressos, feriados: períodos em que não se pode marcar."""
    profissional = models.ForeignKey(Profissional, on_delete=models.CASCADE, related_name="bloqueios")
    inicio = models.DateTimeField("início")
    fim = models.DateTimeField()
    motivo = models.CharField(max_length=120, blank=True)

    class Meta:
        verbose_name = "bloqueio de agenda"
        verbose_name_plural = "bloqueios de agenda"

    def clean(self):
        if self.inicio and self.fim and self.fim <= self.inicio:
            raise ValidationError("O fim precisa ser depois do início.")


class RecessoClinica(models.Model):
    """Recesso ou feriado da clínica inteira: nenhum profissional atende e nada pode ser marcado."""
    inicio = models.DateField("primeiro dia sem atendimento")
    fim = models.DateField("último dia sem atendimento")
    motivo = models.CharField(max_length=120, default="Recesso de fim de ano")

    class Meta:
        ordering = ["inicio"]
        verbose_name = "recesso / feriado da clínica"
        verbose_name_plural = "recessos e feriados da clínica"

    def clean(self):
        if self.inicio and self.fim and self.fim < self.inicio:
            raise ValidationError("O último dia precisa ser igual ou depois do primeiro.")

    def __str__(self):
        return f"{self.motivo}: {self.inicio:%d/%m/%Y} a {self.fim:%d/%m/%Y}"


# ---------------------------------------------------------------------------
# 3. Pacientes
# ---------------------------------------------------------------------------
class Paciente(models.Model):
    SEXO = [("M", "Masculino"), ("F", "Feminino"), ("I", "Prefiro não informar")]

    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    nome = models.CharField(max_length=150)
    # CPF e nascimento podem faltar em cadastros trazidos do sistema anterior (ex.: crianças).
    cpf = models.CharField("CPF", max_length=11, unique=True, null=True, blank=True, help_text="Só números.")
    data_nascimento = models.DateField("data de nascimento", null=True, blank=True)
    sexo = models.CharField(max_length=1, choices=SEXO, blank=True)
    telefone = models.CharField("celular (WhatsApp)", max_length=20, blank=True)
    email = models.EmailField("e-mail", blank=True)
    convenio = models.ForeignKey(Convenio, on_delete=models.SET_NULL, null=True, blank=True)
    numero_carteirinha = models.CharField("nº da carteirinha", max_length=30, blank=True)
    validade_carteirinha = models.DateField(null=True, blank=True)
    consentimento_lgpd_em = models.DateTimeField(
        "aceitou o termo de dados em", null=True, blank=True,
    )
    aceita_mensagens = models.BooleanField(
        "aceita mensagens da clínica", default=False,
        help_text="Aniversário, pesquisa e convites para voltar. Lembretes de consulta não dependem disso.",
    )
    mensagens_bloqueadas_em = models.DateTimeField(
        "pediu para não receber mensagens em", null=True, blank=True,
        help_text="Preenchido quando o paciente responde SAIR no WhatsApp. Bloqueia todas as mensagens automáticas.",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome

    @property
    def primeiro_nome(self):
        return self.nome.split()[0] if self.nome else ""

    def save(self, *args, **kwargs):
        self.cpf = (self.cpf or "").strip() or None  # vários sem CPF não conflitam
        super().save(*args, **kwargs)

    @property
    def cpf_formatado(self):
        c = self.cpf or ""
        return f"{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}" if len(c) == 11 else c


def caminho_documento(instance, filename):
    extensao = Path(filename).suffix.lower()
    return f"pacientes/{instance.paciente_id}/{uuid.uuid4().hex}{extensao}"


class DocumentoPaciente(models.Model):
    TIPOS = [
        ("identidade", "Documento com foto"),
        ("carteirinha", "Carteirinha do convênio"),
        ("pedido", "Pedido / encaminhamento médico"),
        ("outro", "Outro"),
    ]
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="documentos")
    tipo = models.CharField(max_length=20, choices=TIPOS)
    arquivo = models.FileField(upload_to=caminho_documento)
    nome_original = models.CharField(max_length=200, blank=True)
    enviado_em = models.DateTimeField(auto_now_add=True)
    dados_extraidos = models.JSONField("dados lidos pela IA", null=True, blank=True)
    extraido_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-enviado_em"]
        verbose_name = "documento do paciente"
        verbose_name_plural = "documentos dos pacientes"

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.paciente}"


# ---------------------------------------------------------------------------
# Agendamento (liga agenda, paciente e atendimento)
# ---------------------------------------------------------------------------
def gerar_token():
    return secrets.token_urlsafe(24)


class Agendamento(models.Model):
    AGENDADO = "agendado"
    CONFIRMADO = "confirmado"
    CHEGOU = "chegou"
    ATENDIDO = "atendido"
    FALTOU = "faltou"
    CANCELADO = "cancelado"
    STATUS = [
        (AGENDADO, "Agendado"),
        (CONFIRMADO, "Confirmado"),
        (CHEGOU, "Chegou (aguardando)"),
        (ATENDIDO, "Atendido"),
        (FALTOU, "Faltou"),
        (CANCELADO, "Cancelado"),
    ]
    ORIGEM = [("online", "Agendamento online"), ("whatsapp", "Conversa no WhatsApp"), ("recepcao", "Recepção"),
              ("importado", "Trazido do sistema anterior")]

    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="agendamentos")
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    profissional = models.ForeignKey(Profissional, on_delete=models.PROTECT, related_name="agendamentos")
    procedimento = models.ForeignKey(Procedimento, on_delete=models.SET_NULL, null=True, blank=True)
    convenio = models.ForeignKey(
        Convenio, on_delete=models.PROTECT, null=True, blank=True,
        help_text="Em branco = particular.",
    )
    unidade = models.ForeignKey(
        Unidade, on_delete=models.PROTECT, null=True, blank=True, related_name="agendamentos",
    )
    inicio = models.DateTimeField("início")
    fim = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS, default=AGENDADO)
    origem = models.CharField(max_length=10, choices=ORIGEM, default="recepcao")
    token = models.CharField(max_length=64, unique=True, default=gerar_token, editable=False)
    observacoes = models.TextField("observações", blank=True)
    confirmado_em = models.DateTimeField(null=True, blank=True)
    chegada_em = models.DateTimeField("chegada", null=True, blank=True)
    lembrete_enviado_em = models.DateTimeField("lembrete WhatsApp enviado em", null=True, blank=True)
    chamado_em = models.DateTimeField("chamado no painel em", null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["inicio"]
        constraints = [
            # O mesmo paciente não pode ser marcado duas vezes no mesmo horário do mesmo
            # profissional (agendamentos cancelados não contam). Quantos pacientes cabem no
            # horário é conferido no agendamento, pelas vagas do horário de atendimento.
            models.UniqueConstraint(
                fields=["profissional", "inicio", "paciente"],
                condition=~Q(status="cancelado"),
                name="paciente_uma_vez_por_horario",
            ),
        ]

    def __str__(self):
        local = timezone.localtime(self.inicio)
        return f"{local:%d/%m %H:%M} - {self.paciente} com {self.profissional.nome}"

    @property
    def particular(self):
        return self.convenio_id is None

    def pode_cancelar(self):
        return self.status in (self.AGENDADO, self.CONFIRMADO) and self.inicio > timezone.now()

    def save(self, *args, **kwargs):
        # Marcado pela recepção sem escolher a unidade: usa a do horário do profissional.
        if self.unidade_id is None and self.profissional_id and self.inicio:
            local = timezone.localtime(self.inicio)
            turno = (
                HorarioAtendimento.objects.filter(
                    profissional_id=self.profissional_id, dia_semana=local.weekday(),
                    inicio__lte=local.time(), fim__gt=local.time(), unidade__isnull=False,
                ).first()
            )
            if turno:
                self.unidade_id = turno.unidade_id
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# Autorização prévia / pacote de sessões
# ---------------------------------------------------------------------------
class Autorizacao(models.Model):
    """
    Autorização do convênio para um tratamento (ex.: 10 sessões de fisioterapia).
    Cada atendimento finalizado consome uma sessão e a guia já sai com a senha.
    """
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="autorizacoes")
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    convenio = models.ForeignKey(Convenio, on_delete=models.PROTECT)
    especialidade = models.ForeignKey(
        Especialidade, on_delete=models.PROTECT,
        help_text="Os atendimentos desta especialidade consomem esta autorização.",
    )
    numero_guia_operadora = models.CharField("nº da guia (operadora)", max_length=20, blank=True)
    senha = models.CharField("senha de autorização", max_length=20, blank=True)
    data_autorizacao = models.DateField("autorizada em", default=timezone.localdate)
    validade = models.DateField("válida até", null=True, blank=True)
    sessoes_autorizadas = models.PositiveIntegerField("sessões autorizadas", default=1)
    observacoes = models.TextField("observações", blank=True)
    encerrada = models.BooleanField(
        default=False, help_text="Marque para não usar mais esta autorização (alta, troca de guia).",
    )
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["validade", "paciente__nome"]
        verbose_name = "autorização"
        verbose_name_plural = "autorizações"

    def __str__(self):
        validade = f" até {self.validade:%d/%m/%Y}" if self.validade else ""
        return f"{self.paciente} · {self.especialidade} · {self.sessoes_autorizadas} sessões{validade}"

    @property
    def sessoes_usadas(self):
        return self.guias.count()

    @property
    def sessoes_restantes(self):
        return max(self.sessoes_autorizadas - self.sessoes_usadas, 0)

    def vencida(self, dia=None):
        dia = dia or timezone.localdate()
        return self.validade is not None and self.validade < dia

    def valida_para(self, dia):
        return not self.encerrada and not self.vencida(dia) and self.sessoes_restantes > 0

    def alertas(self, dia=None):
        """Textos curtos para a recepção e o faturamento agirem a tempo."""
        dia = dia or timezone.localdate()
        avisos = []
        if self.encerrada:
            return avisos
        if self.vencida(dia):
            avisos.append("vencida")
        elif self.validade and (self.validade - dia).days <= settings.AUTORIZACAO_AVISO_DIAS:
            avisos.append(f"vence em {(self.validade - dia).days} dia(s)")
        restantes = self.sessoes_restantes
        if restantes == 0:
            avisos.append("sessões esgotadas")
        elif restantes <= settings.AUTORIZACAO_AVISO_SESSOES and self.sessoes_autorizadas > restantes:
            # só avisa de tratamento acabando; guia de sessão única (consulta, exame) ainda intacta não
            avisos.append(f"resta(m) {restantes} sessão(ões)")
        return avisos


# ---------------------------------------------------------------------------
# Lista de espera
# ---------------------------------------------------------------------------
class ListaEspera(models.Model):
    PERIODOS = [("", "Qualquer horário"), ("manha", "Manhã"), ("tarde", "Tarde")]

    nome = models.CharField(max_length=150)
    telefone = models.CharField("celular (WhatsApp)", max_length=20)
    paciente = models.ForeignKey(Paciente, on_delete=models.SET_NULL, null=True, blank=True)
    especialidade = models.ForeignKey(Especialidade, on_delete=models.CASCADE)
    profissional = models.ForeignKey(
        Profissional, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Em branco = qualquer profissional da especialidade.",
    )
    periodo = models.CharField("período preferido", max_length=10, choices=PERIODOS, blank=True)
    observacoes = models.TextField("observações", blank=True)
    consentimento_lgpd_em = models.DateTimeField(null=True, blank=True)
    avisado_em = models.DateTimeField("avisado em", null=True, blank=True)
    resolvido_em = models.DateTimeField(
        "resolvido em", null=True, blank=True, help_text="Já marcou ou desistiu: sai da lista.",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["criado_em"]
        verbose_name = "lista de espera"
        verbose_name_plural = "lista de espera"

    def __str__(self):
        return f"{self.nome} - {self.profissional or self.especialidade}"


# ---------------------------------------------------------------------------
# 4. Atendimento
# ---------------------------------------------------------------------------
class ModeloEvolucao(models.Model):
    """Textos prontos para acelerar a evolução (avaliação, sessão, escalas)."""
    nome = models.CharField(max_length=100)
    especialidade = models.ForeignKey(
        Especialidade, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Em branco = aparece para todas as especialidades.",
    )
    texto = models.TextField(help_text="Use ___ para marcar onde o profissional completa.")

    class Meta:
        ordering = ["especialidade__nome", "nome"]
        verbose_name = "modelo de evolução"
        verbose_name_plural = "modelos de evolução"

    def __str__(self):
        return self.nome


class Evolucao(models.Model):
    """
    Registro do atendimento feito pelo profissional.
    Depois de finalizada, não pode mais ser alterada (é parte do prontuário).
    """
    agendamento = models.OneToOneField(Agendamento, on_delete=models.PROTECT, related_name="evolucao")
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    profissional = models.ForeignKey(Profissional, on_delete=models.PROTECT)
    texto = models.TextField()
    procedimentos = models.ManyToManyField(Procedimento, blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)
    finalizada_em = models.DateTimeField(null=True, blank=True)
    # Assinatura digital ICP-Brasil (CMS/PKCS#7 destacada sobre o conteúdo canônico)
    conteudo_assinado = models.TextField(blank=True, editable=False)
    assinatura_p7s = models.TextField("assinatura (PKCS#7, base64)", blank=True, editable=False)
    assinada_por = models.CharField(max_length=255, blank=True, editable=False)
    assinada_em = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "evolução"
        verbose_name_plural = "evoluções"

    @property
    def finalizada(self):
        return self.finalizada_em is not None

    def __str__(self):
        return f"Evolução de {self.agendamento.paciente} em {timezone.localtime(self.agendamento.inicio):%d/%m/%Y}"


# ---------------------------------------------------------------------------
# 5. Faturamento
# ---------------------------------------------------------------------------
class Lote(models.Model):
    convenio = models.ForeignKey(Convenio, on_delete=models.PROTECT, related_name="lotes")
    numero = models.PositiveIntegerField()
    criado_em = models.DateTimeField(auto_now_add=True)
    xml = models.TextField(blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)
    protocolo = models.CharField("protocolo do portal", max_length=50, blank=True)

    class Meta:
        ordering = ["-criado_em"]
        unique_together = [("convenio", "numero")]

    def __str__(self):
        return f"Lote {self.numero} - {self.convenio}"

    @property
    def valor_total(self):
        return sum((g.valor_total for g in self.guias.all()), 0)


class Guia(models.Model):
    PENDENTE = "pendente"
    CONFERIDA = "conferida"
    EM_LOTE = "em_lote"
    ENVIADA = "enviada"
    GLOSADA = "glosada"
    EM_RECURSO = "em_recurso"
    PAGA = "paga"
    STATUS = [
        (PENDENTE, "Pendente de conferência"),
        (CONFERIDA, "Conferida"),
        (EM_LOTE, "Em lote"),
        (ENVIADA, "Enviada"),
        (GLOSADA, "Glosada"),
        (EM_RECURSO, "Em recurso"),
        (PAGA, "Paga"),
    ]

    agendamento = models.OneToOneField(
        Agendamento, on_delete=models.PROTECT, null=True, blank=True, related_name="guia",
    )
    codigo_origem = models.CharField(
        "código no sistema anterior", max_length=60, blank=True, db_index=True, editable=False,
    )
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT)
    convenio = models.ForeignKey(Convenio, on_delete=models.PROTECT)
    profissional = models.ForeignKey(Profissional, on_delete=models.PROTECT)
    data_atendimento = models.DateField()
    numero_guia_prestador = models.CharField("nº da guia (clínica)", max_length=20, blank=True)
    numero_guia_operadora = models.CharField("nº da guia (operadora)", max_length=20, blank=True)
    senha_autorizacao = models.CharField("senha de autorização", max_length=20, blank=True)
    numero_carteirinha = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default=PENDENTE)
    lote = models.ForeignKey(Lote, on_delete=models.SET_NULL, null=True, blank=True, related_name="guias")
    recurso = models.ForeignKey(
        "RecursoGlosa", on_delete=models.SET_NULL, null=True, blank=True, related_name="guias",
    )
    justificativa_recurso = models.TextField("justificativa do recurso", blank=True)
    autorizacao = models.ForeignKey(
        Autorizacao, on_delete=models.SET_NULL, null=True, blank=True, related_name="guias",
    )
    observacoes = models.TextField(blank=True)
    # Retorno do convênio (demonstrativo de pagamento / glosa)
    valor_pago = models.DecimalField("valor pago", max_digits=10, decimal_places=2, null=True, blank=True)
    valor_glosado = models.DecimalField("valor glosado", max_digits=10, decimal_places=2, null=True, blank=True)
    motivo_glosa = models.CharField("motivo da glosa", max_length=255, blank=True)
    retorno_em = models.DateField("data do retorno", null=True, blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["data_atendimento"]

    def __str__(self):
        return f"Guia {self.numero_guia_prestador or '(nova)'} - {self.paciente}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero_guia_prestador:
            self.numero_guia_prestador = f"{self.pk:08d}"
            super().save(update_fields=["numero_guia_prestador"])

    @property
    def valor_total(self):
        return sum((i.valor_total for i in self.itens.all()), 0)

    def problemas(self):
        """Lista o que falta antes de a guia poder entrar num lote."""
        faltando = []
        if not self.numero_carteirinha:
            faltando.append("nº da carteirinha")
        if not self.itens.exists():
            faltando.append("procedimentos")
        if not self.profissional.cbo:
            faltando.append("CBO do profissional")
        return faltando


class ItemGuia(models.Model):
    guia = models.ForeignKey(Guia, on_delete=models.CASCADE, related_name="itens")
    procedimento = models.ForeignKey(Procedimento, on_delete=models.PROTECT)
    codigo_tabela = models.CharField(
        "tabela", max_length=2, default="22",
        help_text="22 = tabela TUSS de procedimentos. Confirme com a operadora.",
    )
    quantidade = models.PositiveIntegerField(default=1)
    valor_unitario = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        verbose_name = "procedimento da guia"
        verbose_name_plural = "procedimentos da guia"

    @property
    def valor_total(self):
        return self.valor_unitario * self.quantidade



class RecursoGlosa(models.Model):
    convenio = models.ForeignKey(Convenio, on_delete=models.PROTECT, related_name="recursos")
    numero = models.PositiveIntegerField()
    criado_em = models.DateTimeField(auto_now_add=True)
    xml = models.TextField(blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)
    protocolo = models.CharField(max_length=50, blank=True)

    class Meta:
        ordering = ["-criado_em"]
        unique_together = [("convenio", "numero")]
        verbose_name = "recurso de glosa"
        verbose_name_plural = "recursos de glosa"

    def __str__(self):
        return f"Recurso {self.numero} - {self.convenio}"

    @property
    def valor_recursado(self):
        return sum((g.valor_glosado or 0 for g in self.guias.all()), 0)


class SolicitacaoAutorizacao(models.Model):
    """Pedido de autorização ao convênio (guia de solicitação SP/SADT)."""
    RASCUNHO, ENVIADA, AUTORIZADA, NEGADA, EM_ANALISE = "rascunho", "enviada", "autorizada", "negada", "em_analise"
    STATUS = [(RASCUNHO, "Rascunho"), (ENVIADA, "Enviada"), (EM_ANALISE, "Em análise"),
              (AUTORIZADA, "Autorizada"), (NEGADA, "Negada")]

    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="solicitacoes")
    convenio = models.ForeignKey(Convenio, on_delete=models.PROTECT)
    profissional = models.ForeignKey(Profissional, on_delete=models.PROTECT)
    procedimento = models.ForeignKey(Procedimento, on_delete=models.PROTECT)
    quantidade = models.PositiveIntegerField("sessões pedidas", default=10)
    indicacao_clinica = models.TextField("indicação clínica")
    cid = models.CharField("CID", max_length=10, blank=True)
    medico_solicitante = models.CharField("médico solicitante", max_length=120, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default=RASCUNHO)
    xml = models.TextField(blank=True)
    resposta = models.TextField(blank=True)
    protocolo = models.CharField(max_length=50, blank=True)
    autorizacao = models.OneToOneField(Autorizacao, on_delete=models.SET_NULL, null=True, blank=True)
    agendamento = models.ForeignKey(
        "Agendamento", on_delete=models.SET_NULL, null=True, blank=True, related_name="solicitacoes",
        help_text="Preenchido quando a solicitação foi aberta sozinha a partir do agendamento.",
    )
    documento = models.ForeignKey(
        "DocumentoPaciente", on_delete=models.SET_NULL, null=True, blank=True, related_name="solicitacoes",
        verbose_name="guia / pedido anexado",
    )
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criada_em"]
        verbose_name = "solicitação de autorização"
        verbose_name_plural = "solicitações de autorização"

    def __str__(self):
        return f"Solicitação {self.pk} - {self.paciente}"


class Cobranca(models.Model):
    """Cobrança de atendimento particular (Pix pelo Asaas, ou recebimento manual)."""
    PENDENTE, PAGA, CANCELADA = "pendente", "paga", "cancelada"
    STATUS = [(PENDENTE, "Pendente"), (PAGA, "Paga"), (CANCELADA, "Cancelada")]
    FORMAS = [("pix", "Pix"), ("dinheiro", "Dinheiro"), ("cartao", "Cartão"), ("outro", "Outro")]

    agendamento = models.OneToOneField(
        Agendamento, on_delete=models.PROTECT, null=True, blank=True, related_name="cobranca",
    )
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="cobrancas")
    descricao = models.CharField(max_length=200)
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=STATUS, default=PENDENTE)
    forma = models.CharField(max_length=10, choices=FORMAS, default="pix")
    asaas_id = models.CharField(max_length=60, blank=True, db_index=True)
    pix_copia_cola = models.TextField(blank=True)
    pix_qrcode = models.TextField("QR code Pix (imagem base64)", blank=True)
    pago_em = models.DateTimeField(null=True, blank=True)
    # Nota fiscal de serviço
    nf_status = models.CharField("nota fiscal", max_length=30, blank=True)
    nf_id = models.CharField(max_length=60, blank=True)
    nf_numero = models.CharField(max_length=30, blank=True)
    nf_url = models.URLField(blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criada_em"]
        verbose_name = "cobrança"

    def __str__(self):
        return f"{self.descricao} - R$ {self.valor}"


class PesquisaSatisfacao(models.Model):
    agendamento = models.OneToOneField(Agendamento, on_delete=models.CASCADE, related_name="pesquisa")
    token = models.CharField(max_length=64, unique=True, default=gerar_token, editable=False)
    nota = models.PositiveSmallIntegerField(null=True, blank=True, help_text="0 a 10")
    comentario = models.TextField(blank=True)
    criada_em = models.DateTimeField(auto_now_add=True)
    respondida_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-criada_em"]
        verbose_name = "pesquisa de satisfação"
        verbose_name_plural = "pesquisas de satisfação"


class EnvioAutomatico(models.Model):
    """
    Registro de tudo que o sistema mandou sozinho (WhatsApp, e-mail).
    A "chave" impede mandar a mesma coisa duas vezes (ex.: "falta:123").
    """
    ENVIADO, SIMULADO, FALHA, RECEBIDO = "enviado", "simulado", "falha", "recebido"
    STATUS = [(ENVIADO, "Enviado"), (SIMULADO, "Simulado (sem configuração)"), (FALHA, "Falha"),
              (RECEBIDO, "Resposta recebida")]

    tipo = models.CharField(max_length=30, db_index=True)
    chave = models.CharField(max_length=120, unique=True)
    canal = models.CharField(max_length=10, default="whatsapp")
    destino = models.CharField(max_length=120, blank=True)
    paciente = models.ForeignKey(Paciente, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS)
    detalhe = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "envio automático"
        verbose_name_plural = "envios automáticos"

    def __str__(self):
        return f"{self.tipo} → {self.destino} ({self.status})"


class ConversaWhatsApp(models.Model):
    """Em que ponto está a conversa de agendamento de cada número de WhatsApp."""
    telefone = models.CharField(max_length=20, unique=True)
    etapa = models.CharField(max_length=30, default="inicio")
    dados = models.JSONField(default=dict, blank=True)
    paciente = models.ForeignKey(Paciente, on_delete=models.SET_NULL, null=True, blank=True)
    pediu_atendente_em = models.DateTimeField("pediu atendente em", null=True, blank=True)
    simulada = models.BooleanField(default=False, help_text="Conversa feita no simulador (teste).")
    atualizada_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-atualizada_em"]
        verbose_name = "conversa no WhatsApp"
        verbose_name_plural = "conversas no WhatsApp"

    def __str__(self):
        return f"{self.telefone} ({self.etapa})"


class OrientacaoConvenio(models.Model):
    """Regras de autorização de um convênio numa especialidade (planilha de orientações da clínica)."""
    convenio = models.ForeignKey(Convenio, on_delete=models.CASCADE, related_name="orientacoes")
    aba = models.CharField("especialidade na planilha", max_length=60)
    especialidade = models.ForeignKey(Especialidade, on_delete=models.SET_NULL, null=True, blank=True)
    prazo_agendamento = models.CharField("prazo para agendamento", max_length=120, blank=True)
    unidades = models.CharField(max_length=200, blank=True)
    contrato = models.CharField(max_length=120, blank=True)
    tipo_guia = models.CharField("tipo de guia", max_length=200, blank=True)
    requisitos = models.TextField(blank=True)
    sessoes = models.CharField("sessões autorizadas", max_length=200, blank=True)
    validade_pedido = models.CharField("validade do pedido médico", max_length=120, blank=True)
    codigos = models.TextField("código(s)", blank=True)
    avaliacao = models.TextField("avaliação", blank=True)
    limite_semanal = models.CharField("limite por semana", max_length=120, blank=True)
    prazo_retorno = models.CharField("prazo de retorno", max_length=120, blank=True)

    class Meta:
        ordering = ["convenio__nome", "aba"]
        verbose_name = "orientação de autorização"
        verbose_name_plural = "orientações de autorização"

    def __str__(self):
        return f"{self.convenio} · {self.aba}"
