"""Owner-scoped pause for the existing pilot workday executor only."""
from django.contrib.auth import get_user_model
from django.db import transaction
from user_accounts.models import AuditLog, SyncAssistJob
from django.utils import timezone
from .assist_pilot_views import _pilot

ACTION = "sync_assist.workday.execution_pause"

def is_paused(owner):
    latest = AuditLog.objects.filter(actor=owner, action=ACTION).order_by("-id").first()
    return bool(latest and (latest.metadata or {}).get("paused") is True)

def set_paused(owner, paused):
    if type(paused) is not bool:
        raise ValueError("Boolean paused required.")
    with transaction.atomic():
        fresh = get_user_model().objects.select_for_update().get(pk=owner.pk)
        if not fresh.is_active or not _pilot(fresh):
            raise PermissionError("Private pilot only.")
        if is_paused(fresh) != paused:
            AuditLog.objects.create(actor=fresh, action=ACTION, metadata={"paused": paused})
        if paused:
            # Suspend all outstanding internal work, not just jobs that happen
            # to be claimed during the pause. Owner-before-job lock order
            # matches enqueue and execution; completed receipts stay intact.
            SyncAssistJob.objects.filter(
                owner=fresh,
                state__in=[SyncAssistJob.State.QUEUED, SyncAssistJob.State.RETRY,
                           SyncAssistJob.State.RUNNING],
            ).update(
                state=SyncAssistJob.State.WAITING,
                lease_token=None,
                lease_expires_at=None,
                last_error="Workday paused. Explicit re-enrollment required.",
                updated_at=timezone.now(),
            )
        return paused
