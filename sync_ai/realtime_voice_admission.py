"""Private, unwired P0 session admission and conservative reservation.

No provider requests, HTTP route, audio recording or credential issuance here.
Until verified provider lifecycle/settlement exists, an outstanding claim blocks
another claim indefinitely. Do not expose this service to clients yet.
"""
import os
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from user_accounts.models import AuditLog

from .assist_pilot_budget import reserve_paid_tool
from .freelance_pilot_views import _founder_authorized

CLAIM_ACTION = "syncvoice.sandbox.session_claim"
ROLE = "CHIEF_OF_STAFF"
PROVIDER = "elevenlabs-realtime"


class SessionAdmissionDenied(RuntimeError):
    pass


def _validate_request_id(value):
    if not isinstance(value, str):
        raise SessionAdmissionDenied("A UUIDv4 request ID is required.")
    try:
        identifier = UUID(value)
    except ValueError:
        raise SessionAdmissionDenied("A UUIDv4 request ID is required.") from None
    if identifier.version != 4 or str(identifier) != value:
        raise SessionAdmissionDenied("A canonical UUIDv4 request ID is required.")
    return str(identifier)


def _configured_bound():
    # Operator-provided worst-case cost for a verified provider-enforced
    # duration, not a client estimate. This is not a proof of actual pricing.
    try:
        value = Decimal(os.environ["SYNCVOICE_SANDBOX_MAX_SESSION_USD"])
    except (KeyError, InvalidOperation):
        raise SessionAdmissionDenied("Voice cost bound is not configured.") from None
    if not value.is_finite() or value <= 0 or value.as_tuple().exponent < -2:
        raise SessionAdmissionDenied("Invalid voice cost bound.")
    return value


def prepare_sandbox_session(owner, *, consent, request_id):
    """Reserve once before any future provider call; never return credentials.

    Existing verified immutable founder identity and existing shared budget are
    reused. There is intentionally no client role/provider/price parameter.
    Callers must not treat a reservation as authorization to mint a token:
    provider auth, hard duration, retention, settlement and revocation gates
    are still required.
    """
    if os.getenv("SYNCVOICE_SANDBOX_ENABLED") != "true":
        raise SessionAdmissionDenied("Realtime voice is disabled.")
    if not _founder_authorized(owner) or consent is not True:
        raise SessionAdmissionDenied("Voice session is not authorized.")
    key = _validate_request_id(request_id)
    bound = _configured_bound()
    with transaction.atomic():
        # Recheck identity on a fresh row and serialize claims and budget use.
        fresh = get_user_model().objects.select_for_update().get(pk=owner.pk)
        if not _founder_authorized(fresh):
            raise SessionAdmissionDenied("Voice session is not authorized.")
        claims = AuditLog.objects.filter(actor=fresh, action=CLAIM_ACTION)
        if claims.exists():
            # Fail closed across billing periods and duplicate requests.
            # Never infer termination from a client timer or release on retry.
            raise SessionAdmissionDenied("An unreconciled voice session claim exists.")
        reservation = reserve_paid_tool(
            fresh, role=ROLE, provider=PROVIDER,
            operation_key="syncvoice:" + key, max_usd=bound,
        )
        if reservation.get("created") is not True:
            raise SessionAdmissionDenied("Voice reservation already exists.")
        event = AuditLog.objects.create(
            actor=fresh, action=CLAIM_ACTION,
            metadata={"request_id": key, "role": ROLE,
                      "reservation_id": reservation["reservation_id"],
                      "consent": True, "state": "reserved_not_connected"},
        )
        return {"claim_id": event.pk, "state": "reserved_not_connected"}
