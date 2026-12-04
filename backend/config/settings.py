"""
Django settings for the weather-aware truck routing service.

Design notes
------------
* **No database.** Every request is computed from live third-party APIs and
  nothing is persisted, so `DATABASES` is deliberately empty. That keeps the
  deployment to a single process with no migrations to run. If trip history
  were added later this is the one place that would need to change.
* **Caching is load-bearing, not an optimisation.** Nominatim asks for at most
  1 request/second and the public OSRM server is rate limited, so responses are
  cached in-process. A single-instance deployment makes LocMemCache sufficient;
  `CACHE_URL` can point at Redis for multi-worker deployments.
* **Static files** are served by WhiteNoise so the built React bundle and the
  API can share one Render web service (no CORS in production).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent

load_dotenv(REPO_ROOT / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    raw = os.environ.get(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# --- Core ------------------------------------------------------------------

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key")
DEBUG = env_bool("DJANGO_DEBUG", default=True)

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
# Render injects the public hostname at runtime; trust it automatically so the
# deployment needs no manual host configuration.
_render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if _render_host:
    ALLOWED_HOSTS.append(_render_host)
    CSRF_TRUSTED_ORIGINS = [f"https://{_render_host}"]
if DEBUG and "*" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append("*")

INSTALLED_APPS = [
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "routing",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # The heatmap cube is ~260 KB of JSON (220 corridor points x 48 hours x 4
    # values) and compresses roughly 8x. Sending every frame up front is what
    # makes the time slider scrub instantly, so compressing it is what makes
    # that affordable.
    "django.middleware.gzip.GZipMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

# The React build output, served as the SPA shell in production.
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [FRONTEND_DIST],
        "APP_DIRS": False,
        "OPTIONS": {"context_processors": []},
    },
]

# Stateless service: no ORM use anywhere, so no database is configured.
DATABASES: dict = {}

# --- Static files ----------------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# WhiteNoise warns on every request if STATIC_ROOT is absent. In production
# collectstatic creates it; in development and tests nothing does, so make it
# here to keep the logs readable.
STATIC_ROOT.mkdir(parents=True, exist_ok=True)
# WhiteNoise serves the built React bundle straight from frontend/dist at the
# site root, so index.html's own /assets/... references resolve without a
# separate static host, a CDN, or rewriting the bundle's paths. This is what
# makes the single-service deployment work: one process, one origin, no CORS.
if FRONTEND_DIST.exists():
    WHITENOISE_ROOT = FRONTEND_DIST
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not DEBUG
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
WHITENOISE_INDEX_FILE = False
# Without this, WhiteNoise indexes the bundle once at startup and a rebuilt
# asset (new content hash) is invisible until the server restarts.
WHITENOISE_AUTOREFRESH = DEBUG

# --- CORS ------------------------------------------------------------------
# Only needed when the Vite dev server runs on a different origin. In the
# single-service production deployment the SPA is same-origin.

CORS_ALLOWED_ORIGINS = env_list(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173",
)
CORS_ALLOW_CREDENTIALS = False

# --- DRF -------------------------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ]
    + (["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    "EXCEPTION_HANDLER": "routing.exceptions.api_exception_handler",
    "UNAUTHENTICATED_USER": None,
}

# --- Caching ---------------------------------------------------------------

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "truck-routing",
        "TIMEOUT": 600,
        "OPTIONS": {"MAX_ENTRIES": 2000},
    }
}

#: Weather forecasts update hourly upstream; 15 minutes keeps the slider snappy
#: without serving stale conditions.
WEATHER_CACHE_SECONDS = int(os.environ.get("WEATHER_CACHE_SECONDS", "1800"))
#: Road geometry effectively never changes within a session.
ROUTE_CACHE_SECONDS = int(os.environ.get("ROUTE_CACHE_SECONDS", "3600"))
GEOCODE_CACHE_SECONDS = int(os.environ.get("GEOCODE_CACHE_SECONDS", "86400"))

# --- Third-party service configuration -------------------------------------

ORS_API_KEY = os.environ.get("ORS_API_KEY", "").strip()
ROUTING_PROVIDER = (
    os.environ.get("ROUTING_PROVIDER", "").strip().lower()
    or ("ors" if ORS_API_KEY else "osrm")
)
OSRM_BASE_URL = os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org").rstrip("/")
ORS_BASE_URL = os.environ.get(
    "ORS_BASE_URL", "https://api.openrouteservice.org"
).rstrip("/")
OPEN_METEO_BASE_URL = os.environ.get(
    "OPEN_METEO_BASE_URL", "https://api.open-meteo.com/v1/forecast"
)
NOMINATIM_BASE_URL = os.environ.get(
    "NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org/search"
)
# Keyless weather fallback used when Open-Meteo's per-IP quota is exhausted.
# MET Norway's terms require an identifying User-Agent with a contact URL.
MET_NORWAY_BASE_URL = os.environ.get(
    "MET_NORWAY_BASE_URL", "https://api.met.no/weatherapi/locationforecast/2.0/complete"
)
MET_NORWAY_USER_AGENT = os.environ.get(
    "MET_NORWAY_USER_AGENT",
    "WeatherTruckRouting/1.0 github.com/Engr-Riaz-Ahmad-Butt/weather-truck-routing",
)
# Keyless fallback used when Nominatim refuses the host's IP.
PHOTON_BASE_URL = os.environ.get("PHOTON_BASE_URL", "https://photon.komoot.io/api/")
# Nominatim's usage policy requires an identifying User-Agent. It deliberately
# carries no personal data.
GEOCODER_USER_AGENT = os.environ.get("GEOCODER_USER_AGENT", "WeatherTruckRouting/1.0")
HTTP_TIMEOUT_SECONDS = float(os.environ.get("HTTP_TIMEOUT_SECONDS", "25"))

# --- Domain limits ---------------------------------------------------------

#: Checkpoint spacings the UI may request, in miles.
ALLOWED_SAMPLE_INTERVALS_MILES = (10, 25, 50)
#: The forecast horizon the heatmap slider covers.
FORECAST_HORIZON_HOURS = 48
#: Hard ceiling on checkpoints per route, so a coast-to-coast trip at 10-mile
#: spacing cannot melt the weather API or the browser.
MAX_CHECKPOINTS_PER_ROUTE = int(os.environ.get("MAX_CHECKPOINTS_PER_ROUTE", "150"))
#: Coordinates per forecast request. Open-Meteo charges by locations x
#: variables x days rather than by request count, so a larger batch costs the
#: same quota as several small ones while removing round trips.
WEATHER_BATCH_SIZE = int(os.environ.get("WEATHER_BATCH_SIZE", "200"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "{levelname} {asctime} {name} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "routing": {"handlers": ["console"], "level": "DEBUG" if DEBUG else "INFO", "propagate": False},
    },
}
