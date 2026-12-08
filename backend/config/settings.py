import os
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


DEBUG = env_bool("DJANGO_DEBUG", False)

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("Set DJANGO_SECRET_KEY in backend/.env (see .env.example).")
    SECRET_KEY = "dev-only-insecure-key-do-not-use-in-production"

ALLOWED_HOSTS = [h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework_simplejwt.token_blacklist",
    "rest_framework",
    "core",
    "clinic",
    "inventory",
    "sales",
    "accounts",
    "engagement",
    "analytics",
]

MIDDLEWARE = [
    "core.middleware.RequestLogMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("DB_NAME", "vetvision"),
        "USER": os.getenv("DB_USER", "postgres"),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "localhost"),
        "PORT": os.getenv("DB_PORT", "5432"),
    }
}

# Hosted databases (Railway, Supabase, Render) hand out one connection string: postgresql://user:password@host:port/name
# The test suite always uses the local DB_* server: it creates and drops its own test database, never on the hosted one.
if os.getenv("DATABASE_URL") and "pytest" not in sys.modules:
    _u = urlparse(os.environ["DATABASE_URL"])
    DATABASES["default"].update(
        NAME=_u.path.lstrip("/"), USER=unquote(_u.username or ""), PASSWORD=unquote(_u.password or ""),
        HOST=_u.hostname, PORT=str(_u.port or 5432),
        # connect_timeout: an unreachable database fails a request in 10 s with an error instead of hanging it.
        OPTIONS={"sslmode": os.getenv("DB_SSLMODE", "require"), "connect_timeout": 10,
                 # ponytail: a fixed IP for a network whose DNS gives the wrong address; update it if the host's IP changes.
                 **({"hostaddr": os.environ["DB_HOSTADDR"]} if os.getenv("DB_HOSTADDR") else {})},
        CONN_MAX_AGE=60,
    )

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Product/patient/blood-test/waiver images are stored as base64 data URLs
# (same as the localStorage prototype), so allow bodies larger than the 2.5MB default.
DATA_UPLOAD_MAX_MEMORY_SIZE = 15 * 1024 * 1024

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.RevocableJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": None,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.ScopedRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "login": os.getenv("LOGIN_THROTTLE", "10/min"),  # per IP; the per-account lockout is in accounts/audit.py
        "refresh": "30/min",
        "register": "5/min",
        "anon": "300/min",
        "user": "1500/min",  # a busy admin dashboard polls every 10 s
    },
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
    # The browsable HTML API is a convenience for development only.
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"]
    + (["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "ROTATE_REFRESH_TOKENS": True,       # every refresh returns a new refresh token ...
    "BLACKLIST_AFTER_ROTATION": True,    # ... and the old one stops working (stolen copies die)
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# Google reCAPTCHA v2 on sign-in and sign-up (core/recaptcha.py). Empty switches the check off, which is
# allowed only while developing: production refuses to start without it.
RECAPTCHA_SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY", "").strip()
if not DEBUG and not RECAPTCHA_SECRET_KEY:
    raise RuntimeError("Set RECAPTCHA_SECRET_KEY in backend/.env (see .env.example).")

# AI insights on the analytics pages (analytics/insights.py): Google Gemini, free tier. Without a key the pages show
# the system's own summary instead. Models can be changed without touching the code; the fallbacks are tried in order
# when the first is busy or out of free quota (each has its own quota). The lite models come first: they answer in
# seconds, while the larger free models often took over 20 s and hit the time limit.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite,gemini-flash-lite-latest,gemini-3.6-flash,gemini-3.5-flash"
).strip()

CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if o.strip()
]

# Everything logs to stdout (Render collects it). Django's own handlers are removed so lines are not printed twice.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": os.getenv("LOG_LEVEL", "INFO")},
    "loggers": {"django": {"handlers": [], "propagate": True}},
}

# Production hardening: everything below applies only when DJANGO_DEBUG is off.
if not DEBUG:
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", True)
    SECURE_REDIRECT_EXEMPT = [r"^api/health/$"]  # the host's health check calls plain HTTP inside its network
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")  # the host's proxy terminates TLS
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"

# The Django admin site is a second door into the data; leave it off unless asked for.
ENABLE_DJANGO_ADMIN = DEBUG or env_bool("DJANGO_ENABLE_ADMIN", False)
