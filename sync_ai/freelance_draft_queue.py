"""Durable founder-only freelance draft-request queue.

A request here is authorization to prepare an internal draft, not authority to
send a proposal, spend Connects, contact clients or accept a contract.
"""
from __future__ import annotations

from uuid import UUID, uuid4

from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog
from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle

CREATED = "freelance.ops.draft_requested"
ARCHIVED = "freelance.ops.draft_archived"
PREPARED = "freelance.ops.internal_checklist_prepared"
MAX_REQUESTS = 75


def _records(user):
    records = {}
    qs = AuditLog.objects.filter(actor=user, action__in=(CREATED, ARCHIVED, PREPARED)).order_by("id")
    for entry in qs:
        data = entry.metadata or {}
        key = data.get("request_id")
        if not isinstance(key, str):
            continue
        if entry.action == CREATED and key not in records:
            records[key] = {
                "id": key, "job_id": data.get("job_id"), "title": data.get("title"),
                "status": "DRAFT_REQUESTED", "reports_to": "Sydney · Chief of Staff",
                "created_at": entry.created_at.isoformat(), "updated_at": entry.created_at.isoformat(),
                "external_execution_allowed": False,
            }
        elif entry.action == PREPARED and key in records and records[key]["status"] == "DRAFT_REQUESTED":
            records[key]["status"] = "CHECKLIST_PREPARED"
            records[key]["checklist"] = data.get("checklist") or []
            records[key]["notice"] = "Internal preparation checklist only; not a verified proposal."
            records[key]["updated_at"] = entry.created_at.isoformat()
        elif entry.action == ARCHIVED and key in records:
            records[key]["status"] = "ARCHIVED"
            records[key]["updated_at"] = entry.created_at.isoformat()
    return list(reversed(list(records.values())))[:MAX_REQUESTS]


def _validate(job_id, title):
    if not isinstance(job_id, str) or not 1 <= len(job_id) <= 72 or not job_id.replace("-", "").replace("_", "").isalnum():
        return "job_id must contain 1–72 alphanumeric characters."
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
        return "title must be 1–160 characters."
    return None


class FreelanceDraftRequestsView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request):
        records = _records(request.user)
        return Response({"requests": records, "agent": "Freelance Operations",
                         "reports_to": "Sydney · Chief of Staff",
                         "external_submission_enabled": False,
                         "notice": "Internal draft requests only; no Upwork action or spending is authorized."})

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or set(data) != {"job_id", "title"}:
            return Response({"detail": "Supply job_id and title only."}, status=400)
        job_id, title = data.get("job_id"), data.get("title")
        reason = _validate(job_id, title)
        if reason:
            return Response({"detail": reason}, status=400)
        with transaction.atomic():
            # Per-founder lock prevents accidental duplicate active draft requests.
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            records = _records(request.user)
            active = next((r for r in records if r["job_id"] == job_id and r["status"] in {"DRAFT_REQUESTED", "CHECKLIST_PREPARED"}), None)
            if active:
                return Response({"created": False, "request": active, "requests": records}, status=200)
            if AuditLog.objects.filter(actor=request.user, action=CREATED).count() >= MAX_REQUESTS:
                return Response({"detail": "Pilot queue limit reached."}, status=429)
            record_id = str(uuid4())
            AuditLog.objects.create(actor=request.user, action=CREATED,
                                    metadata={"request_id": record_id, "job_id": job_id, "title": title.strip()})
        records = _records(request.user)
        return Response({"created": True, "request": next(x for x in records if x["id"] == record_id),
                         "requests": records, "notice": "Saved for internal draft preparation only."}, status=201)


class FreelanceDraftRequestDetailView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def post(self, request, request_id):
        if not isinstance(request.data, dict) or set(request.data) != {"decision"} or request.data.get("decision") != "archive":
            return Response({"detail": "Only archive is supported; external execution is not available."}, status=400)
        key = str(request_id)
        try:
            UUID(key)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid request ID."}, status=400)
        with transaction.atomic():
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            record = next((r for r in _records(request.user) if r["id"] == key), None)
            if record is None:
                return Response({"detail": "Request not found."}, status=404)
            if record["status"] == "ARCHIVED":
                return Response({"requests": _records(request.user), "changed": False})
            AuditLog.objects.create(actor=request.user, action=ARCHIVED, metadata={"request_id": key})
        return Response({"requests": _records(request.user), "changed": True})
