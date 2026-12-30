"""Pilot-only privacy policy; no outreach or external service calls.

Candidate time limits require approval before activating intake or cleanup.
"""
import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from sync_ai.founder_access import founder_authorized, get_verified_founder
from user_accounts.models.platform_pilot_interest import (
    PilotInterest, PilotInterestSuppression, PilotInterestRateBucket, PilotInterestPrivacyReceipt,
    PilotPrivacyChallenge, PilotPrivacyRequest,
)

PILOT_TTL = timedelta(days=90)
MARKETING_TTL = timedelta(days=365)
SUPPRESSION_TTL = timedelta(days=365)
BUCKET_TTL = timedelta(hours=48)
RECEIPT_TTL = timedelta(days=365)


class PrivacyUnavailable(Exception):
    pass


def privacy_key():
    key = getattr(settings, "SYNCWORKS_PILOT_INTEREST_SUPPRESSION_KEY", "")
    if not isinstance(key, str) or len(key.strip()) < 32:
        raise PrivacyUnavailable("Stable private suppression key required.")
    return key.encode("utf-8")


def privacy_ready():
    try:
        privacy_key()
    except PrivacyUnavailable:
        return False
    return getattr(settings, "SYNCWORKS_PILOT_INTEREST_PRIVACY_APPROVED", False) is True


def retention_ready():
    return privacy_ready() and getattr(settings, "SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED", False) is True


def locked_founder():
    """Call inside an atomic block; serializes the small pilot's contact mutations."""
    founder = get_verified_founder()
    if not founder:
        raise PrivacyUnavailable("Verified founder unavailable.")
    row = get_user_model().objects.select_for_update().filter(pk=founder.pk).first()
    if not founder_authorized(row):
        raise PrivacyUnavailable("Verified founder unavailable.")
    return row


def email_key(email):
    return hmac.new(privacy_key(), ("syncworks-pilot-email-v1:" + email.strip().lower()).encode("utf-8"), hashlib.sha256).hexdigest()


def suppressed_scopes(email, at):
    row = PilotInterestSuppression.objects.filter(email_key=email_key(email)).first()
    return (
        bool(row and row.pilot_until and row.pilot_until > at),
        bool(row and row.marketing_until and row.marketing_until > at),
    )


def suppress_digest(digest, *, pilot, marketing, at):
    if not digest or len(digest) != 64:
        raise PrivacyUnavailable("Invalid suppression key.")
    row, _ = PilotInterestSuppression.objects.get_or_create(email_key=digest)
    until = at + SUPPRESSION_TTL
    if pilot:
        row.pilot_until = max(filter(None, (row.pilot_until, until)))
    if marketing:
        row.marketing_until = max(filter(None, (row.marketing_until, until)))
    row.save(update_fields=["pilot_until", "marketing_until", "updated_at"])


def contact_state(row, at):
    """Effective scope gates are time-bounded even when the sweep has not run."""
    pilot_expires = row.consented_at + PILOT_TTL
    marketing_expires = row.marketing_consented_at + MARKETING_TTL if row.marketing_consented_at else None
    return {
        "pilot_contact_active": bool(row.pilot_contact_allowed and not row.pilot_withdrawn_at and row.stage != "CLOSED" and at < pilot_expires),
        "marketing_contact_active": bool(row.marketing_opt_in and not row.marketing_withdrawn_at and marketing_expires and at < marketing_expires),
        "pilot_expires_at": pilot_expires,
        "marketing_expires_at": marketing_expires,
    }


def end_pilot(row, at, *, withdrawal):
    row.pilot_contact_allowed = False
    if withdrawal and not row.pilot_withdrawn_at:
        row.pilot_withdrawn_at = at
    row.next_follow_up_at = None
    row.stage = "CLOSED"
    # Marketing needs only deliverable email; scrub optional pilot-only details.
    row.name = row.company = row.locality = row.campaign = ""


def end_marketing(row, at, *, withdrawal):
    row.marketing_opt_in = False
    if withdrawal and not row.marketing_withdrawn_at:
        row.marketing_withdrawn_at = at


def apply_verified_scope(digest, matching, action, at):
    """Locked founder-reviewed scope; matching rows have already been identified."""
    if action not in ("WITHDRAW_PILOT", "WITHDRAW_MARKETING", "ERASE"):
        raise PrivacyUnavailable("Unsupported privacy action.")
    count = len(matching)
    pilot = action in ("WITHDRAW_PILOT", "ERASE")
    marketing = action in ("WITHDRAW_MARKETING", "ERASE")
    suppress_digest(digest, pilot=pilot, marketing=marketing, at=at)
    for row in matching:
        if action == "ERASE":
            row.delete()
            continue
        if pilot:
            end_pilot(row, at, withdrawal=True)
        if marketing:
            end_marketing(row, at, withdrawal=True)
        state = contact_state(row, at)
        if not state["pilot_contact_active"] and not state["marketing_contact_active"]:
            row.delete()
        else:
            row.save()
    receipt = PilotInterestPrivacyReceipt.objects.create(action=action, affected=count)
    return {"receipt_id": receipt.pk, "affected": count, "action": action}


def apply_verified_privacy_request(pk, email, action, actor):
    """Founder attests they verified requester identity; never inferred verification."""
    privacy_key()
    if not founder_authorized(actor):
        raise PrivacyUnavailable("Verified founder unavailable.")
    now = timezone.now()
    with transaction.atomic():
        founder = locked_founder()
        if str(founder.pk) != str(actor.pk):
            raise PrivacyUnavailable("Verified founder mismatch.")
        targets = PilotInterest.objects.select_for_update().filter(email=email)
        if pk is not None:
            targets = targets.filter(pk=pk)
        target = targets.first()
        if not target:
            return None
        matching = list(PilotInterest.objects.select_for_update().filter(email=target.email))
        return apply_verified_scope(email_key(target.email), matching, action, now)


def purge_old_buckets(at, *, limit=100):
    ids = list(PilotInterestRateBucket.objects.filter(started_at__lt=at - BUCKET_TTL).order_by("started_at").values_list("pk", flat=True)[:limit])
    if ids:
        PilotInterestRateBucket.objects.filter(pk__in=ids, started_at__lt=at - BUCKET_TTL).delete()


def retention_sweep(*, apply=False, at=None, limit=500):
    """Count-only dry-run by default; bounded jobs explicitly enabled before apply."""
    at = at or timezone.now()
    if not 1 <= limit <= 500:
        raise ValueError("limit must be 1–500")
    # Repeated scheduled runs can process a backlog without touching other modules.
    due = PilotInterest.objects.filter(
        Q(pilot_contact_allowed=True, consented_at__lte=at - PILOT_TTL)
        | Q(marketing_opt_in=True, marketing_consented_at__lte=at - MARKETING_TTL)
        | Q(marketing_opt_in=True, marketing_consented_at__isnull=True)
        | Q(pilot_contact_allowed=False, marketing_opt_in=False)
        | Q(stage="CLOSED", marketing_opt_in=False)
        | Q(stage="CLOSED", pilot_contact_allowed=True)
    ).order_by("pk")
    expired_suppression = PilotInterestSuppression.objects.filter(
        (Q(pilot_until__lte=at) | Q(pilot_until__isnull=True))
        & (Q(marketing_until__lte=at) | Q(marketing_until__isnull=True))
    ).order_by("pk")
    expired_buckets = PilotInterestRateBucket.objects.filter(started_at__lt=at - BUCKET_TTL).order_by("pk")
    expired_receipts = PilotInterestPrivacyReceipt.objects.filter(created_at__lt=at - RECEIPT_TTL).order_by("pk")
    expired_challenges = PilotPrivacyChallenge.objects.filter(created_at__lt=at - BUCKET_TTL).order_by("pk")
    expired_request_receipts = PilotPrivacyRequest.objects.filter(status="HANDLED", handled_at__lt=at-RECEIPT_TTL).order_by("pk")
    pending_review = PilotPrivacyRequest.objects.filter(status="PENDING", verified_at__lt=at-timedelta(days=7)).count()
    if not apply:
        return {"dry_run": True, "due_contacts": due.count(), "expired_suppressions": expired_suppression.count(), "expired_buckets": expired_buckets.count(), "expired_receipts": expired_receipts.count(), "expired_challenges": expired_challenges.count(), "expired_request_receipts": expired_request_receipts.count(), "pending_review_over_7_days": pending_review}
    if not retention_ready():
        raise PrivacyUnavailable("Retention application not enabled.")
    result = {"dry_run": False, "erased": 0, "reduced": 0}
    with transaction.atomic():
        locked_founder()
        for row in due.select_for_update()[:limit]:
            state = contact_state(row, at)
            if not state["pilot_contact_active"] and not state["marketing_contact_active"]:
                row.delete()
                result["erased"] += 1
                continue
            if not state["pilot_contact_active"]:
                end_pilot(row, at, withdrawal=False)
            if not state["marketing_contact_active"]:
                end_marketing(row, at, withdrawal=False)
            row.save()
            result["reduced"] += 1
        for name, qs in (("expired_suppressions", expired_suppression), ("expired_buckets", expired_buckets), ("expired_receipts", expired_receipts), ("expired_challenges", expired_challenges), ("expired_request_receipts", expired_request_receipts)):
            ids = list(qs.values_list("pk", flat=True)[:limit])
            qs.filter(pk__in=ids).delete()
            result[name] = len(ids)
        result["pending_review_over_7_days"] = pending_review
        PilotInterestPrivacyReceipt.objects.create(action="RETENTION", affected=result["erased"] + result["reduced"])
    return result
