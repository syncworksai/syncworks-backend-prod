"""SYNCFIT private duplex admission contract; no microphone/token/provider route.

Real voice must be additive to local workout cues. This module binds a prospective
voice reservation to a verified founder, server-persisted active workout, and
existing shared Health spending ledger. A future server adapter must retrieve
the exact pinned agent configuration and validate the provider's token expiry,
hard-duration, retention and terminal receipt semantics before issuance. There
is intentionally no production path that issues credentials or releases claims.
"""
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sync_ai.founder_access import founder_authorized
from user_accounts.models import AuditLog
from .models import CustomerHealthProfile
from .provider_budget import verified_period
from .usage_budget import INCLUDED_MICROS, UsageDenied, reserve_usage
from .workout_views import ACTIVE_WORKOUT_KEY

CLAIM_ACTION = "syncfit.live_voice.claim"
MAX_DURATION_SECONDS = 180
CONSENT_VERSION = "syncfit-live-voice-v1"


def _text(value, prefix):
    return isinstance(value, str) and value.startswith(prefix) and len(value) <= 128


def _provider_config_pin():
    values = tuple(getattr(settings, name, None) for name in (
        "HEALTH_REALTIME_AGENT_ID", "HEALTH_REALTIME_BRANCH_ID",
        "HEALTH_REALTIME_VERSION_ID",
    ))
    if not all(_text(value, prefix) for value, prefix in zip(values, ("agent_", "agtbrch_", "agtvrsn_"))):
        raise UsageDenied("Private realtime coach configuration is not verified.")
    return values


def _safe_config(provider):
    """Validate server-retrieved exact agent configuration, never client input.

    Config limits alone are insufficient proof. The separate server attestation
    must cover credential replay, duration enforcement and cost/retention.
    All provider data remains server-side; never return configuration to client.
    """
    if not isinstance(provider, dict):
        raise UsageDenied("Private realtime coach configuration is unavailable.")
    expected = _provider_config_pin()
    actual = tuple(provider.get(k) for k in ("agent_id", "branch_id", "version_id"))
    if actual != expected:
        raise UsageDenied("Private realtime coach version changed.")
    config = provider.get("config")
    if not isinstance(config, dict):
        raise UsageDenied("Private realtime coach configuration is unavailable.")
    auth = config.get("platform_settings.auth")
    privacy = config.get("platform_settings.privacy")
    limits = config.get("platform_settings.call_limits")
    conversation = config.get("conversation_config.conversation")
    prompt = config.get("conversation_config.agent.prompt")
    if not all(isinstance(item, dict) for item in (auth, privacy, limits, conversation, prompt)):
        raise UsageDenied("Private realtime coach configuration is incomplete.")
    duration = conversation.get("max_duration_seconds")
    file_input = conversation.get("file_input")
    persistent = conversation.get("persistent_sessions")
    if (auth.get("enable_auth") is not True
            or privacy.get("record_voice") is not False
            or privacy.get("zero_retention_mode") is not True
            or limits.get("agent_concurrency_limit") != 1
            or type(limits.get("daily_limit")) is not int
            or not 1 <= limits["daily_limit"] <= 5
            or limits.get("bursting_enabled") is not False
            or type(duration) is not int
            or not 1 <= duration <= MAX_DURATION_SECONDS
            or not isinstance(file_input, dict) or file_input.get("enabled") is not False
            or not isinstance(persistent, dict) or persistent.get("enabled") is not False
            or conversation.get("monitoring_enabled") is not False
            or not isinstance(prompt.get("tools"), list) or prompt["tools"]
            or not isinstance(prompt.get("tool_ids"), list) or prompt["tool_ids"]
            or not isinstance(prompt.get("mcp_server_ids"), list) or prompt["mcp_server_ids"]
            or not isinstance(prompt.get("native_mcp_server_ids"), list) or prompt["native_mcp_server_ids"]
            or not isinstance(prompt.get("built_in_tools"), dict)
            or any(key != "end_call" for key in prompt["built_in_tools"])):
        raise UsageDenied("Private realtime coach safety settings are not verified.")
    return duration


@transaction.atomic
def prepare_private_voice_claim(owner, *, session_id, request_id, consent_version, provider_snapshot):
    """Internal admission; no provider token mint, HTTP issue endpoint or replay.

    The caller must be trusted server code using authenticated provider reads.
    Initial pilot restricted to the immutable verified founder account, not
    client profile flags, email alone, or paid-plan claims. Complimentary
    access does not override the shared $2 spending cap.
    """
    if (getattr(settings, "HEALTH_REALTIME_PILOT_ENABLED", False) is not True
            or getattr(settings, "HEALTH_REALTIME_PROVIDER_CONTRACT_VERIFIED", False) is not True
            or getattr(settings, "HEALTH_PROVIDER_BUDGET_ENFORCEMENT", False) is not True):
        raise UsageDenied("Realtime coaching has not been activated.")
    if not founder_authorized(owner) or consent_version != CONSENT_VERSION:
        raise UsageDenied("Private realtime coaching or consent unavailable.")
    if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
        raise UsageDenied("A verified active workout is required.")
    try:
        key = UUID(request_id)
        if key.version != 4 or str(key) != request_id:
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise UsageDenied("A unique voice request identifier is required.") from None
    duration = _safe_config(provider_snapshot)
    max_micros = getattr(settings, "HEALTH_REALTIME_MAX_SESSION_MICROS", None)
    if type(max_micros) is not int or not 0 < max_micros <= INCLUDED_MICROS:
        raise UsageDenied("A verified realtime provider cost ceiling is required.")
    fresh_owner = get_user_model().objects.select_for_update().get(pk=owner.pk)
    if not founder_authorized(fresh_owner):
        raise UsageDenied("Private realtime coaching or consent unavailable.")
    profile = CustomerHealthProfile.objects.select_for_update().filter(user=fresh_owner).first()
    snapshot = profile.snapshot_json if profile and isinstance(profile.snapshot_json, dict) else {}
    active = snapshot.get(ACTIVE_WORKOUT_KEY)
    workout = active.get("session") if isinstance(active, dict) else None
    if (not isinstance(workout, dict) or workout.get("id") != session_id
            or workout.get("status") != "active" or workout.get("paused") is True):
        raise UsageDenied("A verified active workout is required.")
    # Across billing periods and devices retain ambiguous outstanding claims.
    # A client timer, disconnect or replay never authorizes another paid call.
    if AuditLog.objects.filter(actor=fresh_owner, action=CLAIM_ACTION).exists():
        raise UsageDenied("An unreconciled realtime voice request exists.")
    period_start, period_end = verified_period(fresh_owner)
    reservation, created = reserve_usage(
        user=fresh_owner, period_start=period_start, period_end=period_end,
        request_id=key, channel="speech", maximum_micros=max_micros,
    )
    if not created:
        raise UsageDenied("Voice request already exists.")
    claim = AuditLog.objects.create(actor=fresh_owner, action=CLAIM_ACTION, metadata={
        "workout_session_id": session_id, "request_id": str(key),
        "reservation_id": reservation.pk, "consent_version": CONSENT_VERSION,
        "max_duration_seconds": duration, "state": "reserved_not_connected",
    })
    return {"claim_id": claim.pk, "state": "reserved_not_connected"}


class HealthRealtimeVoiceReadinessView(APIView):
    """Read-only actual Health route; never mint a token or create a profile."""
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def get(self, request):
        return Response({
            "available": False,
            "status": "private_pilot_not_activated" if founder_authorized(request.user) else "not_available",
            "continuous_voice": False,
            "local_guidance_unchanged": True,
            "manual_logging_free": True,
            "microphone_requested": False,
        }, headers={"Cache-Control": "private, no-store"})
