from .settings import *  # noqa: F401,F403

if "technician_time.apps.TechnicianTimeConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "technician_time.apps.TechnicianTimeConfig"]

if "pm_workspace.apps.PMWorkspaceConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "pm_workspace.apps.PMWorkspaceConfig"]

if "platform_edge.apps.PlatformEdgeConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "platform_edge.apps.PlatformEdgeConfig"]

if "platform_social.apps.PlatformSocialConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "platform_social.apps.PlatformSocialConfig"]

if "platform_sports.apps.PlatformSportsConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "platform_sports.apps.PlatformSportsConfig"]

if "platform_sports_analytics.apps.PlatformSportsAnalyticsConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "platform_sports_analytics.apps.PlatformSportsAnalyticsConfig"]

if "platform_household.apps.PlatformHouseholdConfig" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "platform_household.apps.PlatformHouseholdConfig"]

EDGE_CREDENTIAL_ENCRYPTION_KEY = env("EDGE_CREDENTIAL_ENCRYPTION_KEY", "") or ""

# PM requests identify the active portfolio with this custom header.
# It must be explicitly allowed so browser CORS preflight requests can succeed.
if "x-pm-workspace-id" not in CORS_ALLOW_HEADERS:
    CORS_ALLOW_HEADERS = [*CORS_ALLOW_HEADERS, "x-pm-workspace-id"]

# Render may provide DJANGO_CORS_ALLOWED_ORIGINS and replace the defaults from
# settings.py. Keep the public SyncWorks web clients trusted even when that
# environment variable is incomplete so login preflight requests can succeed.
_REQUIRED_WEB_ORIGINS = {
    "https://syncworksapp.com",
    "https://www.syncworksapp.com",
    "https://syncworks-frontend-prod.vercel.app",
}
CORS_ALLOWED_ORIGINS = list(dict.fromkeys([*CORS_ALLOWED_ORIGINS, *_REQUIRED_WEB_ORIGINS]))
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys([*CSRF_TRUSTED_ORIGINS, *_REQUIRED_WEB_ORIGINS]))

# SyncWorks Health ships with Gemma as the default ElevenLabs trainer voice.
# Render can still override these values without a code change.
ELEVENLABS_HEALTH_VOICE_ID = (
    env("ELEVENLABS_HEALTH_VOICE_ID", "jQQiXyFE3PBHLF8znAIb")
    or "jQQiXyFE3PBHLF8znAIb"
).strip()
ELEVENLABS_HEALTH_VOICE_NAME = (
    env("ELEVENLABS_HEALTH_VOICE_NAME", "Gemma - SYNC Fitness Coach")
    or "Gemma - SYNC Fitness Coach"
).strip()

FRONTEND_BASE_URL = FRONTEND_URL
# Allow the explicit customer submission key on authenticated browser requests.
if "idempotency-key" not in CORS_ALLOW_HEADERS:
    CORS_ALLOW_HEADERS = [*CORS_ALLOW_HEADERS, "idempotency-key"]
