"""Explicit, owner-approved persistent context for Piper's existing internal tasks.

No conversation transcripts, provider messages, or secrets are stored automatically.
Every revision is an owner action, scoped to an existing owner-owned task.
"""
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog

from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle
from .freelance_piper_task_workroom import _tasks

MEMORY_ACTION = "freelance.piper.approved_task_memory"
MAX_BRIEF_LENGTH = 1000


def approved_task_brief(user, task_id):
    entry = (AuditLog.objects.filter(
        actor=user, action=MEMORY_ACTION,
        metadata__task_id=str(task_id),
    ).order_by("-id").only("metadata").first())
    return (entry.metadata or {}).get("brief", "") if entry else ""


class PiperApprovedTaskMemoryView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request, task_id):
        if not any(t["id"] == str(task_id) for t in _tasks(request.user)):
            return Response({"detail": "Task not found."}, status=404)
        return Response({"task_id": str(task_id), "brief": approved_task_brief(request.user, task_id),
                         "source": "OWNER_APPROVED", "external_actions_taken": 0})

    def put(self, request, task_id):
        if not isinstance(request.data, dict) or set(request.data) != {"brief"}:
            return Response({"detail": "Supply only the approved task brief."}, status=400)
        brief = request.data.get("brief")
        if (not isinstance(brief, str) or len(brief) > MAX_BRIEF_LENGTH
                or any(ord(char) < 32 and char not in "\n\t" for char in brief)):
            return Response({"detail": "Brief must be at most 1000 characters."}, status=400)
        brief = brief.strip()
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            if not any(t["id"] == str(task_id) for t in _tasks(request.user)):
                return Response({"detail": "Task not found."}, status=404)
            if approved_task_brief(request.user, task_id) != brief:
                AuditLog.objects.create(actor=request.user, action=MEMORY_ACTION,
                    metadata={"task_id": str(task_id), "brief": brief, "source": "OWNER_APPROVED"})
        return Response({"task_id": str(task_id), "brief": brief, "source": "OWNER_APPROVED",
                         "external_actions_taken": 0})
