"""
Configurações do sistema da clínica.

Para desenvolvimento local os valores padrão funcionam sem nada extra.
Em produção, defina as variáveis de ambiente indicadas (veja o README).
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _carregar_env(caminho):
    """Lê o arquivo .env (NOME=valor por linha) sem precisar de biblioteca extra.
    Variáveis já definidas no sistema têm prioridade sobre o arquivo."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        nome, valor = linha.split("=", 1)
        os.environ.setdefault(nome.strip(), valor.strip().strip('"').strip("'"))


_carregar_env(BASE_DIR / ".env")


def env_bool(nome, padrao=False):
    return os.environ.get(nome, "1" if padrao else "0").strip().lower() in ("1", "true", "sim", "yes")


DEBUG = env_bool("DJANGO_DEBUG", padrao=True)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Defina DJANGO_SECRET_KEY no .env antes de rodar em produção.")
    SECRET_KEY = "dev-inseguro-so-para-teste-local"

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]
# No Render o endereço (xxx.onrender.com) chega sozinho nesta variável
RENDER_HOST = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")
if RENDER_HOST:
    ALLOWED_HOSTS.append(RENDER_HOST)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_HOST}")

INSTALLED_APPS = [
    "clinica",  # antes do admin: o visual dos Cadastros segue o do sistema
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "clinica.context_processors.clinica",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Banco de dados: SQLite no computador local (nada a instalar).
# Em produção, defina DATABASE_URL=postgres://usuario:senha@servidor:5432/banco
import dj_database_url  # noqa: E402

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage" if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Documentos dos pacientes. NÃO são servidos publicamente:
# só são entregues pela view protegida por login (clinica.views.baixar_documento).
MEDIA_ROOT = Path(os.environ.get("DOCUMENTOS_DIR", BASE_DIR / "documentos_privados"))
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", BASE_DIR / "backups"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "inicio"
LOGOUT_REDIRECT_URL = "login"

# Tamanho máximo de cada documento enviado pelo paciente (em MB).
DOCUMENTO_TAMANHO_MAX_MB = 10

# ---------------------------------------------------------------------------
# Dados da clínica (aparecem nas telas, no WhatsApp e no XML do faturamento)
# ---------------------------------------------------------------------------
CLINICA = {
    "nome": os.environ.get("CLINICA_NOME", "Vivace Fisioterapia e Medicina Integrada"),
    "cnpj": os.environ.get("CLINICA_CNPJ", ""),
    "cnes": os.environ.get("CLINICA_CNES", ""),
    "telefone": os.environ.get("CLINICA_TELEFONE", "(61) 3436-1280"),
    # WhatsApp de atendimento ao paciente (aparece na página inicial). Ex.: (61) 99999-9999
    "whatsapp": os.environ.get("CLINICA_WHATSAPP", "(61) 3436-1280"),
    "endereco": os.environ.get("CLINICA_ENDERECO", ""),
    # Endereço público do sistema, usado nos links enviados ao paciente.
    "url_publica": os.environ.get(
        "CLINICA_URL_PUBLICA", f"https://{RENDER_HOST}" if RENDER_HOST else "http://localhost:8000"),
}

# Regras do agendamento online
# Ambiente de teste publicado (Render): libera a operadora simulada do "Convênio Teste"
AMBIENTE_TESTE = os.environ.get("AMBIENTE_TESTE", "") == "1"

AGENDAMENTO = {
    "antecedencia_minima_horas": 2,   # paciente não marca para daqui a menos de 2h
    "dias_a_frente": 30,              # quantos dias aparecem para o paciente escolher
    "dias_evolucao_retroativa": 7,    # o profissional evolui atendimentos de até 7 dias atrás
}

# ---------------------------------------------------------------------------
# WhatsApp automático (API oficial do WhatsApp Business / Meta Cloud API)
# Sem token, o comando "enviar_lembretes" só mostra o que enviaria (modo teste).
# ---------------------------------------------------------------------------
WHATSAPP = {
    "token": os.environ.get("WHATSAPP_TOKEN", ""),
    "phone_number_id": os.environ.get("WHATSAPP_PHONE_NUMBER_ID", ""),
    # Para mensagens iniciadas pela clínica a Meta exige um modelo (template) aprovado.
    # O modelo deve ter 4 variáveis: {{1}} nome, {{2}} profissional, {{3}} data e hora, {{4}} link.
    "template": os.environ.get("WHATSAPP_TEMPLATE", ""),
    "idioma": os.environ.get("WHATSAPP_TEMPLATE_IDIOMA", "pt_BR"),
    "versao_api": os.environ.get("WHATSAPP_VERSAO_API", "v21.0"),
    "horas_antes": int(os.environ.get("WHATSAPP_HORAS_ANTES", "24")),
    # Lembrete com botões de resposta rápida ("Confirmo" / "Preciso remarcar") no modelo aprovado
    "template_botoes": env_bool("WHATSAPP_TEMPLATE_BOTOES"),
    # Webhook (respostas dos pacientes): token que você inventa e cadastra na Meta + App Secret do app
    "verify_token": os.environ.get("WHATSAPP_VERIFY_TOKEN", ""),
    "app_secret": os.environ.get("WHATSAPP_APP_SECRET", ""),
    # Outros modelos aprovados na Meta (em branco = aquela automação fica desligada)
    "templates": {
        "vaga": os.environ.get("WHATSAPP_TEMPLATE_VAGA", ""),            # {{1}} nome {{2}} quando {{3}} link
        "falta": os.environ.get("WHATSAPP_TEMPLATE_FALTA", ""),          # {{1}} nome {{2}} link
        "autorizacao": os.environ.get("WHATSAPP_TEMPLATE_AUTORIZACAO", ""),  # {{1}} nome {{2}} aviso
        "guia": os.environ.get("WHATSAPP_TEMPLATE_GUIA", ""),            # {{1}} nome {{2}} situação {{3}} link
        "pesquisa": os.environ.get("WHATSAPP_TEMPLATE_PESQUISA", ""),    # {{1}} nome {{2}} link
        "aniversario": os.environ.get("WHATSAPP_TEMPLATE_ANIVERSARIO", ""),  # {{1}} nome
        "reativacao": os.environ.get("WHATSAPP_TEMPLATE_REATIVACAO", ""),    # {{1}} nome {{2}} link
    },
}

# Automações de relacionamento
AUTOMACAO = {
    "vaga_automatica": env_bool("AUTO_VAGA", padrao=True),          # oferece a vaga ao 1º da lista ao cancelar
    "pesquisa_horas_depois": int(os.environ.get("AUTO_PESQUISA_HORAS", "3")),
    "reativacao_dias": int(os.environ.get("AUTO_REATIVACAO_DIAS", "90")),
}

# ---------------------------------------------------------------------------
# Inteligência artificial (Claude, da Anthropic): leitura de documentos e
# organização do ditado da evolução. Ligada quando ANTHROPIC_API_KEY existe.
# ---------------------------------------------------------------------------
IA = {
    "ativa": bool(os.environ.get("ANTHROPIC_API_KEY")),
    "modelo": os.environ.get("IA_MODELO", "claude-opus-5-5"),
}

# ---------------------------------------------------------------------------
# Pix, cobrança e nota fiscal (Asaas: https://www.asaas.com)
# ---------------------------------------------------------------------------
ASAAS = {
    "api_key": os.environ.get("ASAAS_API_KEY", ""),
    # Sandbox para testar; em produção: https://api.asaas.com/v3
    "url": os.environ.get("ASAAS_URL", "https://sandbox.asaas.com/api/v3"),
    # Token que você define no painel do Asaas ao cadastrar o webhook
    "webhook_token": os.environ.get("ASAAS_WEBHOOK_TOKEN", ""),
    "cobrar_online": env_bool("COBRAR_PARTICULAR_ONLINE"),  # pede Pix ao marcar online (particular)
    "nfse_automatica": env_bool("NFSE_AUTOMATICA"),
    "nfse_servico": os.environ.get("NFSE_DESCRICAO_SERVICO", "Atendimento em saúde"),
    "nfse_codigo_servico": os.environ.get("NFSE_CODIGO_SERVICO", ""),  # código municipal do serviço
    "nfse_iss": os.environ.get("NFSE_ALIQUOTA_ISS", ""),
}

# ---------------------------------------------------------------------------
# E-mail (relatório mensal). Sem EMAIL_HOST, o e-mail só aparece no terminal.
# ---------------------------------------------------------------------------
if os.environ.get("EMAIL_HOST"):
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.environ["EMAIL_HOST"]
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", padrao=True)
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = os.environ.get("EMAIL_REMETENTE", "sistema@clinica.local")
RELATORIO_EMAILS = [e.strip() for e in os.environ.get("RELATORIO_EMAILS", "").split(",") if e.strip()]

# Avisos de autorização: quantos dias antes do vencimento e quantas sessões restantes
AUTORIZACAO_AVISO_DIAS = 7
AUTORIZACAO_AVISO_SESSOES = 2
# Conferência automática da guia antes de pedir a autorização ao convênio
AUTORIZACAO_GUIA_VALIDADE_DIAS = int(os.environ.get("AUTORIZACAO_GUIA_VALIDADE_DIAS", "30"))  # idade máxima do pedido
AUTORIZACAO_CONSULTA_MINUTOS = int(os.environ.get("AUTORIZACAO_CONSULTA_MINUTOS", "30"))  # de quanto em quanto consulta "em análise"

# Sessão de login expira após 10 horas (um turno de trabalho) e ao fechar o navegador.
SESSION_COOKIE_AGE = 10 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO" if not DEBUG else "WARNING"},
}

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", padrao=True)
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"
