"""Independent founder readiness checks. This worker never moves messages."""
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from user_accounts.models import AuditLog
from .assist_pilot_views import _pilot
from .assist_multi_mailbox_views import snapshot
from .assist_mail_router import filing_policy
from .syncinbox_filing import run_filing

START = "syncinbox.worker.preview_started"
RESULT = "syncinbox.worker.preview_result"

POLICY = "syncinbox.worker.preview_policy"

def preview_status(owner, account_id):
    events=AuditLog.objects.filter(actor=owner,metadata__account_id=str(account_id))
    policy=events.filter(action=POLICY).order_by("-id").first()
    last=events.filter(action=RESULT).order_by("-id").first()
    return {"enabled":bool(policy and (policy.metadata or {}).get("enabled") is True),
            "mode":"PREVIEW_ONLY","interval_minutes":15,"automatic_moves":False,
            "last_result":last.metadata if last else None,
            "last_checked_at":last.created_at.isoformat() if last else None}

def set_preview_enabled(owner, account_id, enabled):
    if not _pilot(owner) or type(enabled) is not bool:
        raise ValueError("Not authorized or invalid preference.")
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=owner.pk)
        if not any(str(a["account_id"])==str(account_id) for a in snapshot(owner)):
            raise ValueError("Mailbox not connected.")
        if enabled and not filing_policy(owner,str(account_id)):
            raise ValueError("Save a filing rule before enabling background preview.")
        AuditLog.objects.create(actor=owner,action=POLICY,
            metadata={"account_id":str(account_id),"enabled":enabled})
    return preview_status(owner,account_id)

def run_due_previews(owner):
    if not _pilot(owner):
        return []
    reports = []
    for account in snapshot(owner)[:10]:
        identifier = str(account["account_id"])
        if not account.get("archive_permission") or not filing_policy(owner, identifier):
            continue
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=owner.pk)
            if not preview_status(owner,identifier)["enabled"]:
                continue
            if AuditLog.objects.filter(actor=owner, action=START,
                    metadata__account_id=identifier,
                    created_at__gte=timezone.now()-timedelta(minutes=15)).exists():
                continue
            start = AuditLog.objects.create(actor=owner, action=START,
                    metadata={"account_id":identifier, "mode":"PREVIEW"})
        try:
            result = run_filing(owner, identifier, preview=True)
        except Exception:
            result = {"status":"BLOCKED","reason":"Preview failed; no move requested."}
        report = {"account_id":identifier,"run_id":start.pk,
                  "status":result.get("status","BLOCKED"),
                  "eligible":result.get("eligible"),
                  "mailbox_changes":0,"mode":"PREVIEW",
                  "reason":result.get("reason") or result.get("note")}
        AuditLog.objects.create(actor=owner,action=RESULT,metadata=report)
        reports.append(report)
    return reports
