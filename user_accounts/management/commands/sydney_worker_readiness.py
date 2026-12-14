"""Read-only operator diagnostics before enabling Sydney's scheduled worker."""
import json
import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils import timezone

from sync_ai.freelance_pilot_views import _founder_authorized
from sync_ai.workday_pause import is_paused
from user_accounts.models import SyncAssistJob


def readiness_snapshot():
    """Inspect counts only; never claim work, change flags, or emit personal data."""
    configured = str(
        getattr(settings, "FREELANCE_PILOT_USER_ID", "")
        or os.getenv("FREELANCE_PILOT_USER_ID", "")
    ).strip()
    founder = None
    if configured:
        try:
            candidate = get_user_model().objects.filter(pk=configured).first()
        except (ValueError, OverflowError, ValidationError):
            candidate = None
        if candidate is not None and _founder_authorized(candidate):
            founder = candidate

    state = SyncAssistJob.State
    active = SyncAssistJob.objects.filter(
        state__in=[state.QUEUED, state.RETRY, state.RUNNING]
    )
    active_count = active.count()
    due_count = active.filter(
        state__in=[state.QUEUED, state.RETRY],
        next_run_at__lte=timezone.now(),
    ).count()
    founder_counts = None
    other_active_count = None
    paused = None
    if founder is not None:
        founder_counts = {value: 0 for value in state.values}
        for row in (
            SyncAssistJob.objects.filter(owner=founder)
            .order_by().values("state").annotate(total=Count("pk"))
        ):
            founder_counts[row["state"]] = row["total"]
        other_active_count = active.exclude(owner=founder).count()
        paused = is_paused(founder)

    return {
        "mode": "inspection_only",
        "founder_identity_verified": founder is not None,
        "founder_workday_paused": paused,
        "founder_job_counts": founder_counts,
        "active_job_count": active_count,
        "due_job_count": due_count,
        "other_active_job_count": other_active_count,
        "queue_clear": active_count == 0,
        "preflight_only": os.getenv("SYNC_ASSIST_PREFLIGHT_ONLY") == "true",
        "worker_flag_enabled": os.getenv("SYNC_ASSIST_DURABLE_WORKER_ENABLED") == "true",
        "schedule_flag_enabled": os.getenv("SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED") == "true",
        "execution_authorized": False,
        "jobs_executed": 0,
        "notice": "Point-in-time inspection, not an activation decision or execution receipt.",
    }


class Command(BaseCommand):
    help = "Inspect Sydney worker readiness without executing jobs or changing settings."

    def handle(self, *args, **options):
        self.stdout.write(json.dumps(readiness_snapshot(), sort_keys=True))
