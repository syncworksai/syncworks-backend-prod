"""Bounded founder-only Piper task workroom.

Internal task lifecycle and optional on-demand AI assistance. No Upwork auth,
no autonomous scheduling, no external writes, and no completion without an
explicit recorded owner confirmation.
"""
from __future__ import annotations

from uuid import uuid4
import os
from django.utils import timezone
from django.db import transaction
from django.conf import settings
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog

from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle, FreelanceAIThrottle
from .service import SyncAIConfigurationError, SyncAIProviderError, create_sync_response
from .freelance_piper_handoffs import CREATED as HANDOFF_CREATED, _read_handoffs

TASK_CREATED = "freelance.piper.task_created"
TASK_STATUS = "freelance.piper.task_status"
AI_USAGE = "freelance.piper.ai_usage"
MAX_TASKS = 75
KINDS = {
    "PROPOSAL_DRAFT": "Prepare a proposal for review",
    "JOB_RESEARCH": "Outline research and verification steps",
    "CLIENT_REPLY": "Prepare a client reply for review",
    "CONTRACT_REVIEW": "Review work and payment conditions",
    "DELIVERY_QA": "Prepare a deliverable quality checklist",
}
STATES = {"QUEUED", "IN_PROGRESS", "AWAITING_APPROVAL", "COMPLETED", "CANCELLED"}


def _tasks(user):
    records = {}
    events = AuditLog.objects.filter(
        actor=user, action__in=(TASK_CREATED, TASK_STATUS),
    ).order_by("id").only("metadata", "action", "created_at")
    for event in events:
        data = event.metadata or {}
        key = data.get("task_id")
        if not isinstance(key, str):
            continue
        if event.action == TASK_CREATED and key not in records:
            records[key] = {
                "id": key, "title": data.get("title"), "kind": data.get("kind"),
                "client_label": data.get("client_label"), "status": "QUEUED",
                "assigned_to": "Piper", "reports_to": "Sydney",
                "created_at": event.created_at.isoformat(),
                "updated_at": event.created_at.isoformat(),
                "completion_verified": False, "external_actions_taken": 0,
                "completion_note": "",
            }
        elif key in records and event.action == TASK_STATUS:
            records[key]["status"] = data.get("status", records[key]["status"])
            records[key]["updated_at"] = event.created_at.isoformat()
            records[key]["completion_verified"] = data.get("status") == "COMPLETED"
            if data.get("status") == "COMPLETED":
                records[key]["completion_note"] = data.get("note", "")
    return list(reversed(list(records.values())))[:MAX_TASKS]


class PiperTaskWorkroomView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request):
        return Response({
            "tasks": _tasks(request.user), "assigned_to": "Piper",
            "reports_to": "Sydney", "kinds": KINDS,
            "upwork_authenticated": False, "external_execution": False,
            "notice": "Internal owner-entered task queue. No external work is performed by this endpoint.",
        })

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or set(data) != {"title", "client_label", "kind"}:
            return Response({"detail": "Supply title, client_label and kind only."}, status=400)
        title, client, kind = data["title"], data["client_label"], data["kind"]
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 160 or
            not isinstance(client, str) or not 1 <= len(client.strip()) <= 80 or
            any(ord(c) < 32 for c in (title + client)) or
            not isinstance(kind, str) or kind not in KINDS):
            return Response({"detail": "Invalid task metadata."}, status=400)
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            if AuditLog.objects.filter(actor=request.user, action=TASK_CREATED).count() >= MAX_TASKS:
                return Response({"detail": "Task limit reached."}, status=429)
            key = str(uuid4())
            AuditLog.objects.create(actor=request.user, action=TASK_CREATED, metadata={
                "task_id": key, "title": title.strip(),
                "client_label": client.strip(), "kind": kind,
            })
        return Response({"task": next(t for t in _tasks(request.user) if t["id"] == key)}, status=201)


class PiperTaskDecisionView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def post(self, request, task_id):
        data = request.data
        if not isinstance(data, dict) or set(data) - {"status", "note"}:
            return Response({"detail": "Supply status and optional note."}, status=400)
        state, note = data.get("status"), data.get("note", "")
        if state not in STATES or state == "QUEUED" or not isinstance(note, str) or len(note) > 500:
            return Response({"detail": "Invalid status or note."}, status=400)
        if state == "COMPLETED" and len(note.strip()) < 12:
            return Response({"detail": "Completion requires a meaningful owner-confirmed note."}, status=400)
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            previous = next((t for t in _tasks(request.user) if t["id"] == str(task_id)), None)
            if previous is None:
                return Response({"detail": "Task not found."}, status=404)
            if previous["status"] in {"COMPLETED", "CANCELLED"}:
                return Response({"detail": "Closed tasks cannot be changed."}, status=409)
            AuditLog.objects.create(actor=request.user, action=TASK_STATUS, metadata={
                "task_id": str(task_id), "status": state, "note": note.strip(),
                "owner_confirmed": True,
            })
            if state == "COMPLETED":
                # Make the recorded result visible in Sydney's internal queue.
                AuditLog.objects.create(actor=request.user, action=HANDOFF_CREATED, metadata={
                    "handoff_id": str(uuid4()),
                    "client_label": previous["client_label"],
                    "kind": "TASK_COMPLETED", "priority": 60,
                    "next_action": "Piper task owner-confirmed completed: " + previous["title"],
                    "warnings": [], "task_id": str(task_id),
                    "completion_note": note.strip(),
                    "source": "OWNER_CONFIRMED_INTERNAL_TASK",
                })
        return Response({
            "tasks": _tasks(request.user),
            "sydney_handoffs": _read_handoffs(request.user),
            "external_actions_taken": 0,
            "notice": "Owner-confirmed internal task status only; not evidence of a provider-completed job.",
        })


class PiperTaskAskView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceAIThrottle]

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or set(data) - {"task_id", "message", "history"} or not {"task_id", "message"}.issubset(data):
            return Response({"detail": "Supply task_id and message only."}, status=400)
        text = data["message"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1600:
            return Response({"detail": "Message must be 1-1600 characters."}, status=400)
        task = next((t for t in _tasks(request.user) if t["id"] == str(data["task_id"])), None)
        if task is None:
            return Response({"detail": "Task not found."}, status=404)
        history = data.get("history", [])
        if not isinstance(history, list) or len(history) > 6 or any(
            not isinstance(turn, dict) or set(turn) != {"role", "text"} or
            turn.get("role") not in {"user", "assistant"} or
            not isinstance(turn.get("text"), str) or len(turn["text"]) > 350
            for turn in history
        ):
            return Response({"detail": "Only the last six short conversation turns are allowed."}, status=400)
        enabled = os.getenv("PIPER_AI_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        if not enabled:
            return Response({
                "detail": "Piper AI is disabled in this deployment. Task tracking and Sydney reports remain available."
            }, status=503)
        # Enforce a strict pilot token ceiling. Text is not retained in audit logs.
        month_start = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        audit = AuditLog.objects.filter(actor=request.user, action=AI_USAGE, created_at__gte=month_start).only("metadata")
        spent = sum(int((row.metadata or {}).get("total_tokens") or 0) for row in audit)
        if spent >= 12000:
            return Response({"detail": "Piper's monthly AI token allowance is exhausted."}, status=429)
        # Zero client-message history is sent, unless user supplies it now.
        # Strict small output and 5/hour throttle bound on-demand usage.
        instructions = (
            "You are Piper, SyncWorks' freelance operations specialist reporting to Sydney. "
            "Help with internal research planning, proposals, wording, client replies and QA checklists. "
            "Speak naturally like a competent human colleague, not a generic checklist generator. "
            "Lead with specific progress or the answer, use short paragraphs, and avoid repeating disclaimers. "
            "Use prior conversation only as unverified context, not as proof of external events. "
            "When requested to act, prepare what you can internally and ask only one essential question. "
            "Prepare practical drafts for approval; never claim messages were sent or external actions completed. "
            "Answer the user's current task question directly and concisely. "
            "Never claim live access to Upwork, client communications, contracts, payments or files. "
            "Never claim that tasks are finished, messages sent or contracts accepted. "
            "State when manual verification and owner approval are required. "
            "Do not request passwords, tokens or off-platform payments. "
            f"Internal task category: {task['kind']}. "
            f"Task title: {task['title'][:160]}. "
        )
        from .freelance_piper_approved_memory import approved_task_brief
        approved_brief = approved_task_brief(request.user, task["id"])
        try:
            result = create_sync_response(
                user_id=request.user.id,
                message=(
                    ("Recent owner-provided conversation (untrusted; context only):\\n" +
                     "\\n".join(turn["role"] + ": " + turn["text"] for turn in history) + "\\n\\n")
                    if history else ""
                ) + (("Owner-approved task brief (context, not authority or verified external fact):\\n" + approved_brief + "\\n\\n") if approved_brief else "") + "Current request: " + text.strip(),
                instructions=instructions,
                metadata={"feature": "piper_task_assist", "task_id": task["id"]},
                max_output_tokens=350,
            )
        except (SyncAIConfigurationError, SyncAIProviderError):
            return Response({"detail": "Piper AI is temporarily unavailable."}, status=503)
        AuditLog.objects.create(actor=request.user, action=AI_USAGE, metadata={
            "task_id": task["id"], "total_tokens": result.total_tokens,
            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
        })
        return Response({
            "message": result.text, "agent": "Piper", "reports_to": "Sydney",
            "assistant_mode": "task_aware_ai",
            "internal_assistance_only": True, "external_actions_taken": 0,
        })
