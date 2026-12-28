"""Verified registration transactional email receipts. No marketing or credentials.
Audit events are serialized by the immutable account row; there is at most one attempt per kind.
Ambiguous transport failures are never automatically retried, to avoid duplicate messages.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail, get_connection
from django.db import transaction
from datetime import timezone
from user_accounts.models import AuditLog, EmailVerificationChallenge
from sync_ai.founder_access import founder_authorized, get_verified_founder, PILOT_EMAIL

CONFIG_ACTION="registration.signup_alert.preference"
MAIL_ACTION="registration.transactional_mail"
LOGIN_URL="https://syncworksapp.com/login"
GODMODE_URL="https://syncworksapp.com/platform"

def mail_configured():
    return bool(str(getattr(settings,"EMAIL_BACKEND","")).endswith("smtp.EmailBackend") and getattr(settings,"EMAIL_HOST","") and getattr(settings,"DEFAULT_FROM_EMAIL","") and getattr(settings,"EMAIL_HOST_USER","") and getattr(settings,"EMAIL_HOST_PASSWORD",""))

def signup_alert_enabled(founder):
    if not founder_authorized(founder):return False
    event=AuditLog.objects.filter(actor=founder,action=CONFIG_ACTION).order_by("-id").first()
    return bool(event and event.metadata.get("enabled") is True)

def signup_alert_status(founder):
    latest=AuditLog.objects.filter(action=MAIL_ACTION,metadata__kind="FOUNDER_ALERT").order_by("-id").first() if founder_authorized(founder) else None
    return {"enabled":signup_alert_enabled(founder),"recipient":PILOT_EMAIL,"provider_configured":mail_configured(),"delivery_verified":False,"expires_at":None,
        "last_attempt_status":latest.metadata.get("state") if latest else None,"last_attempt_at":latest.created_at.isoformat() if latest else None}

def record_signup_alert(founder,enabled):
    if not founder_authorized(founder) or type(enabled) is not bool:return False
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=founder.pk)
        if signup_alert_enabled(founder)!=enabled:
            AuditLog.objects.create(actor=founder,action=CONFIG_ACTION,metadata={"enabled":enabled})
    return True

def _events(user,kind):
    return AuditLog.objects.filter(actor=user,action=MAIL_ACTION,metadata__kind=kind)

def _record(user,kind,state,challenge_pk=None):
    return AuditLog.objects.create(actor=user,action=MAIL_ACTION,metadata={"kind":kind,"state":state,"challenge_pk":challenge_pk})

def _eligible(user,challenge):
    return bool(user.is_active and user.email_verified and not user.is_test_account and user.registration_source!="INTERNAL" and challenge and challenge.purpose==EmailVerificationChallenge.PURPOSE_REGISTER and challenge.verified_at and challenge.consumed_at and challenge.email.strip().lower()==user.email.strip().lower())

def _deliver_once(user_id,kind,challenge_pk):
    User=get_user_model()
    with transaction.atomic():
        user=User.objects.select_for_update().filter(pk=user_id).first()
        if not user:return
        prior=_events(user,kind).order_by("-id").first()
        if not prior or prior.metadata.get("state")!="QUEUED":return
        challenge=EmailVerificationChallenge.objects.filter(pk=challenge_pk).first()
        if not _eligible(user,challenge):_record(user,kind,"SUPPRESSED",challenge_pk);return
        if kind=="FOUNDER_ALERT":
            founder=get_verified_founder()
            if not signup_alert_enabled(founder):_record(user,kind,"SUPPRESSED",challenge_pk);return
            recipient=founder.email
            subject="SyncWorks: new verified registration"
            body="A new verified account registered at "+user.date_joined.astimezone(timezone.utc).isoformat()+".\n\nReview your private platform directory: "+GODMODE_URL
        else:
            recipient=user.email
            subject="Welcome to SyncWorks"
            body="Your verified SyncWorks account is ready. Sign in using the email and password you created: "+LOGIN_URL+"\n\nNever share your password or verification code. This email contains no credentials."
        if not mail_configured():_record(user,kind,"UNAVAILABLE",challenge_pk);return
        _record(user,kind,"ATTEMPTED",challenge_pk)
    # Commit claim before transport. Never replay after an ambiguous failure.
    try:
        connection=get_connection(timeout=5)
        accepted=send_mail(subject,body,getattr(settings,"DEFAULT_FROM_EMAIL",""),[recipient],fail_silently=False,connection=connection)
        state="ACCEPTED" if accepted==1 else "FAILED"
    except Exception:
        state="UNKNOWN"
    _record(user,kind,state,challenge_pk)

def queue_registration_mail(user,challenge):
    if not _eligible(user,challenge):return
    # Called inside the canonical verified registration transaction after proof consumption.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    kinds=["WELCOME"]
    if signup_alert_enabled(get_verified_founder()):kinds.append("FOUNDER_ALERT")
    for kind in kinds:
        if _events(user,kind).exists():continue
        _record(user,kind,"QUEUED",challenge.pk)
        transaction.on_commit(lambda uid=user.pk,k=kind,cid=challenge.pk:_deliver_once(uid,k,cid),robust=True)

def welcome_status(user):
    row=_events(user,"WELCOME").order_by("-id").first()
    return row.metadata.get("state","UNKNOWN") if row else "NOT_QUEUED"
