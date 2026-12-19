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

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "clinica",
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
    "nome": os.environ.get("CLINICA_NOME", "Clínica Multiprofissional"),
    "cnpj": os.environ.get("CLINICA_CNPJ", ""),
    "cnes": os.environ.get("CLINICA_CNES", ""),
    "telefone": os.environ.get("CLINICA_TELEFONE", ""),
    "endereco": os.environ.get("CLINICA_ENDERECO", ""),
    # Endereço público do sistema, usado nos links enviados ao paciente.
    "url_publica": os.environ.get("CLINICA_URL_PUBLICA", "http://localhost:8000"),
}

# Regras do agendamento online
AGENDAMENTO = {
    "antecedencia_minima_horas": 2,   # paciente não marca para daqui a menos de 2h
    "dias_a_frente": 30,              # quantos dias aparecem para o paciente escolher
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
}

# Avisos de autorização: quantos dias antes do vencimento e quantas sessões restantes
AUTORIZACAO_AVISO_DIAS = 7
AUTORIZACAO_AVISO_SESSOES = 2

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
