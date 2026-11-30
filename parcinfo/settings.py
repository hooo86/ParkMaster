"""
Paramètres de l'application de gestion de parc informatique (ParcInfo).

Toutes les valeurs sensibles se configurent par variables d'environnement
(voir .env.exemple). Les paramètres AD / SMTP / IMAP peuvent aussi être
surchargés depuis l'interface d'administration (table core.Parametre).
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env(nom, defaut=None):
    return os.environ.get(nom, defaut)


def env_bool(nom, defaut=False):
    val = os.environ.get(nom)
    if val is None:
        return defaut
    return val.strip().lower() in ("1", "true", "oui", "yes", "on")


# Charge un fichier .env simple (CLE=valeur) s'il existe
_env_file = BASE_DIR / ".env"
if _env_file.exists():
    for ligne in _env_file.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if ligne and not ligne.startswith("#") and "=" in ligne:
            cle, val = ligne.split("=", 1)
            os.environ.setdefault(cle.strip(), val.strip())

SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-cle-non-securisee-a-changer-en-production")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# Derrière Nginx en HTTPS : Nginx transmet le protocole d'origine
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_PORT = False
if not DEBUG:
    SESSION_COOKIE_SECURE = env_bool("COOKIES_SECURISES", True)
    CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
    SECURE_CONTENT_TYPE_NOSNIFF = True

# URL publique de l'application (liens dans les e-mails)
APP_URL = env("APP_URL", "http://localhost:8000")
APP_NOM = env("APP_NOM", "ParcMaster")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "comptes",
    "inventaire",
    "operations",
    "support",
    "kb",
    "notifications",
    "postes",
    "gestion",
    "glpi",
    "internet",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.UtilisateurCourantMiddleware",
]

ROOT_URLCONF = "parcinfo.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.global_context",
            ],
        },
    },
]

WSGI_APPLICATION = "parcinfo.wsgi.application"

# Base de données : SQLite par défaut (développement), PostgreSQL en production
if env("DB_ENGINE", "sqlite") == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME", "parcinfo"),
            "USER": env("DB_USER", "parcinfo"),
            "PASSWORD": env("DB_PASSWORD", ""),
            "HOST": env("DB_HOST", "localhost"),
            "PORT": env("DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": env("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
        }
    }

AUTH_USER_MODEL = "comptes.Utilisateur"
AUTHENTICATION_BACKENDS = [
    "comptes.backends.ActiveDirectoryBackend",
    "django.contrib.auth.backends.ModelBackend",
    "comptes.backends.RolePermissionBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "accueil"
LOGOUT_REDIRECT_URL = "login"

LANGUAGE_CODE = "fr-fr"
TIME_ZONE = env("TIME_ZONE", "Africa/Algiers")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Suffixe ajouté aux feuilles de style (date de leur dernière modification) pour contourner le cache Nginx
STATIC_VERSION = env("STATIC_VERSION", str(int(max(
    [p.stat().st_mtime for d in ("css", "js") for p in (BASE_DIR / "static" / d).glob("*.*")] or [0]))))
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Clé de chiffrement des champs sensibles (clés de licence, mots de passe).
# Si absente, elle est dérivée de SECRET_KEY.
FIELD_ENCRYPTION_KEY = env("FIELD_ENCRYPTION_KEY", "")

# --- SMTP (envoi des alertes) -------------------------------------------
EMAIL_BACKEND = env("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("SMTP_HOST", "localhost")
EMAIL_PORT = int(env("SMTP_PORT", "25"))
EMAIL_HOST_USER = env("SMTP_USER", "")
EMAIL_HOST_PASSWORD = env("SMTP_PASSWORD", "")
EMAIL_USE_TLS = env_bool("SMTP_TLS", False)
EMAIL_USE_SSL = env_bool("SMTP_SSL", False)
EMAIL_TIMEOUT = 20
DEFAULT_FROM_EMAIL = env("SMTP_FROM", "parcinfo@localhost")

# --- Active Directory ------------------------------------------------------
AD_ENABLED = env_bool("AD_ENABLED", False)
AD_SERVER = env("AD_SERVER", "")              # ex. ldap://dc01.entreprise.local
AD_USE_SSL = env_bool("AD_USE_SSL", False)
AD_DOMAIN = env("AD_DOMAIN", "")              # ex. ENTREPRISE (NetBIOS) ou entreprise.local
AD_BASE_DN = env("AD_BASE_DN", "")            # ex. DC=entreprise,DC=local
AD_BIND_USER = env("AD_BIND_USER", "")        # compte de service pour la synchro
AD_BIND_PASSWORD = env("AD_BIND_PASSWORD", "")
AD_USER_FILTER = env("AD_USER_FILTER", "(&(objectCategory=person)(objectClass=user))")

# --- Boîte de support (e-mails entrants) ----------------------------------
IMAP_ENABLED = env_bool("IMAP_ENABLED", False)
IMAP_HOST = env("IMAP_HOST", "")
IMAP_PORT = int(env("IMAP_PORT", "993"))
IMAP_SSL = env_bool("IMAP_SSL", True)
IMAP_USER = env("IMAP_USER", "")
IMAP_PASSWORD = env("IMAP_PASSWORD", "")
IMAP_FOLDER = env("IMAP_FOLDER", "INBOX")
SUPPORT_EMAIL = env("SUPPORT_EMAIL", DEFAULT_FROM_EMAIL)

# --- Administration des postes à distance (agents) -------------------------
# Clé partagée que l'agent présente lors de son premier enregistrement (vide = enregistrement fermé)
POSTES_CLE_ENROLEMENT = env("POSTES_CLE_ENROLEMENT", "")
# Si vrai, un nouvel agent est actif tout de suite ; sinon il attend l'approbation d'un administrateur
POSTES_APPROBATION_AUTO = env_bool("POSTES_APPROBATION_AUTO", False)
POSTES_INTERVALLE_MINUTES = int(env("POSTES_INTERVALLE_MINUTES", "5"))     # fréquence de contact des agents
POSTES_RETENTION_JOURS = int(env("POSTES_RETENTION_JOURS", "30"))           # historique des relevés
# Accès distant (Windows) : Assistance à distance proposée par un technicien (l'utilisateur accepte à chaque fois).
# Autorisés : « Admins du domaine » (résolu par l'agent) + les groupes listés ici, ex. « LNHC\Support informatique »
POSTES_ASSISTANCE = env_bool("POSTES_ASSISTANCE", True)
POSTES_ASSISTANCE_GROUPES = env("POSTES_ASSISTANCE_GROUPES", "")
# Installateurs (MSI, EXE, scripts) : hors de MEDIA_ROOT pour ne pas être servis publiquement par Nginx
POSTES_PAQUETS_ROOT = Path(env("POSTES_PAQUETS_ROOT", str(BASE_DIR / "paquets_prives")))
# Production derrière Nginx : téléchargement des installateurs délégué à Nginx (location « internal »)
POSTES_X_ACCEL = env_bool("POSTES_X_ACCEL", False)
# Certificat de l'autorité interne, joint aux agents téléchargés (pour qu'ils fassent confiance au serveur)
POSTES_CA_CERT = env("POSTES_CA_CERT", "/etc/parcinfo-tls/ca.crt")

# --- Import GLPI (API REST) : surchargeable depuis la page « Import GLPI » ---------------
GLPI_URL = env("GLPI_URL", "")                 # ex. https://glpi.entreprise.dz (sans /apirest.php)
GLPI_APP_TOKEN = env("GLPI_APP_TOKEN", "")     # Configuration › Générale › API › client de l'API
GLPI_USER_TOKEN = env("GLPI_USER_TOKEN", "")   # Préférences de l'utilisateur › Jeton d'API distante
GLPI_VERIFIER_SSL = env_bool("GLPI_VERIFIER_SSL", True)
# Ou lecture directe de la base MySQL / MariaDB de GLPI (compte en lecture seule)
GLPI_SOURCE = env("GLPI_SOURCE", "mysql")      # "mysql" ou "api"
GLPI_DB_HOTE = env("GLPI_DB_HOTE", "")
GLPI_DB_PORT = int(env("GLPI_DB_PORT", "3306"))
GLPI_DB_BASE = env("GLPI_DB_BASE", "glpi")
GLPI_DB_UTILISATEUR = env("GLPI_DB_UTILISATEUR", "")
GLPI_DB_MOT_DE_PASSE = env("GLPI_DB_MOT_DE_PASSE", "")
GLPI_DB_PREFIXE = env("GLPI_DB_PREFIXE", "glpi_")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"parcinfo": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
                # erreurs 500 avec leur trace dans le journal du service (journalctl -u parcinfo)
                "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False}},
}
