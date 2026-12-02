"""Founder-only Piper -> Sydney internal handoff queue.

This is NOT a verified Upwork feed. Accept only manually supplied metadata;
never ingest/store private message content, provider tokens, or drafts here.
The only effect is an owner-scoped AuditLog entry. No messages are sent.
"""
from __future__ import annotations

from uuid import UUID, uuid4
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog

from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle
from .freelance_sydney_action_triage import KINDS, triage

CREATED = "freelance.piper.sydney_handoff"
DECIDED = "freelance.piper.handoff_decided"
ALLOWED_DECISIONS = {"REVIEWED", "ARCHIVED"}
MAX_HANDOFFS = 100


def _read_handoffs(user):
    records = {}
    events = AuditLog.objects.filter(
        actor=user, action__in=(CREATED, DECIDED)
    ).order_by("id").only("action", "metadata", "created_at")
    for event in events:
        data = event.metadata or {}
        key = data.get("handoff_id")
        if not isinstance(key, str):
            continue
        if event.action == CREATED and key not in records:
            records[key] = {
                "id": key,
                "client_label": data.get("client_label", ""),
                "kind": data.get("kind"),
                "priority": data.get("priority"),
                "next_action": data.get("next_action"),
                "warnings": data.get("warnings", []),
                "reports_from": "Piper",
                "reports_to": "Sydney",
                "source": data.get("source", "USER_SUPPLIED_METADATA"),
                "completion_note": data.get("completion_note", "") if data.get("kind") == "TASK_COMPLETED" else "",
                "task_id": data.get("task_id") if data.get("kind") == "TASK_COMPLETED" else None,
                "status": "NEEDS_REVIEW",
                "external_actions_taken": 0,
                "created_at": event.created_at.isoformat(),
            }
        elif event.action == DECIDED and key in records:
            records[key]["status"] = data.get("decision")
    return list(reversed(list(records.values())))[:MAX_HANDOFFS]


class PiperSydneyHandoffsView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request):
        return Response({
            "agent": "Piper", "reports_to": "Sydney · Chief of Staff",
            "handoffs": _read_handoffs(request.user),
            "upwork_authenticated": False,
            "automated_delivery_to_sydney": False,
            "notice": "Internal founder-only handoffs from manually supplied metadata. No live Upwork feed or outbound actions.",
        })

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or set(data) != {"client_label", "kind"}:
            return Response({"detail": "Supply only client_label and kind."}, status=400)
        name = data["client_label"]
        kind = data["kind"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or any(
            ord(c) < 32 or ord(c) > 126 for c in name
        ):
            return Response({"detail": "Invalid client label."}, status=400)
        if not isinstance(kind, str) or kind not in KINDS:
            return Response({"detail": "Unknown freelance event kind."}, status=400)
        # Generate a new opaque event identifier; never accept user message text here.
        decision = triage({"event_id": uuid4().hex, "kind": kind, "needs_reply": kind == "CLIENT_REPLY"})
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            if AuditLog.objects.filter(actor=request.user, action=CREATED).count() >= MAX_HANDOFFS:
                return Response({"detail": "Founder pilot handoff limit reached."}, status=429)
            handoff_id = str(uuid4())
            AuditLog.objects.create(
                actor=request.user, action=CREATED,
                metadata={
                    "handoff_id": handoff_id, "client_label": name.strip(),
                    "kind": kind, "priority": decision["priority"],
                    "next_action": decision["next_action"], "warnings": decision["warnings"],
                },
            )
        return Response({
            "created": True, "handoff": next(
                x for x in _read_handoffs(request.user) if x["id"] == handoff_id
            ), "external_actions_taken": 0,
        }, status=201)


class PiperSydneyHandoffDecisionView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def post(self, request, handoff_id):
        if not isinstance(request.data, dict) or set(request.data) != {"decision"} or request.data["decision"] not in ALLOWED_DECISIONS:
            return Response({"detail": "Only REVIEWED or ARCHIVED is supported."}, status=400)
        key = str(handoff_id)
        try:
            UUID(key)
        except ValueError:
            return Response({"detail": "Invalid handoff ID."}, status=400)
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            old = next((x for x in _read_handoffs(request.user) if x["id"] == key), None)
            if old is None:
                return Response({"detail": "Handoff not found."}, status=404)
            if old["status"] == request.data["decision"]:
                return Response({"changed": False, "handoffs": _read_handoffs(request.user)})
            AuditLog.objects.create(
                actor=request.user, action=DECIDED,
                metadata={"handoff_id": key, "decision": request.data["decision"]},
            )
        return Response({"changed": True, "handoffs": _read_handoffs(request.user), "external_actions_taken": 0})
