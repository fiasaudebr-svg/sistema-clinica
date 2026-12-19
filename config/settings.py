"""
Configurações do sistema da clínica.

Para desenvolvimento local os valores padrão funcionam sem nada extra.
Em produção, defina as variáveis de ambiente indicadas (veja o README).
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Em produção, defina DJANGO_SECRET_KEY com um valor longo e secreto.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-inseguro-troque-em-producao")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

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

# Banco de dados: SQLite para começar. Em produção, use PostgreSQL (veja o README).
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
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

# Documentos dos pacientes. NÃO são servidos publicamente:
# só são entregues pela view protegida por login (clinica.views.baixar_documento).
MEDIA_ROOT = BASE_DIR / "documentos_privados"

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

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 3600
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
