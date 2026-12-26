"""Private, unwired SyncFit token/receipt broker contract.

The only transport is an injected *trusted server* adapter, never an HTTP
endpoint, browser-selected provider, or configured live network integration.
No actual provider call is present in this module. Every issuance attempt
is persisted before IO; a failure retains its claim and budget. Terminal
receipt observation is not permission to release budget or issue again.
"""
from dataclasses import dataclass, field
import re
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction

from sync_ai.founder_access import founder_authorized
from user_accounts.models import AuditLog
from .models import CustomerHealthProfile, HealthUsageReservation
from .realtime_voice_pilot import (
    CLAIM_ACTION, CONSENT_VERSION, prepare_private_voice_claim,
    _provider_config_pin, _safe_config,
)
from .usage_budget import UsageDenied
from .workout_views import ACTIVE_WORKOUT_KEY

ISSUE_ACTION = "syncfit.live_voice.issue_attempt"
BIND_ACTION = "syncfit.live_voice.conversation_bound"
TERMINAL_ACTION = "syncfit.live_voice.terminal_observed"


@dataclass(frozen=True)
class EphemeralCredential:
    conversation_id: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class TerminalReceipt:
    conversation_id: str
    provider_pin: tuple
    status: str
    duration_seconds: int
    # Adapter may only report an actual verified all-in USD micro amount, not
    # raw provider credits or a client estimate. No settlement yet.
    actual_micros: int


def _owner(owner):
    if not founder_authorized(owner):
        raise UsageDenied("Realtime coach account unavailable.")
    current = get_user_model().objects.select_for_update().get(pk=owner.pk)
    if not founder_authorized(current):
        raise UsageDenied("Realtime coach account unavailable.")
    return current


def _claim(owner, claim_id, *, active=False):
    claim = AuditLog.objects.filter(actor=owner, pk=claim_id, action=CLAIM_ACTION).first()
    if not claim:
        raise UsageDenied("Realtime coach claim unavailable.")
    meta = claim.metadata
    try:
        request_id = UUID(meta["request_id"])
    except (ValueError, TypeError, KeyError):
        raise UsageDenied("Realtime coach reservation unavailable.") from None
    reservation = HealthUsageReservation.objects.filter(
        pk=meta.get("reservation_id"), request_id=request_id,
        period__user=owner, channel="speech", settled_micros__isnull=True,
    ).first()
    if not reservation or meta.get("consent_version") != CONSENT_VERSION:
        raise UsageDenied("Realtime coach reservation unavailable.")
    if active:
        profile = CustomerHealthProfile.objects.select_for_update().filter(user=owner).first()
        snapshot = profile.snapshot_json if profile and isinstance(profile.snapshot_json, dict) else {}
        record = snapshot.get(ACTIVE_WORKOUT_KEY)
        workout = record.get("session") if isinstance(record, dict) else None
        if (not isinstance(workout, dict) or workout.get("id") != meta.get("workout_session_id")
                or workout.get("status") != "active" or workout.get("paused") is True):
            raise UsageDenied("Verified active workout changed.")
    return claim, reservation


@transaction.atomic
def _attempt(owner, claim_id, pin):
    current = _owner(owner)
    claim, _ = _claim(current, claim_id, active=True)
    if tuple(pin) != _provider_config_pin():
        raise UsageDenied("Realtime coach provider changed.")
    if AuditLog.objects.filter(actor=current, action=ISSUE_ACTION, metadata__claim_id=claim.pk).exists():
        raise UsageDenied("Realtime token issuance already attempted.")
    AuditLog.objects.create(actor=current, action=ISSUE_ACTION,
                           metadata={"claim_id":claim.pk,"provider_pin":list(pin)})


@transaction.atomic
def _bind(owner, claim_id, credential, pin):
    current = _owner(owner)
    claim, _ = _claim(current, claim_id, active=True)
    attempt = AuditLog.objects.filter(actor=current, action=ISSUE_ACTION, metadata__claim_id=claim.pk).first()
    if (not attempt or attempt.metadata.get("provider_pin") != list(pin)
            or tuple(pin) != _provider_config_pin()):
        raise UsageDenied("Realtime coach issuance binding unavailable.")
    if (not isinstance(credential, EphemeralCredential)
            or not isinstance(credential.conversation_id, str)
            or not re.fullmatch(r"conv_[A-Za-z0-9_-]{1,120}",credential.conversation_id)
            or not isinstance(credential.token,str) or not 1 <= len(credential.token) <= 16384):
        raise UsageDenied("Realtime coach credential unavailable.")
    if (AuditLog.objects.filter(action=BIND_ACTION,metadata__conversation_id=credential.conversation_id).exists()
            or AuditLog.objects.filter(actor=current,action=BIND_ACTION,metadata__claim_id=claim.pk).exists()):
        raise UsageDenied("Realtime coach conversation already used.")
    AuditLog.objects.create(actor=current,action=BIND_ACTION,metadata={
        "claim_id":claim.pk,"provider_pin":list(pin),"conversation_id":credential.conversation_id,
    })


def issue_private_credential(owner, *, session_id, request_id, consent_version, provider):
    """Server-only integration seam. No route imports this function.

    Adapter contract: read pinned config (no mint), mint one ephemeral credential.
    Call only after separate server-policy verification. No retries on ambiguous
    outcomes. Durable claim/attempt must commit before invoking external IO.
    """
    if transaction.get_connection().in_atomic_block:
        raise UsageDenied("Realtime issuance requires outermost server operation.")
    from django.conf import settings
    if (getattr(settings,"HEALTH_REALTIME_PILOT_ENABLED",False) is not True
            or getattr(settings,"HEALTH_REALTIME_PROVIDER_CONTRACT_VERIFIED",False) is not True
            or getattr(settings,"HEALTH_PROVIDER_BUDGET_ENFORCEMENT",False) is not True
            or not founder_authorized(owner) or consent_version != CONSENT_VERSION):
        raise UsageDenied("Realtime voice is not activated.")
    pin = _provider_config_pin()
    try:
        snapshot = provider.read_config(pin)
    except Exception:
        raise UsageDenied("Realtime coach configuration unavailable.") from None
    _safe_config(snapshot)
    claim_id = prepare_private_voice_claim(owner,session_id=session_id,request_id=request_id,
        consent_version=consent_version,provider_snapshot=snapshot)["claim_id"]
    _attempt(owner,claim_id,pin)
    try:
        credential=provider.mint_credential(pin)
    except Exception:
        raise UsageDenied("Realtime issuance outcome unconfirmed.") from None
    _bind(owner,claim_id,credential,pin)
    return claim_id,credential


@transaction.atomic
def _receipt_binding(owner,claim_id):
    current=_owner(owner)
    claim,_=_claim(current,claim_id)
    binding=AuditLog.objects.filter(actor=current,action=BIND_ACTION,metadata__claim_id=claim.pk).first()
    if not binding:
        raise UsageDenied("Realtime conversation binding unavailable.")
    return binding.metadata["conversation_id"],tuple(binding.metadata["provider_pin"])


def observe_terminal_receipt(owner, *, claim_id, provider):
    """Read the stored provider conversation, not a client-supplied ID.

    Verified terminal metadata is recorded once; cost ceiling stays reserved
    until the actual provider's receipt/currency/retention contract is proven.
    """
    if transaction.get_connection().in_atomic_block:
        raise UsageDenied("Receipt observation requires outermost server operation.")
    cid,pin=_receipt_binding(owner,claim_id)
    try:
        receipt=provider.read_terminal_receipt(cid,pin)
    except Exception:
        raise UsageDenied("Realtime receipt unavailable.") from None
    with transaction.atomic():
        current=_owner(owner)
        claim,reservation=_claim(current,claim_id)
        if (not isinstance(receipt,TerminalReceipt) or receipt.conversation_id!=cid
                or receipt.provider_pin!=pin or receipt.status not in ("done","failed")
                or type(receipt.duration_seconds) is not int
                or not 0 <= receipt.duration_seconds <= claim.metadata["max_duration_seconds"]
                or type(receipt.actual_micros) is not int
                or not 0 <= receipt.actual_micros <= reservation.reserved_micros):
            raise UsageDenied("Realtime receipt identity or verified bound unavailable.")
        data={"claim_id":claim.pk,"conversation_id":cid,"provider_pin":list(pin),
              "status":receipt.status,"duration_seconds":receipt.duration_seconds,
              "actual_micros":receipt.actual_micros,"budget_released":False}
        previous=AuditLog.objects.filter(actor=current,action=TERMINAL_ACTION,metadata__claim_id=claim.pk).first()
        if previous and previous.metadata!=data:
            raise UsageDenied("Conflicting realtime receipt.")
        if not previous:
            AuditLog.objects.create(actor=current,action=TERMINAL_ACTION,metadata=data)
    return {"state":"terminal_observed","budget_released":False}
