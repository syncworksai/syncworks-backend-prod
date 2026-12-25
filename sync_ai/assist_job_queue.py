"""Database-backed, bounded Sync Assist job dispatch.

The queue is persistent across application restarts. Only read-only internal
specialists may run unattended in v1. The public-search adapter deliberately
remains on-demand because it needs a separate provider budget and lease policy.
"""
from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from user_accounts.models import SyncAssistJob
from .assist_workday_views import _snapshot
from .assist_pilot_views import _pilot
from .workday_pause import is_paused

RUNNING_LEASE_SECONDS = 90
MAX_BATCH = 20


def serialize_job(job):
    return {
        "id": str(job.id), "goal_id": str(job.goal_id), "state": job.state,
        "attempts": job.attempts, "max_attempts": job.max_attempts,
        "next_run_at": job.next_run_at.isoformat(),
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "last_error": job.last_error, "last_receipt_id": str(job.last_receipt_id) if job.last_receipt_id else None,
        "updated_at": job.updated_at.isoformat(),
    }


def enqueue_goal(owner, goal_id):
    """Idempotent per-owner/goal queue insertion or resumption."""
    goal_id = UUID(str(goal_id))
    with transaction.atomic():
        owner = get_user_model().objects.select_for_update().get(pk=owner.pk)
        if not owner.is_active or not _pilot(owner):
            return None, "invalid_scope"
        if is_paused(owner):
            return None, "execution_paused"
        goal = next((g for g in _snapshot(owner)["goals"] if g["id"] == str(goal_id)), None)
        if not goal:
            return None, "not_found"
        if goal["source_mode"] != "INTERNAL_ONLY":
            return None, "external_research_not_approved_for_unattended_use"
        if goal["status"] == "COMPLETED":
            existing = SyncAssistJob.objects.select_for_update().filter(owner=owner, goal_id=goal_id).first()
            if existing and existing.state != SyncAssistJob.State.CANCELLED:
                existing.state = SyncAssistJob.State.SUCCEEDED
                existing.lease_token = None
                existing.lease_expires_at = None
                existing.last_error = ""
                existing.save(update_fields=["state", "lease_token", "lease_expires_at", "last_error", "updated_at"])
            return existing, "goal_already_completed"
        if not any(s["role"] in {"RESEARCH_ANALYST", "SALES_MANAGER", "MARKETING_MANAGER", "CHIEF_OF_STAFF", "EXECUTIVE_ASSISTANT", "CUSTOMER_SERVICE"} for s in goal["steps"]):
            return None, "no_supported_employee"
        job, created = SyncAssistJob.objects.select_for_update().get_or_create(
            owner=owner, goal_id=goal_id,
            defaults={"state": SyncAssistJob.State.QUEUED},
        )
        if not created:
            if job.state == SyncAssistJob.State.RUNNING:
                return job, "already_running"
            # Repeated enrollment requests must not accelerate a scheduled retry
            # or erase its diagnostic evidence. Only a waiting job is resumed.
            if job.state in {SyncAssistJob.State.QUEUED, SyncAssistJob.State.RETRY}:
                return job, "already_enrolled"
            if job.state in {SyncAssistJob.State.CANCELLED, SyncAssistJob.State.FAILED}:
                return job, "explicit_restart_required"
            job.state = SyncAssistJob.State.QUEUED
            job.next_run_at = timezone.now()
            job.lease_token = None
            job.lease_expires_at = None
            job.last_error = ""
            job.save(update_fields=["state", "next_run_at", "lease_token", "lease_expires_at", "last_error", "updated_at"])
        return job, "created" if created else "resumed"


def cancel_goal_job(owner, goal_id):
    with transaction.atomic():
        job = SyncAssistJob.objects.select_for_update().filter(owner=owner, goal_id=UUID(str(goal_id))).first()
        if not job:
            return None
        if job.state not in {SyncAssistJob.State.CANCELLED, SyncAssistJob.State.SUCCEEDED}:
            job.state = SyncAssistJob.State.CANCELLED
            job.lease_token = None
            job.lease_expires_at = None
            job.save(update_fields=["state", "lease_token", "lease_expires_at", "updated_at"])
        return job


def _lock_candidates(qs):
    if connection.features.has_select_for_update_skip_locked:
        return qs.select_for_update(skip_locked=True)
    return qs.select_for_update()


def claim_one(*, owner_id=None):
    now = timezone.now()
    with transaction.atomic():
        scoped = SyncAssistJob.objects.all()
        if owner_id is not None:
            scoped = scoped.filter(owner_id=owner_id)
        stale = _lock_candidates(scoped.filter(
            Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True) | Q(lease_token__isnull=True),
            state=SyncAssistJob.State.RUNNING,
        ).order_by("created_at")).first()
        if stale:
            stale.attempts += 1
            stale.state = SyncAssistJob.State.FAILED if stale.attempts >= stale.max_attempts else SyncAssistJob.State.RETRY
            stale.next_run_at = now + timedelta(seconds=30)
            stale.lease_token = None
            stale.lease_expires_at = None
            stale.last_error = "Worker lease expired; job needs re-evaluation."
            stale.save()
        candidates = scoped.filter(
            state__in=[SyncAssistJob.State.QUEUED, SyncAssistJob.State.RETRY],
            next_run_at__lte=now,
        ).order_by("next_run_at", "created_at")
        job = _lock_candidates(candidates).first()
        if not job:
            return None
        job.state = SyncAssistJob.State.RUNNING
        job.lease_token = uuid4()
        job.lease_expires_at = now + timedelta(seconds=RUNNING_LEASE_SECONDS)
        job.save(update_fields=["state", "lease_token", "lease_expires_at", "updated_at"])
        return job.pk, job.lease_token


def run_claimed(job_id, token):
    """Commit an internal receipt and its queue transition in one transaction.

    Lock owner before job, matching the workday approval path. Cancellation
    that wins the job lock prevents execution; cancellation after commit cannot
    undo an already recorded receipt. Never use this transaction for network
    side effects or paid tools.
    """
    with transaction.atomic():
        owner_id = SyncAssistJob.objects.filter(pk=job_id).values_list("owner_id", flat=True).first()
        if owner_id is None:
            return "lost_lease"
        owner = get_user_model().objects.select_for_update().filter(pk=owner_id).first()
        if owner is None:
            return "lost_lease"
        fresh = SyncAssistJob.objects.select_for_update().filter(pk=job_id, owner_id=owner_id).first()
        if (fresh is None or fresh.state != SyncAssistJob.State.RUNNING
                or fresh.lease_token != token or fresh.lease_expires_at is None
                or fresh.lease_expires_at <= timezone.now()):
            return "lost_lease"
        if not owner.is_active or not _pilot(owner):
            result = {"code": "invalid_scope", "detail": "Worker authorization is no longer valid."}
        elif is_paused(owner):
            result = {"code": "execution_paused", "detail": "Workday execution is paused. Explicitly resume and re-enroll to continue."}
        else:
            goal = next((g for g in _snapshot(owner)["goals"] if g["id"] == str(fresh.goal_id)), None)
            if goal is None or goal.get("source_mode") != "INTERNAL_ONLY":
                result = {"code": "invalid_scope", "detail": "Unattended execution only permits internal records."}
            else:
                try:
                    from .assist_workday_execution import execute_one
                    with transaction.atomic():
                        result = execute_one(owner, str(fresh.goal_id))
                except Exception:
                    result = {"code": "error", "detail": "Worker failed. See private server logs."}
        fresh.lease_expires_at = None
        fresh.lease_token = None
        code = result.get("code")
        if code == "executed":
            receipt = result["receipt"]
            fresh.last_receipt_id = UUID(receipt["receipt_id"])
            fresh.attempts = 0
            fresh.last_error = ""
            # Owner must inspect every output before a specialist handoff.
            fresh.state = SyncAssistJob.State.WAITING
        elif code in {"no_action", "budget_exhausted", "execution_paused"}:
            fresh.state = SyncAssistJob.State.WAITING
            fresh.last_error = str(result.get("detail", ""))[:300]
        elif code in {"not_found", "invalid_scope"}:
            fresh.state = SyncAssistJob.State.FAILED
            fresh.last_error = str(result.get("detail", ""))[:300]
        else:
            fresh.attempts += 1
            fresh.last_error = str(result.get("detail", "Worker error"))[:300]
            if fresh.attempts >= fresh.max_attempts:
                fresh.state = SyncAssistJob.State.FAILED
            else:
                fresh.state = SyncAssistJob.State.RETRY
                fresh.next_run_at = timezone.now() + timedelta(seconds=min(3600, 30 * 2 ** (fresh.attempts - 1)))
        fresh.save()
        return fresh.state


def run_batch(limit=1, *, owner_id=None):
    results = []
    for _ in range(min(MAX_BATCH, max(0, int(limit)))):
        claimed = claim_one(owner_id=owner_id)
        if claimed is None:
            break
        results.append(run_claimed(*claimed))
    return results
