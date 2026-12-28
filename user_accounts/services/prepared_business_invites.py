"""Recipient-bound, short-lived onboarding preparation, not account provisioning."""
import hashlib
import re
import secrets
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError, PermissionDenied
from user_accounts.models import PlatformBusinessProspect, PlatformProspectActivity, PreparedBusinessInvite, EmailVerificationChallenge
from sync_ai.founder_access import founder_authorized

ORIGIN="https://syncworksapp.com"
INVALID="Prepared business link is unavailable. You can continue with standard signup."

def normalize_email(value):return str(value or "").strip().lower()
def digest(value):return hashlib.sha256(value.encode("utf-8")).hexdigest()
def _token_hash(token):
    if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token):raise ValidationError(INVALID)
    return digest(token)

@transaction.atomic
def prepare_invite(*,founder,prospect_id,expected_email):
    if not founder_authorized(founder):raise PermissionDenied("Verified founder access required.")
    prospect=PlatformBusinessProspect.objects.select_for_update().filter(pk=prospect_id).first()
    if not prospect or not prospect.email or normalize_email(expected_email)!=normalize_email(prospect.email):raise ValidationError("Confirm the prospect's current email before preparing a link.")
    if prospect.linked_business_id or prospect.status in ("WON","LOST") or get_user_model().objects.filter(email__iexact=prospect.email).exists():raise ValidationError("This contact already has an account or closed prospect. Use the existing account or generic signup help.")
    now=timezone.now()
    PreparedBusinessInvite.objects.filter(prospect=prospect,revoked_at__isnull=True,claimed_at__isnull=True).update(revoked_at=now)
    token=secrets.token_urlsafe(32)
    invite=PreparedBusinessInvite.objects.create(prospect=prospect,token_hash=_token_hash(token),intended_email_hash=digest(normalize_email(prospect.email)),expires_at=now+timedelta(hours=72),created_by=founder)
    PlatformProspectActivity.objects.create(prospect=prospect,kind=PlatformProspectActivity.Kind.STATUS,subject="Prepared secure signup link",body="Recipient-bound link prepared; no email sent or account created.",created_by=founder)
    return {"share_url":ORIGIN+"/register?role=business#prepared="+token,"expires_at":invite.expires_at.isoformat(),"sent":False}

@transaction.atomic
def revoke_invite(*,founder,prospect_id):
    if not founder_authorized(founder):raise PermissionDenied("Verified founder access required.")
    prospect=PlatformBusinessProspect.objects.select_for_update().filter(pk=prospect_id).first()
    if not prospect:raise ValidationError("Prospect unavailable.")
    revoked=PreparedBusinessInvite.objects.filter(prospect=prospect,revoked_at__isnull=True,claimed_at__isnull=True).update(revoked_at=timezone.now())
    if revoked:PlatformProspectActivity.objects.create(prospect=prospect,kind=PlatformProspectActivity.Kind.STATUS,subject="Prepared signup link revoked",body="Unused prepared link revoked.",created_by=founder)
    return {"revoked":bool(revoked)}

def _lookup(token,email,lock=False):
    key=_token_hash(token)
    hint=PreparedBusinessInvite.objects.filter(token_hash=key).values("id","prospect_id").first()
    if not hint:raise ValidationError(INVALID)
    prospects=PlatformBusinessProspect.objects.select_for_update() if lock else PlatformBusinessProspect.objects
    prospect=prospects.filter(pk=hint["prospect_id"]).first()
    invites=PreparedBusinessInvite.objects.select_for_update() if lock else PreparedBusinessInvite.objects
    invite=invites.filter(pk=hint["id"],token_hash=key).first()
    email=normalize_email(email)
    if not invite or not prospect or invite.revoked_at or invite.claimed_at or invite.expires_at<=timezone.now() or prospect.linked_business_id or prospect.status in ("WON","LOST") or not email or normalize_email(prospect.email)!=email or not secrets.compare_digest(invite.intended_email_hash,digest(email)):
        raise ValidationError(INVALID)
    return invite,prospect

def _prefill(prospect):
    return {"business_name":prospect.company_name,"business_email":normalize_email(prospect.email),"phone":prospect.phone}

@transaction.atomic
def resolve_invite(*,token,email,proof,consent):
    if consent is not True:raise ValidationError("Confirm that you want to review these prepared details.")
    from user_accounts.serializers.auth import _validate_registration_proof
    email=normalize_email(email)
    payload=_validate_registration_proof(proof=proof,email=email)
    challenge=EmailVerificationChallenge.objects.filter(public_id=payload.get("challenge_id"),email__iexact=email,purpose=EmailVerificationChallenge.PURPOSE_REGISTER,verified_at__isnull=False,consumed_at__isnull=True).first()
    if not challenge:raise ValidationError(INVALID)
    _,prospect=_lookup(token,email,lock=True)
    return {"prefill":_prefill(prospect),"consent_required":True}

def claim_invite(*,token,user,challenge,consent):
    # Called in the existing atomic, verified registration transaction.
    if consent is not True or not user.email_verified or user.is_test_account or not challenge or not challenge.consumed_at or normalize_email(challenge.email)!=normalize_email(user.email):raise ValidationError(INVALID)
    invite,prospect=_lookup(token,user.email,lock=True)
    invite.claimed_by=user;invite.claimed_at=timezone.now();invite.save(update_fields=["claimed_by","claimed_at"])
    PlatformProspectActivity.objects.create(prospect=prospect,kind=PlatformProspectActivity.Kind.STATUS,subject="Verified prepared signup claimed",body="Recipient verified their email and created their own account. Business creation remains a separate explicit step.",created_by=invite.created_by)
    return True

def claimed_prefill(user):
    if not user.is_authenticated or not user.is_active or not user.email_verified or user.is_test_account:return None
    invite=PreparedBusinessInvite.objects.filter(claimed_by=user,claimed_at__isnull=False,revoked_at__isnull=True,expires_at__gt=timezone.now()).select_related("prospect").first()
    if not invite or invite.prospect.linked_business_id or normalize_email(invite.prospect.email)!=normalize_email(user.email) or not secrets.compare_digest(invite.intended_email_hash,digest(normalize_email(user.email))):return None
    return _prefill(invite.prospect)
