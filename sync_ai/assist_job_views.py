"""Private-pilot API for explicit durable-worker enrollment and cancellation."""
from uuid import UUID
from datetime import timedelta

from django.utils import timezone

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import SyncAssistJob, AuditLog
from .assist_pilot_views import _pilot
from .assist_job_queue import cancel_goal_job, enqueue_goal, serialize_job
from .assist_pilot_budget import snapshot as budget_snapshot
from .workday_pause import is_paused, set_paused


def _targeted_pilot_status(user):
    """Show only a matched, durable execution receipt; never infer activation."""
    from .freelance_pilot_views import _founder_authorized
    if not _founder_authorized(user):
        return None
    marker = AuditLog.objects.filter(
        actor=user, action="sync_assist.queue.targeted_pilot_receipt"
    ).order_by("-id").first()
    unverified = {"status": "not_verified"}
    if marker is None:
        return unverified
    data = marker.metadata or {}
    source = data.get("run_source")
    if source not in {"scheduled_targeted_pilot", "manual_targeted_pilot"}:
        return unverified
    try:
        job_id = UUID(str(data.get("job_id")))
        receipt_id = UUID(str(data.get("receipt_id")))
    except (TypeError, ValueError, AttributeError):
        return unverified
    job = SyncAssistJob.objects.filter(
        pk=job_id, owner=user, last_receipt_id=receipt_id,
    ).first()
    if job is None:
        return unverified
    receipt = AuditLog.objects.filter(
        actor=user, action="sync_assist.workday.worker_receipt",
        metadata__receipt_id=str(receipt_id), metadata__goal_id=str(job.goal_id),
        metadata__status="AWAITING_APPROVAL",
    ).order_by("-id").first()
    if receipt is None or any((receipt.metadata or {}).get(key) != 0 for key in (
        "external_actions", "messages_sent", "model_calls", "provider_requests"
    )):
        return unverified
    return {
        "status": "scheduled_receipt_verified" if source == "scheduled_targeted_pilot" else "manual_receipt_verified",
        "recorded_at": marker.created_at.isoformat(),
        "goal_id": str(job.goal_id),
        "receipt_id": str(receipt_id),
        "job_state": str(job.state),
        "external_actions": 0,
    }


class SyncAssistJobView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        jobs = SyncAssistJob.objects.filter(owner=request.user).order_by("-created_at")[:100]
        ticks = list(AuditLog.objects.filter(
            actor=request.user, action="sync_assist.queue.worker_tick",
            created_at__gte=timezone.now() - timedelta(minutes=30),
            metadata__run_source="independent_worker",
        ).order_by("-id")[:2])
        observed = len(ticks) >= 2
        paused = is_paused(request.user)
        targeted = _targeted_pilot_status(request.user)
        return Response({
            **({"targeted_pilot": targeted} if targeted is not None else {}),
            "jobs": [serialize_job(job) for job in jobs],
            "worker_deployed": observed,
            "worker_status": "recent_runs_observed" if observed else "not_verified",
            "last_worker_run": ticks[0].created_at.isoformat() if ticks else None,
            "scheduling_enabled": observed and not paused,
            "external_actions_enabled": False,
            "workday_execution_paused": paused,
            "pilot_budget": budget_snapshot(request.user),
            "notice": "Worker status is derived from recorded runs, not the deployment configuration. Two independent runs in 30 minutes are required for a recent activity indicator. Scheduling is disabled while execution is paused.",
        }, headers={"Cache-Control": "private, no-store"})

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        try:
            goal_id = UUID(str(request.data.get("goal_id", "")))
        except (TypeError, ValueError, AttributeError):
            return Response({"detail": "Valid goal_id required."}, status=400)
        if request.data.get("allow_background_internal") is not True:
            return Response({"detail": "Explicit background internal-work consent is required."}, status=400)
        job, status = enqueue_goal(request.user, goal_id)
        if not job or status == "explicit_restart_required":
            return Response({"detail": status}, status=409 if job else 400)
        return Response({"job": serialize_job(job), "result": status}, status=201 if status == "created" else 200)


class SyncAssistJobCancelView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, goal_id):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        try:
            key = UUID(str(goal_id))
        except (TypeError, ValueError, AttributeError):
            return Response({"detail": "Invalid goal ID."}, status=400)
        job = cancel_goal_job(request.user, key)
        if not job:
            return Response({"detail": "Job not found."}, status=404)
        return Response({"job": serialize_job(job)})


class SyncAssistWorkdayPauseView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _pilot(request.user) or not request.user.is_active:
            return Response({"detail": "Private pilot only."}, status=403)
        return Response({"paused": is_paused(request.user), "scope": "pilot_workday"}, headers={"Cache-Control": "private, no-store"})

    def post(self, request):
        if not _pilot(request.user) or not request.user.is_active:
            return Response({"detail": "Private pilot only."}, status=403)
        if not isinstance(request.data, dict) or set(request.data) != {"paused"} or type(request.data["paused"]) is not bool:
            return Response({"detail": "Explicit boolean paused required."}, status=400)
        try:
            paused = set_paused(request.user, request.data["paused"])
        except PermissionError:
            return Response({"detail": "Private pilot only."}, status=403)
        return Response({"paused": paused, "scope": "pilot_workday"}, headers={"Cache-Control": "private, no-store"})
