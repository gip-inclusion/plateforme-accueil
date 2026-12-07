import logging
import os
import urllib.parse
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent

logger = logging.getLogger(__name__)

SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-dev-only")

DEBUG = os.environ.get("DEBUG", "") == "1"

ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "*").split(",")

# The admin is the stopgap editing UI, until /edition/ is complete.
# Only its URLs are gated, so a deploy never exposes a login form backed by
# local passwords. The apps stay installed in every environment: making
# INSTALLED_APPS conditional would make the set of migrations depend on the
# environment, which is a good way to lose a table.
ADMIN_ENABLED = os.environ.get("ADMIN_ENABLED", "1" if DEBUG else "") == "1"

LOGOUT_REDIRECT_URL = "/index/"

if ADMIN_ENABLED:
    LOGIN_URL = "admin:login"
else:
    # Nothing to log into, so nothing to redirect to. /edition/ is not mounted
    # in this case — see config/urls.py.
    LOGIN_URL = None

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "accueil",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    # Needed by the admin. None of them sets a cookie on the public page,
    # which has no form that posts — there is a test pinning that down.
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accueil.middleware.EmbeddedOnlyIndexing",
    # Last, so its response phase runs before the CSP middleware's.
    "accueil.middleware.BackOfficeIsNeverFramed",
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
            ]
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# The page is built to be embedded in an iframe: no X-Frame-Options, the
# allowed hosts are carried by the CSP instead.
SECURE_CSP = {
    "frame-ancestors": [
        # This setting is (ab)used to limit analytics data publication to
        # trusted origins (see analytics.js).
        # A URL containing wildcards (`*`) cannot receive analytics data.
        "https://plateforme.inclusion.gouv.fr",
        "https://emplois.inclusion.beta.gouv.fr",
        "https://demo.plateforme.inclusion.gouv.fr",
        "https://demo.emplois.inclusion.beta.gouv.fr",
        "https://pentest.plateforme.inclusion.gouv.fr",
        "https://pentest.emplois.inclusion.beta.gouv.fr",
    ],
}

# Extra origins allowed to embed the page (comma-separated), to test an embed
# from a host not listed above.
SECURE_CSP["frame-ancestors"] += [
    origin for origin in os.environ.get("CSP_EXTRA_FRAME_ANCESTORS", "").split(",") if origin
]

# Where the page sends its visitors: the platform deployment that embeds it.
# Deliberately *not* the frame-ancestors list above — being allowed to embed the
# page is not the same as being allowed to receive its visitors, since a
# redirect launders a link behind our domain and an embed does not.
PLATFORM_DEFAULT_ORIGIN = os.environ.get("PLATFORM_DEFAULT_ORIGIN", "https://plateforme.inclusion.gouv.fr")

# Hostnames a host may claim through `?host=` (see accueil/platform_urls.py).
# `*` never crosses a dot, so the review-app pattern stays one label wide.
PLATFORM_ALLOWED_HOSTS = [
    "plateforme.inclusion.gouv.fr",
    "demo.plateforme.inclusion.gouv.fr",
    "pentest.plateforme.inclusion.gouv.fr",
    "emplois.inclusion.beta.gouv.fr",
    "demo.emplois.inclusion.beta.gouv.fr",
    "pentest.emplois.inclusion.beta.gouv.fr",
]

if DEBUG:
    # Any port: the fake host page of `make embed-test` and a local platform do
    # not sit on the same one.
    PLATFORM_ALLOWED_HOSTS += ["localhost:*", "127.0.0.1:*", "localhost", "127.0.0.1"]

PLATFORM_ALLOWED_HOSTS += [host for host in os.environ.get("PLATFORM_EXTRA_HOSTS", "").split(",") if host]

# The database is optional. Without DATABASE_URL the page renders the defaults
# declared in `accueil/sections/`, exactly as it did before the CMS existed —
# which is also what happens if the database is configured but unreachable.
DB_SCHEMA = os.environ.get("DB_SCHEMA", "accueil")

DATABASES = {}
if _url := os.environ.get("DATABASE_URL", ""):
    _parts = urllib.parse.urlparse(_url)
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _parts.path.lstrip("/"),
        "USER": urllib.parse.unquote(_parts.username or ""),
        "PASSWORD": urllib.parse.unquote(_parts.password or ""),
        "HOST": _parts.hostname or "",
        "PORT": str(_parts.port or ""),
        "CONN_MAX_AGE": 60,
        # Everything lives in its own schema, so the project can share a cluster.
        "OPTIONS": {"options": f"-c search_path={DB_SCHEMA},public"},
    }

# Django swaps an empty DATABASES for a dummy backend as soon as the ORM is
# touched, so the question has to be answered while it still means something.
DATABASE_CONFIGURED = bool(DATABASES)

# The back-office puts a session cookie on a public host, so it only travels
# over HTTPS. TLS is terminated by the platform, hence the forwarded header:
# without it Django believes the request is plain HTTP and refuses the login.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = [origin for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if origin]

LANGUAGE_CODE = "fr-fr"
TIME_ZONE = "Europe/Paris"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Also serve statics located by the finders, which matters when collectstatic
# has not run (dev and tests); in production the manifest still wins.
WHITENOISE_USE_FINDERS = True

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# Images uploaded by editors. Mirrors the DATABASE_URL policy just above:
# incomplete configuration must not stop the container from booting — it
# must fall back to "no durable upload storage" instead, the same way a
# malformed DATABASE_URL falls back to code defaults rather than crashing.
# MEDIA_URL/MEDIA_ROOT only matter for that fallback — FileSystemStorage,
# Django's own default — since S3Storage composes its own URLs from the
# bucket and endpoint and ignores both.
MEDIA_URL = os.environ.get("MEDIA_URL", "/media/")
MEDIA_ROOT = BASE_DIR / "media"

_s3_settings = {
    "bucket_name": os.environ.get("AWS_STORAGE_BUCKET_NAME", ""),
    "endpoint_url": os.environ.get("AWS_S3_ENDPOINT_URL", ""),
    "region_name": os.environ.get("AWS_S3_REGION_NAME", ""),
    "access_key": os.environ.get("AWS_ACCESS_KEY_ID", ""),
    "secret_key": os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
}
_s3_missing = [name for name, value in _s3_settings.items() if not value]
S3_CONFIGURED = not _s3_missing

if _s3_missing and len(_s3_missing) < len(_s3_settings):
    # Someone clearly attempted to configure a bucket, but not fully: this is
    # silent from here on, since we choose to render the page rather than
    # crash — so it needs a signal somewhere.
    logger.warning(
        "Incomplete S3 configuration, missing: %s. Uploads will not use durable storage.",
        ", ".join(_s3_missing),
    )

if S3_CONFIGURED:
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": _s3_settings["bucket_name"],
            "endpoint_url": _s3_settings["endpoint_url"],
            "region_name": _s3_settings["region_name"],
            "access_key": _s3_settings["access_key"],
            "secret_key": _s3_settings["secret_key"],
            # Files are named by a hash of their content: they never change,
            # so the cache can be immortal.
            "object_parameters": {"CacheControl": "public, max-age=31536000, immutable"},
            # Uploaded objects are world-readable. A bucket ACL is not enough
            # on its own: in S3 it grants listing, while reading an object
            # depends on that object's own ACL — so without this every
            # unsigned URL would answer 403.
            "default_acl": "public-read",
            # Readable objects mean no signed URL — and signing would make
            # botocore resolve credentials on every URL, which on a container
            # without explicit keys turns into a network call (IMDS) per image
            # and per request. Without signing, `url()` stays plain string
            # composition.
            "querystring_auth": False,
            # Content-hash naming means a key never needs a new name: state
            # this explicitly rather than resting on the library default.
            "file_overwrite": True,
        },
    }

# Local disk uploads only exist for development, and only on explicit opt-in
# — never inferred from DEBUG. `ADMIN_ENABLED` already opens the editing UI
# whenever DEBUG is set, so a `DEBUG=1` left on in production would silently
# turn this on too and accept uploads onto storage that vanishes at the next
# deploy. A developer sets this once in their shell instead.
LOCAL_UPLOADS_ENABLED = os.environ.get("LOCAL_UPLOADS_ENABLED", "") == "1"

# Consumed by `IllustrationEditor.clean` (accueil/forms.py) to decide whether
# to accept a file at all.
UPLOADS_ENABLED = S3_CONFIGURED or LOCAL_UPLOADS_ENABLED

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The « Pratiques métier » blog, whose latest articles the page shows (see
# accueil/blog.py). The token guards `/blog/import`, called by the nightly
# CRON trigger: unset, that route answers 404.
BLOG_FEED_URL = os.environ.get("BLOG_FEED_URL", "https://inclusion.gouv.fr/pratiques-metier/rss/")
BLOG_IMPORT_TOKEN = os.environ.get("BLOG_IMPORT_TOKEN", "")
