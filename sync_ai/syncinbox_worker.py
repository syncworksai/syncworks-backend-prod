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
