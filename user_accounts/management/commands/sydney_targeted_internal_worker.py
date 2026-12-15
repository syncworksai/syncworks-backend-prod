"""One explicitly selected, fresh internal job; no global queue dispatch."""
import os
from datetime import timedelta
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from sync_ai.assist_job_queue import RUNNING_LEASE_SECONDS, run_claimed
from sync_ai.assist_workday_views import _snapshot
from sync_ai.freelance_pilot_views import _founder_authorized
from sync_ai.workday_pause import is_paused
from user_accounts.models import AuditLog, SyncAssistJob


class Command(BaseCommand):
    help = "Run one fresh, explicitly authorized internal research job for the pinned founder."

    def add_arguments(self, parser):
        parser.add_argument("--job-id", required=True)
        parser.add_argument("--scheduled", action="store_true")

    def handle(self, *args, **options):
        if os.getenv("SYDNEY_TARGETED_INTERNAL_WORKER_ENABLED") != "true":
            raise CommandError("Targeted pilot execution is disabled.")
        if any(os.getenv(flag) == "true" for flag in (
            "SYNC_ASSIST_PREFLIGHT_ONLY", "SYNC_ASSIST_DURABLE_WORKER_ENABLED",
            "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED",
        )):
            raise CommandError("Targeted pilot requires preflight and general worker gates off.")
        try:
            job_id = UUID(str(options["job_id"]))
            approved_id = UUID(os.getenv("SYDNEY_TARGETED_INTERNAL_JOB_ID", ""))
        except (ValueError, TypeError):
            raise CommandError("A valid explicitly configured target job is required.")
        if job_id != approved_id:
            raise CommandError("Requested job is not the approved target.")

        # Lock owner before job; same order as the existing pause/execute paths.
        # Claim, internal receipt and final transition commit together.
        # No global claim, stale recovery, follow-ups or network adapters.
        with transaction.atomic():
            owner_id = SyncAssistJob.objects.filter(pk=job_id).values_list("owner_id", flat=True).first()
            owner = get_user_model().objects.select_for_update().filter(pk=owner_id).first()
            if owner is None or not _founder_authorized(owner):
                raise CommandError("Target is not authorized for the pinned founder.")
            if is_paused(owner):
                raise CommandError("Founder workday is paused.")
            job = SyncAssistJob.objects.select_for_update().filter(pk=job_id, owner=owner).first()
            now = timezone.now()
            # A scheduled tick after success must not execute a second time.
            # Require the exact durable pilot marker and receipt, not just WAITING.
            if (options.get("scheduled") and job is not None
                    and job.state in (SyncAssistJob.State.WAITING, SyncAssistJob.State.SUCCEEDED)
                    and job.last_receipt_id is not None
                    and AuditLog.objects.filter(
                        actor=owner, action="sync_assist.queue.targeted_pilot_receipt",
                        metadata__job_id=str(job.pk),
                        metadata__receipt_id=str(job.last_receipt_id),
                    ).exists()
                    and AuditLog.objects.filter(
                        actor=owner, action="sync_assist.workday.worker_receipt",
                        metadata__goal_id=str(job.goal_id),
                        metadata__receipt_id=str(job.last_receipt_id),
                        metadata__status="AWAITING_APPROVAL",
                    ).exists()):
                self.stdout.write("Targeted pilot already executed; no jobs executed this tick.")
                return
            if (job is None or job.state != SyncAssistJob.State.QUEUED
                    or job.attempts != 0 or job.last_receipt_id is not None
                    or job.lease_token is not None or job.lease_expires_at is not None
                    or job.next_run_at > now or job.created_at < now - timedelta(hours=1)):
                raise CommandError("Only a fresh, due, untouched queued job can run.")
            goal = next((g for g in _snapshot(owner)["goals"] if g["id"] == str(job.goal_id)), None)
            if (goal is None or goal.get("source_mode") != "INTERNAL_ONLY"
                    or goal.get("status") != "PLANNED"
                    or len(goal.get("steps", [])) != 1
                    or goal["steps"][0].get("role") != "RESEARCH_ANALYST"
                    or goal["steps"][0].get("status") != "PLANNED"
                    or goal["steps"][0].get("worker_receipt") is not None):
                raise CommandError("Target must be a new single-step internal research goal.")
            token = uuid4()
            job.state = SyncAssistJob.State.RUNNING
            job.lease_token = token
            job.lease_expires_at = now + timedelta(seconds=RUNNING_LEASE_SECONDS)
            job.save(update_fields=["state", "lease_token", "lease_expires_at", "updated_at"])
            result = run_claimed(job.pk, token)
            job.refresh_from_db()
            # Require real evidence, not merely successful command completion.
            if result != SyncAssistJob.State.WAITING or not job.last_receipt_id:
                raise CommandError("No reviewable internal receipt; targeted transaction rolled back.")
            receipt = AuditLog.objects.filter(
                actor=owner, action="sync_assist.workday.worker_receipt",
                metadata__receipt_id=str(job.last_receipt_id),
                metadata__goal_id=str(job.goal_id),
            ).first()
            data = receipt.metadata if receipt else {}
            if (data.get("status") != "AWAITING_APPROVAL"
                    or any(data.get(key) != 0 for key in (
                        "external_actions", "messages_sent", "model_calls", "provider_requests"
                    ))):
                raise CommandError("Receipt did not meet pilot review and zero-external-action criteria.")
            AuditLog.objects.create(
                actor=owner, action="sync_assist.queue.targeted_pilot_receipt",
                metadata={"job_id": str(job.pk), "receipt_id": str(job.last_receipt_id),
                          "state": str(job.state), "external_actions": 0,
                          "run_source": "scheduled_targeted_pilot" if options.get("scheduled") else "manual_targeted_pilot"},
            )
        self.stdout.write("Targeted internal job executed; receipt saved; owner review required.")
