"""Verified pilot privacy requests. No account creation, CRM import or outreach.

The separate default-off delivery flag uses the already approved transactional
SMTP transport only, not personal or business Outlook OAuth. Tests mock delivery.
"""
import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from email.utils import parseaddr

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from sync_ai.founder_access import founder_authorized
from user_accounts.models.platform_pilot_interest import (
    PilotInterest, PilotInterestRateBucket, PilotInterestSuppression,
    PilotPrivacyChallenge, PilotPrivacyRequest, PilotInterestPrivacyReceipt,
)
from user_accounts.services.registration_mail import mail_configured
from user_accounts.services.pilot_interest_privacy import (
    BUCKET_TTL, PrivacyUnavailable, privacy_key, email_key, locked_founder,
    apply_verified_scope, purge_old_buckets,
)

ACTIONS = ("ACCESS", "WITHDRAW_PILOT", "WITHDRAW_MARKETING", "ERASE")
CHALLENGE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 6


class RequestThrottled(Exception):
    pass


def request_channel_ready():
    sender = getattr(settings, "SYNCWORKS_PILOT_PRIVACY_FROM_EMAIL", "")
    try:
        validate_email(parseaddr(sender)[1])
        privacy_key()
    except (ValidationError, PrivacyUnavailable, TypeError):
        return False
    return (
        getattr(settings, "SYNCWORKS_PILOT_PRIVACY_VERIFICATION_ENABLED", False) is True
        and mail_configured()
    )


def _digest(value):
    return hmac.new(privacy_key(), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _take_quota(namespace, identifier, limit, at):
    """Caller holds the founder lock. Only HMAC hourly buckets are retained."""
    hour = at.replace(minute=0, second=0, microsecond=0)
    key = _digest(f"pilot-privacy-quota-v1:{namespace}:{hour.isoformat()}:{identifier}")
    bucket, _ = PilotInterestRateBucket.objects.get_or_create(key=key, defaults={"started_at":hour})
    bucket = PilotInterestRateBucket.objects.select_for_update().get(pk=bucket.pk)
    if bucket.count >= limit:
        return False
    bucket.count += 1
    bucket.save(update_fields=["count"])
    return True


def _consume_global_peer(namespace, peer, at):
    if not _take_quota(namespace, "global", 60, at) or not _take_quota(namespace, "peer:"+peer[:64], 12, at):
        raise RequestThrottled()


def _eligible_for_verification(digest, at):
    if PilotInterest.objects.filter(email_key=digest).exists():
        return True
    row=PilotInterestSuppression.objects.filter(email_key=digest).first()
    return bool(row and ((row.pilot_until and row.pilot_until>at) or (row.marketing_until and row.marketing_until>at)))


def send_privacy_code(email, code):
    """One approved transactional verification attempt. No account or marketing copy."""
    if not request_channel_ready():
        return False
    try:
        accepted=send_mail(
            subject="Your SyncWorks pilot privacy verification code",
            message=f"Your code for the pilot privacy request is {code}. It expires in 10 minutes. This does not create an account or change your data. If you did not request it, ignore this message. Never share your code.",
            from_email=settings.SYNCWORKS_PILOT_PRIVACY_FROM_EMAIL,
            recipient_list=[email], fail_silently=False,
        )
        return accepted == 1
    except Exception:
        return False


def start_verification(email, action, peer):
    if action not in ACTIONS or not request_channel_ready():
        raise PrivacyUnavailable("Privacy verification is not available.")
    at=timezone.now()
    digest=email_key(email)
    challenge_id=uuid.uuid4()
    code=None
    with transaction.atomic():
        locked_founder()
        _consume_global_peer("start",peer,at)
        # Per email limit also returns generic receipt so callers cannot infer prior records.
        if _take_quota("start","email:"+digest,3,at) and _eligible_for_verification(digest,at):
            code=f"{secrets.randbelow(1_000_000):06d}"
            PilotPrivacyChallenge.objects.filter(email_key=digest,action=action,consumed_at__isnull=True).update(consumed_at=at)
            PilotPrivacyChallenge.objects.create(challenge_id=challenge_id,email_key=digest,action=action,
                code_key=_digest(f"pilot-privacy-code-v1:{challenge_id}:{code}"),expires_at=at+CHALLENGE_TTL)
        purge_old_buckets(at)
        stale_ids=list(PilotPrivacyChallenge.objects.filter(created_at__lt=at-BUCKET_TTL).order_by("pk").values_list("pk",flat=True)[:100])
        if stale_ids:
            PilotPrivacyChallenge.objects.filter(pk__in=stale_ids).delete()
    # Never retain raw code/email in a row, or retry ambiguous delivery.
    if code and send_privacy_code(email,code):
        PilotPrivacyChallenge.objects.filter(challenge_id=challenge_id,consumed_at__isnull=True).update(delivery_accepted_at=timezone.now())
    return challenge_id


def verify_request(email, challenge_id, code, peer):
    at=timezone.now()
    digest=email_key(email)
    with transaction.atomic():
        locked_founder()
        _consume_global_peer("verify",peer,at)
        row=PilotPrivacyChallenge.objects.select_for_update().filter(challenge_id=challenge_id).first()
        if not row or row.consumed_at or row.expires_at <= at or not row.delivery_accepted_at or row.attempt_count>=MAX_ATTEMPTS:
            return None
        correct_email=hmac.compare_digest(row.email_key,digest)
        correct_code=hmac.compare_digest(row.code_key,_digest(f"pilot-privacy-code-v1:{challenge_id}:{code}"))
        if not (correct_email and correct_code):
            row.attempt_count+=1
            if row.attempt_count>=MAX_ATTEMPTS:
                row.consumed_at=at
            row.save(update_fields=["attempt_count","consumed_at"])
            return None
        row.consumed_at=at
        row.save(update_fields=["consumed_at"])
        review,_=PilotPrivacyRequest.objects.get_or_create(email_key=digest,action=row.action,status="PENDING")
        return review.request_id


def request_status(request_id, peer):
    at=timezone.now()
    with transaction.atomic():
        locked_founder()
        _consume_global_peer("status",peer,at)
        row=PilotPrivacyRequest.objects.filter(request_id=request_id).first()
        if not row:
            return None
        return "HANDLED" if row.status=="HANDLED" else "PENDING_REVIEW"


def founder_resolve_request(actor, request_id, action, *, access_handled_confirmed=False):
    """Process only the verified request's scope; ACCESS is separate manual review."""
    if not founder_authorized(actor):
        raise PrivacyUnavailable("Verified founder unavailable.")
    if action not in ACTIONS:
        raise ValueError("Unsupported privacy scope.")
    at=timezone.now()
    with transaction.atomic():
        founder=locked_founder()
        if founder.pk!=actor.pk:
            raise PrivacyUnavailable("Verified founder mismatch.")
        row=PilotPrivacyRequest.objects.select_for_update().filter(request_id=request_id).first()
        if not row:
            return None
        if row.action!=action or row.status!="PENDING":
            raise ValueError("Request scope or status changed. Refresh before proceeding.")
        matching=list(PilotInterest.objects.select_for_update().filter(email_key=row.email_key))
        if action=="ACCESS":
            # No payload disclosed here or emailed. The founder must attest
            # the separate access response was safely completed elsewhere.
            if not access_handled_confirmed:
                raise ValueError("Complete and confirm the separate verified access response first.")
            receipt=PilotInterestPrivacyReceipt.objects.create(action="ACCESS_REVIEW",affected=len(matching))
            result={"receipt_id":receipt.pk,"action":"ACCESS","affected":len(matching)}
        else:
            result=apply_verified_scope(row.email_key,matching,action,at)
        row.status="HANDLED"
        row.email_key=""
        row.handled_at=at
        row.save(update_fields=["status","email_key","handled_at"])
        return result
