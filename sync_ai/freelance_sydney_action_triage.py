"""Sydney's zero-model-cost priority rules for *supplied* freelance event metadata.

This endpoint does NOT connect to Upwork, retrieve messages, or dispatch alerts.
It rejects raw conversation bodies to avoid persisting third-party personal data.
"""
from __future__ import annotations

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle

KINDS = {
    "CLIENT_REPLY": (50, "Read and draft a reply for owner approval"),
    "INVITATION": (45, "Review scope, compensation and eligibility"),
    "PROPOSAL_VIEWED": (15, "No response required yet; track as viewed"),
    "OFFER_RECEIVED": (90, "Review offer terms, client identity and payment protection"),
    "CONTRACT_ACTIVE": (75, "Verify agreed scope and record work instructions"),
    "CONTRACT_ENDED": (40, "Reconcile deliverables and final payment status"),
    "PAYMENT_RECEIVED": (20, "Reconcile funds and archive paid work"),
    "SCREENING_REQUIRED": (65, "Complete authentic screening and owner approval before applying"),
}
ALLOWED = {"event_id", "kind", "provider_job_id", "needs_reply", "contract_active",
           "partner_payment_unverified", "qa_terms_undefined", "proposal_connects_cost"}
MAX_EVENTS = 30


def triage(event):
    if not isinstance(event, dict) or set(event) - ALLOWED:
        raise ValueError("Events must contain supported metadata only (no message text).")
    event_id = event.get("event_id")
    kind = event.get("kind")
    if not isinstance(event_id, str) or not 1 <= len(event_id) <= 80 or not all(
        c.isalnum() or c in "_-" for c in event_id
    ):
        raise ValueError("Invalid event_id.")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("Unknown event kind.")
    provider_job_id = event.get("provider_job_id")
    if provider_job_id is not None and (
        not isinstance(provider_job_id, str) or
        not 1 <= len(provider_job_id) <= 80 or
        not all(c.isalnum() or c in "_-" for c in provider_job_id)
    ):
        raise ValueError("Invalid provider_job_id.")
    for field in ("needs_reply", "contract_active", "partner_payment_unverified", "qa_terms_undefined"):
        if field in event and type(event[field]) is not bool:
            raise ValueError(f"{field} must be boolean.")
    cost = event.get("proposal_connects_cost")
    if cost is not None and (type(cost) is not int or not 0 <= cost <= 1000):
        raise ValueError("proposal_connects_cost must be an integer from 0 to 1000.")

    score, next_action = KINDS[kind]
    warnings = []
    if kind == "CLIENT_REPLY" and event.get("needs_reply") is True:
        score += 20
    if event.get("contract_active") is False:
        warnings.append("No verified active contract; do not start work.")
        if kind in {"CLIENT_REPLY", "OFFER_RECEIVED", "CONTRACT_ACTIVE"}:
            score += 10
    if event.get("partner_payment_unverified") is True:
        warnings.append("Partner work/payment arrangement requires verification.")
        score += 10
    if event.get("qa_terms_undefined") is True:
        warnings.append("QA revision scope and compensation not agreed.")
        score += 10
    if kind == "SCREENING_REQUIRED" and cost is not None:
        warnings.append(f"Do not spend {cost} Connects until required screening is complete.")
    if kind == "PROPOSAL_VIEWED":
        score = 15
    # Presentation hints only: no actual message text is supplied or invented here.
    # The UI must fetch the verified message via an independently authorized provider
    # connection, and only after explicit approval may an external send be attempted.
    if kind == "CLIENT_REPLY":
        action_card = {
            "heading": "New message from your Upwork client",
            "message_source": "PROVIDER_NOT_CONNECTED",
            "message_body": None,
            "prompt": "Would you like me to respond?",
            "actions": ["REVIEW_AND_DRAFT", "LATER", "OPEN_UPWORK"],
            "send_enabled": False,
            "send_requires_approval": True,
        }
    else:
        action_card = None
    return {
        "event_id": event_id, "provider_job_id": provider_job_id, "kind": kind,
        "priority": min(score, 100), "next_action": next_action,
        "warnings": warnings, "approval_required": True,
        "action_card": action_card,
        "external_actions_taken": 0,
    }


class FreelanceSydneyActionTriageView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request):
        return Response({
            "mode": "MANUAL_METADATA_TRIAGE",
            "upwork_authenticated": False, "automatic_messages": False,
            "available_kinds": sorted(KINDS),
            "max_events": MAX_EVENTS,
            "notice": "Only founder-supplied event metadata; no live provider data or external actions.",
        })

    def post(self, request):
        payload = request.data
        if not isinstance(payload, dict) or set(payload) != {"events"}:
            return Response({"detail": "Supply only an events array."}, status=400)
        events = payload.get("events")
        if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
            return Response({"detail": "Provide 1-30 event records."}, status=400)
        try:
            ranked = [triage(e) for e in events]
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        ids = [r["event_id"] for r in ranked]
        if len(ids) != len(set(ids)):
            return Response({"detail": "Duplicate event_id."}, status=400)
        ranked.sort(key=lambda r: (-r["priority"], r["event_id"]))
        return Response({
            "agent": "Sydney · Chief of Staff", "mode": "MANUAL_METADATA_TRIAGE",
            "ranked": ranked, "model_calls": 0, "external_actions_taken": 0,
            "notice": "Not authenticated Upwork sync. Events were supplied, not fetched.",
        })
