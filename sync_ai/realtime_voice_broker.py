"""Internal voice lifecycle wiring; not exposed by HTTP.

Persist an issuance attempt before the provider call, bind the returned
conversation to the owner's reservation before returning its credential, and
retain all claims on ambiguity. Never persist a bearer token or transcript.
No retry, re-admission, or refund until provider expiry/replay and billing
semantics have been verified in an isolated deployment.
"""
import os

from django.contrib.auth import get_user_model
from django.db import transaction
from user_accounts.models import AuditLog

from .assist_pilot_budget import RESERVATION_ACTION
from .realtime_voice import mint_sandbox_sydney_credential, RealtimeVoiceUnavailable
from .realtime_voice_admission import (
    CLAIM_ACTION, ROLE, PROVIDER, SessionAdmissionDenied, prepare_sandbox_session,
)
from .realtime_voice_receipt import read_terminal_receipt
from .freelance_pilot_views import _founder_authorized

ISSUANCE_ACTION = "syncvoice.sandbox.issuance_attempt"
BINDING_ACTION = "syncvoice.sandbox.conversation_binding"
TERMINAL_ACTION = "syncvoice.sandbox.terminal_observed"


def _locked_owner(owner):
    if not _founder_authorized(owner):
        raise SessionAdmissionDenied("Voice session is not authorized.")
    fresh = get_user_model().objects.select_for_update().get(pk=owner.pk)
    if not _founder_authorized(fresh):
        raise SessionAdmissionDenied("Voice session is not authorized.")
    return fresh


def _claim(owner, claim_id):
    claim = AuditLog.objects.filter(actor=owner, action=CLAIM_ACTION, pk=claim_id).first()
    if not claim:
        raise SessionAdmissionDenied("Voice claim unavailable.")
    m = claim.metadata
    reservation = AuditLog.objects.filter(
        actor=owner, action=RESERVATION_ACTION, pk=m.get("reservation_id"),
    ).first()
    if (not reservation or m.get("consent") is not True or m.get("role") != ROLE
            or reservation.metadata.get("role") != ROLE
            or reservation.metadata.get("provider") != PROVIDER
            or reservation.metadata.get("operation_key") != "syncvoice:" + m.get("request_id", "")
            or type(reservation.metadata.get("reserved_cents")) is not int
            or reservation.metadata["reserved_cents"] <= 0):
        raise SessionAdmissionDenied("Voice reservation unavailable.")
    return claim


@transaction.atomic
def _record_issuance(owner, claim_id):
    fresh = _locked_owner(owner)
    claim = _claim(fresh, claim_id)
    if AuditLog.objects.filter(actor=fresh, action=ISSUANCE_ACTION, metadata__claim_id=claim.pk).exists():
        raise SessionAdmissionDenied("Voice issuance already attempted.")
    AuditLog.objects.create(actor=fresh, action=ISSUANCE_ACTION,
                            metadata={"claim_id": claim.pk})


@transaction.atomic
def _bind(owner, claim_id, credential):
    fresh = _locked_owner(owner)
    claim = _claim(fresh, claim_id)
    from re import fullmatch
    cid = credential.conversation_id
    if not isinstance(cid, str) or not fullmatch(r"conv_[A-Za-z0-9_-]{1,120}", cid):
        raise RealtimeVoiceUnavailable("Invalid conversation binding.")
    if not AuditLog.objects.filter(actor=fresh, action=ISSUANCE_ACTION,
                                   metadata__claim_id=claim.pk).exists():
        raise SessionAdmissionDenied("Voice issuance not recorded.")
    if (AuditLog.objects.filter(action=BINDING_ACTION, metadata__conversation_id=cid).exists()
            or AuditLog.objects.filter(actor=fresh, action=BINDING_ACTION,
                                       metadata__claim_id=claim.pk).exists()):
        raise SessionAdmissionDenied("Voice conversation already bound.")
    AuditLog.objects.create(actor=fresh, action=BINDING_ACTION,
                            metadata={"claim_id": claim.pk, "conversation_id": cid})


def issue_reserved_credential(owner, *, consent, request_id):
    """Internal integration seam, still forbidden as a production endpoint."""
    if os.getenv("SYNCVOICE_SANDBOX_BROKER_ENABLED") != "true":
        raise SessionAdmissionDenied("Voice broker is disabled.")
    # Durable commits must precede provider IO and credential delivery.
    if transaction.get_connection().in_atomic_block:
        raise SessionAdmissionDenied("Voice issuance requires an outermost service call.")
    claim_id = prepare_sandbox_session(owner, consent=consent, request_id=request_id)["claim_id"]
    _record_issuance(owner, claim_id)
    credential = mint_sandbox_sydney_credential()
    _bind(owner, claim_id, credential)
    return claim_id, credential


@transaction.atomic
def _bound_conversation(owner, claim_id):
    fresh = _locked_owner(owner)
    claim = _claim(fresh, claim_id)
    row = AuditLog.objects.filter(actor=fresh, action=BINDING_ACTION,
                                  metadata__claim_id=claim.pk).first()
    if not row:
        raise SessionAdmissionDenied("No verified provider binding.")
    return row.metadata["conversation_id"]


def observe_terminal_session(owner, *, claim_id):
    """Provider observation only; full budget remains reserved."""
    if transaction.get_connection().in_atomic_block:
        raise SessionAdmissionDenied("Receipt observation requires an outermost service call.")
    conversation_id = _bound_conversation(owner, claim_id)
    receipt = read_terminal_receipt(conversation_id)
    if receipt.conversation_id != conversation_id:
        raise RealtimeVoiceUnavailable("Receipt binding mismatch.")
    with transaction.atomic():
        fresh = _locked_owner(owner)
        _claim(fresh, claim_id)
        if not AuditLog.objects.filter(actor=fresh, action=TERMINAL_ACTION,
                                       metadata__claim_id=claim_id).exists():
            AuditLog.objects.create(actor=fresh, action=TERMINAL_ACTION, metadata={
                "claim_id": claim_id, "conversation_id": conversation_id,
                "status": receipt.status, "duration_seconds": receipt.duration_seconds,
                "reported_fiat": str(receipt.reported_fiat),
                "budget_released": False,
            })
    return {"state": "terminal_observed", "budget_released": False}
