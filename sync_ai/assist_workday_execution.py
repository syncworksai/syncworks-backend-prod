"""Constrained, auditable Sync Assist internal task runner.

First vertical slice: no external network, email, billing, or third-party write
capabilities. Only authorized owner-entered prospect records can feed reports.
One bounded action runs per invocation. Scheduled execution is opt-in.
"""
from __future__ import annotations

import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db import transaction
from user_accounts.models import AuditLog
from .assist_growth_prospects import CREATE as PROSPECT_CREATED, UPDATE as PROSPECT_UPDATED
from .assist_workday_views import CREATED, PROGRESS, _snapshot

WORKED = "sync_assist.workday.worker_receipt"
MAX_PROSPECTS = 15
MAX_ATTEMPTS = 3
MAX_PUBLIC_REQUESTS_PER_DAY = 10
SUPPORTED = {"RESEARCH_ANALYST", "SALES_MANAGER", "MARKETING_MANAGER", "CHIEF_OF_STAFF", "EXECUTIVE_ASSISTANT", "CUSTOMER_SERVICE"}
WORKFLOW_VERSION = "internal-prospect-v1"

# Priority represents the next recorded pipeline action, not a predicted conversion.
STAGE_ACTIONS = {
    "RESPONDED": (10, "Review reply and prepare a response"),
    "DEMO_BOOKED": (20, "Prepare demo agenda and confirm owner-recorded meeting details"),
    "TRIAL": (30, "Review onboarding and ask about unresolved issues"),
    "CONTACTED_MANUALLY": (40, "Review prior contact before proposing follow-up"),
    "READY_FOR_REVIEW": (50, "Verify business fit and review introduction"),
    "RESEARCH": (60, "Complete source verification before outreach"),
}



def _latest_prospects(user):
    """Return only explicit owner-entered prospects, never inferred contacts."""
    rows = {}
    for event in AuditLog.objects.filter(
        actor=user, action__in=[PROSPECT_CREATED, PROSPECT_UPDATED]
    ).order_by("id"):
        m = event.metadata or {}
        key = str(m.get("prospect_id") or "")
        if event.action == PROSPECT_CREATED and key:
            rows[key] = {
                "id": key,
                "company": str(m.get("company") or "")[:140],
                "niche": str(m.get("niche") or ""),
                "website": str(m.get("website") or "")[:300],
                "observation": str(m.get("observation") or "")[:350],
                "draft": str(m.get("draft") or "")[:1200],
                "stage": str(m.get("stage") or ""),
                "audit_event_id": event.pk,
            }
        elif key in rows:
            rows[key]["stage"] = str(m.get("stage") or rows[key]["stage"])
    return sorted(
        (item for item in reversed(list(rows.values())) if item["stage"] in STAGE_ACTIONS),
        key=lambda item: STAGE_ACTIONS[item["stage"]][0],
    )[:MAX_PROSPECTS]


def _research(user, goal, _step):
    if goal.get("source_mode") == "PUBLIC_SEARCH":
        from .assist_public_search import ResearchDisabled, public_search
        try:
            found = public_search(goal.get("public_search_query", ""))
        except ResearchDisabled as exc:
            return {"status": "BLOCKED", "message": str(exc), "output": [], "sources": []}
        if not found:
            return {"status": "BLOCKED", "message": "No usable public results. Refine the explicit query.", "output": [], "sources": []}
        return {
            "status": "AWAITING_APPROVAL",
            "message": "Collected public search listings with source links. Business identities and contact details remain unverified.",
            "output": found,
            "sources": [{"type": "public_search_result", "url": item["website"], "provider": "serper",
                         "verification": "search_snippet_only"} for item in found],
        }
    prospects = _latest_prospects(user)
    if not prospects:
        return {
            "status": "BLOCKED",
            "message": "No eligible owner-entered prospects. Add sourced companies in Growth Center, then retry.",
            "output": [],
            "sources": [],
        }
    return {
        "status": "AWAITING_APPROVAL",
        "message": "Compiled owner-entered prospect records. Website claims were not independently checked.",
        "output": [
            {
                "company": p["company"], "niche": p["niche"], "website": p["website"],
                "observation": p["observation"], "stage": p["stage"],
                "provenance": "owner_entered_unverified",
                "prospect_id": p["id"],
            }
            for p in prospects
        ],
        "sources": [
            {"type": "syncworks_audit_event", "id": p["audit_event_id"],
             "prospect_id": p["id"], "website": p["website"],
             "verification": "owner_entered_unverified"}
            for p in prospects
        ],
    }


def _source_output(user, goal, preceding_role):
    """Only owner-attested, worker-produced outputs from this same goal count."""
    preceding = [s for s in goal["steps"] if s["role"] == preceding_role and s["status"] == "COMPLETED"
                 and s.get("verified_by") == "owner"]
    if not preceding:
        return None
    target = preceding[0]
    receipt = target.get("worker_receipt") or {}
    if receipt.get("status") != "AWAITING_APPROVAL" or receipt.get("workflow_version") != WORKFLOW_VERSION:
        return None
    return receipt


def _sales(user, goal, _step):
    source = _source_output(user, goal, "RESEARCH_ANALYST")
    if not source:
        return {
            "status": "BLOCKED", "message": "Research must be executed and owner-attested first.",
            "output": [], "sources": [],
        }
    source_ids = {x.get("prospect_id") for x in source.get("output", []) if isinstance(x, dict)}
    current = [p for p in _latest_prospects(user) if p["id"] in source_ids]
    drafts = [
        {"prospect_id": p["id"], "company": p["company"],
         "channel": "OWNER_REVIEW_ONLY", "sent": False,
         "stage": p["stage"], "next_action": STAGE_ACTIONS[p["stage"]][1],
         "draft_kind": "INTRODUCTION" if p["stage"] == "READY_FOR_REVIEW" else "REVIEW_CHECKLIST",
         "draft": p["draft"] if p["stage"] == "READY_FOR_REVIEW" else STAGE_ACTIONS[p["stage"]][1] + ". Review the actual record before drafting a message."}
        for p in current if p["draft"]
    ]
    # Public search listings are not automatically qualified, imported, or contacted.
    # Draft without assuming that a search title represents a verified company.
    for entry in source.get("output", []):
        if not isinstance(entry, dict) or entry.get("provenance") != "public_search_result_unverified":
            continue
        link = entry.get("website", "")
        if not isinstance(link, str) or not link.startswith("https://"):
            continue
        drafts.append({
            "company": str(entry.get("title") or "")[:180],
            "source_url": link,
            "draft": ("Hello, I'm reaching out from SyncWorks. We're building tools that help "
                      "service businesses coordinate customers, scheduling and operations. "
                      "If your team is interested, would you be open to a brief introduction?"),
            "channel": "OWNER_REVIEW_ONLY", "sent": False,
            "needs_business_identity_verification": True,
        })
    drafts = drafts[:MAX_PROSPECTS]
    if not drafts:
        return {"status": "BLOCKED", "message": "No currently eligible outreach drafts.", "output": [], "sources": []}
    return {
        "status": "AWAITING_APPROVAL",
        "message": "Prepared previously generated outreach drafts for owner review. No messages sent.",
        "output": drafts,
        "sources": [{"type": "approved_workday_receipt", "step_id": source["step_id"],
                     "receipt_id": source["receipt_id"]}],
    }


def _support(user, goal, _step):
    from user_accounts.services.god_mode import is_god_mode
    from user_accounts.models.support_requests import SupportRequest
    from django.db.models import Case, When, Value, IntegerField
    if not is_god_mode(user):
        return {"status":"BLOCKED","message":"Founder authorization required for platform support review.","output":[],"sources":[]}
    active = SupportRequest.objects.filter(status__in=["OPEN","IN_PROGRESS"])
    rows = list(active.annotate(priority_order=Case(
        When(kind="UNLOCK",then=Value(0)),When(kind="BILLING",then=Value(1)),
        When(kind="BUG",then=Value(2)),default=Value(3),output_field=IntegerField()
    )).order_by("priority_order","created_at","id")[:15])
    actions = {"UNLOCK":"Review account access and confirm authorized recovery",
               "BILLING":"Review invoice and payment evidence before replying",
               "BUG":"Reproduce issue and prepare technical handoff",
               "FEATURE":"Record feedback and evaluate impact",
               "OTHER":"Review request and identify next action"}
    return {"status":"AWAITING_APPROVAL","message":"Reviewed active support records; no replies sent or cases closed.",
            "output":[{"support_id":r.pk,"kind":r.kind,"status":r.status,
                       "priority":"HIGH" if r.kind in {"UNLOCK","BILLING","BUG"} else "MEDIUM",
                       "next_action":actions.get(r.kind,actions["OTHER"]),
                       "response_draft":"Thank you for contacting SyncWorks. We are reviewing your request and will confirm the next steps.",
                       "sent":False} for r in rows],
            "sources":[{"type":"platform_support_request","id":r.pk} for r in rows]}


def _chief(user, goal, _step):
    receipts = [
        s["worker_receipt"] for s in goal["steps"]
        if s["role"] in {"RESEARCH_ANALYST", "SALES_MANAGER", "MARKETING_MANAGER", "CUSTOMER_SERVICE"} and s["status"] == "COMPLETED"
        and s.get("verified_by") == "owner" and s.get("worker_receipt")
    ]
    if not receipts:
        return {
            "status": "BLOCKED", "message": "No approved specialist results to summarize.",
            "output": [], "sources": [],
        }
    items = []
    for receipt in receipts:
        items.append({"employee": receipt["role"], "records": len(receipt.get("output", [])),
                      "result": receipt.get("message", ""), "source_receipt_id": receipt["receipt_id"]})
    return {
        "status": "AWAITING_APPROVAL",
        "message": "Compiled owner-verified activity; this is not proof of external delivery or sales.",
        "output": items,
        "sources": [{"type": "approved_workday_receipt", "receipt_id": x["receipt_id"]} for x in receipts],
    }


def _marketing(user, goal, _step):
    """Prepare an unsent campaign outline from approved in-goal research."""
    source = _source_output(user, goal, "RESEARCH_ANALYST")
    if not source:
        return {"status": "BLOCKED", "message": "Owner-approved Research Analyst results are required before a campaign draft.",
                "output": [], "sources": []}
    approved_ids = {item.get("prospect_id") for item in source.get("output", []) if isinstance(item, dict)}
    companies = [{"company": p["company"], "source_url": p["website"], "niche": p["niche"]}
                 for p in _latest_prospects(user) if p["id"] in approved_ids]
    # Do not use suppressed prospects or unverified public snippets as campaign targets.
    if not companies:
        return {"status": "BLOCKED", "message": "The approved research contains no usable company records.",
                "output": [], "sources": []}
    return {
        "status": "AWAITING_APPROVAL",
        "message": "Prepared a review-only marketing outline from owner-approved prospect research. No campaign was published.",
        "output": [
            {"title": "Internal campaign draft", "channel": "OWNER_REVIEW_ONLY", "sent": False,
             "draft": "Proposed theme: explain SyncWorks scheduling, service coordination, and business operations. "
                      "Verify company suitability, claims, and consent before any outreach.",
             "records": len(companies), "companies": companies,
             "deliverables": [
                 {"kind": "ORGANIC_SOCIAL_DRAFT", "text": "Run a local service business? Explore SyncWorks for customer requests, scheduling and operations. Ask us for a demo."},
                 {"kind": "DEMO_OUTLINE", "text": "Show customer request intake, scheduling and business workflow. Verify available features and current pricing before the demo."},
                 {"kind": "MEASUREMENT_PLAN", "metrics": ["published_posts", "inbound_inquiries", "demos_booked", "verified_signups"], "actuals": None}
             ]}
        ],
        "sources": [{"type": "approved_workday_receipt", "receipt_id": source["receipt_id"]}],
    }


def _executive_assistant(user, goal, _step):
    """Organize only previously owner-attested results from this goal."""
    prior = [
        step for step in goal["steps"]
        if step["role"] != "EXECUTIVE_ASSISTANT" and step["status"] == "COMPLETED"
        and step.get("verified_by") == "owner" and step.get("worker_receipt")
    ]
    if not prior:
        return {"status": "BLOCKED", "message": "At least one verified specialist result is required for the executive briefing.",
                "output": [], "sources": []}
    return {
        "status": "AWAITING_APPROVAL",
        "message": "Organized owner-attested work into an internal briefing; no calendar events or emails were created.",
        "output": [
            {"employee": step["role"], "result": step["worker_receipt"].get("message", ""),
             "source_receipt_id": step["worker_receipt"]["receipt_id"]}
            for step in prior[:MAX_PROSPECTS]
        ],
        "sources": [
            {"type": "approved_workday_receipt", "receipt_id": step["worker_receipt"]["receipt_id"]}
            for step in prior[:MAX_PROSPECTS]
        ],
    }


HANDLERS = {
    "RESEARCH_ANALYST": _research, "SALES_MANAGER": _sales,
    "MARKETING_MANAGER": _marketing, "CHIEF_OF_STAFF": _chief,
    "EXECUTIVE_ASSISTANT": _executive_assistant, "CUSTOMER_SERVICE": _support,
}


def execute_one(user, goal_id):
    """Execute at most one internal action, protected by account row lock.

    Snapshot and receipt creation happen atomically; existing receipts are not
    replayed. No user-controlled URL is fetched or executed.
    """
    with transaction.atomic():
        user = get_user_model().objects.select_for_update().get(pk=user.pk)
        from .assist_pilot_views import _pilot
        from .workday_pause import is_paused
        if not user.is_active or not _pilot(user):
            return {"code": "invalid_scope", "detail": "Worker authorization is no longer valid."}
        if is_paused(user):
            return {"code": "execution_paused", "detail": "Workday execution is paused."}
        goal = next((g for g in _snapshot(user)["goals"] if g["id"] == goal_id), None)
        if not goal:
            return {"code": "not_found", "detail": "Goal not found."}
        candidate = None
        for item in goal["steps"]:
            if item["role"] not in SUPPORTED or item["status"] not in {"PLANNED", "BLOCKED"}:
                continue
            attempts = AuditLog.objects.filter(
                actor=user, action=WORKED,
                metadata__goal_id=goal_id, metadata__step_id=item["id"],
            ).count()
            if attempts >= MAX_ATTEMPTS:
                continue
            # Do not consume retries for work that needs the owner's review.
            if item["role"] in {"SALES_MANAGER", "MARKETING_MANAGER"} and not _source_output(
                user, goal, "RESEARCH_ANALYST"
            ):
                continue
            if item["role"] == "EXECUTIVE_ASSISTANT" and not any(
                step["role"] != "EXECUTIVE_ASSISTANT" and step["status"] == "COMPLETED"
                and step.get("verified_by") == "owner" and step.get("worker_receipt")
                for step in goal["steps"]
            ):
                continue
            if item["role"] == "CHIEF_OF_STAFF" and not any(
                _source_output(user, goal, role)
                for role in ("RESEARCH_ANALYST", "SALES_MANAGER", "MARKETING_MANAGER", "CUSTOMER_SERVICE")
            ):
                continue
            candidate = item
            break
        if candidate is None:
            return {"code": "no_action", "detail": "No runnable step. Check source records, approvals or retry limits."}
        public_attempt = (
            candidate["role"] == "RESEARCH_ANALYST"
            and goal.get("source_mode") == "PUBLIC_SEARCH"
            and os.environ.get("SYNC_ASSIST_LIVE_RESEARCH_ENABLED") == "true"
            and bool(os.environ.get("SERPER_API_KEY", "").strip())
        )
        if public_attempt:
            # Until the provider adapter reserves a known maximum via
            # assist_pilot_budget.reserve_paid_tool, public paid requests
            # must fail closed. An observed daily request count is NOT a USD cap.
            return {"code": "budget_exhausted", "detail": "Paid web research is disabled until the $10 shared budget is enforced at the provider boundary."}
        try:
            result = HANDLERS[candidate["role"]](user, goal, candidate)
        except Exception:
            # Do not publish raw internal errors or fabricate a completion.
            result = {"status": "BLOCKED", "message": "Internal worker error. Review server logs.",
                      "output": [], "sources": []}
        from uuid import uuid4
        receipt = {
            "receipt_id": str(uuid4()),
            "workflow_version": WORKFLOW_VERSION, "goal_id": goal_id,
            "step_id": candidate["id"], "role": candidate["role"],
            "status": result["status"], "message": result["message"],
            "output": result["output"], "sources": result["sources"],
            "external_actions": 0, "messages_sent": 0,
            "model_calls": 0, "reported_model_cost_usd": "0.00",
            "provider_requests": 1 if public_attempt else 0,
            "execution_type": "deterministic_internal_read_or_draft",
        }
        AuditLog.objects.create(actor=user, action=WORKED, metadata=receipt)
        # The receipt itself describes a draft/checkpoint, never a verified completion.
        return {"code": "executed", "receipt": receipt}
