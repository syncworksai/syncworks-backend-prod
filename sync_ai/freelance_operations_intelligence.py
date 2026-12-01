"""Founder-only, zero-model-cost freelance opportunity triage.

This is a deterministic internal assessment of explicitly supplied attributes.
It does not browse Upwork, determine actual eligibility, or submit applications.
"""
from __future__ import annotations

import math

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .freelance_pilot_views import FounderFreelancePermission, FreelanceThrottle
from .freelance_project_economics import estimate_project_economics

CATEGORIES = {
    "RESEARCH": {"fit": 3, "worker": "Research Agent", "tasks": ["Collect sources", "Build a cited findings tracker"]},
    "SPREADSHEET": {"fit": 3, "worker": "Spreadsheet Agent", "tasks": ["Clean and normalize rows", "Run formula and duplicate checks"]},
    "DOCUMENT": {"fit": 3, "worker": "Document Agent", "tasks": ["Draft or format the document", "Run consistency and formatting QA"]},
    "DATA_ENTRY": {"fit": 2, "worker": "Operations Agent", "tasks": ["Prepare import-ready data", "Check source-to-output accuracy"]},
    "VOICE": {"fit": 0, "worker": "Human Performer", "tasks": ["Review the recording requirements", "Organize recording checklists"]},
    "PHONE_CALLS": {"fit": 0, "worker": "Human Caller", "tasks": ["Prepare call scripts", "Organize the response log"]},
    "OTHER": {"fit": 1, "worker": "Operations Agent", "tasks": ["Break down client requirements", "Identify manual execution steps"]},
}
MAX_JOBS = 12
TIERS = {"fewer_than_5": 3, "5_to_10": 2, "10_to_15": 1, "15_to_20": 0, "20_to_50": -2, "50_plus": -4, "unknown": -1}
FIELDS = {"job_id", "title", "category", "payment_verified", "proposal_competition", "scope_clear", "client_has_hires", "human_performance_required", "budget_usd", "project_total_usd", "participants", "hours_per_person", "extra_hours_per_person", "contract_active", "qa_revisions_defined"}


def assess(row):
    if not isinstance(row, dict) or set(row) - FIELDS:
        raise ValueError("Each job must contain supported assessment fields only.")
    identifier = row.get("job_id")
    title = row.get("title")
    category = row.get("category")
    competition = row.get("proposal_competition", "unknown")
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 72 or not identifier.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Each job needs a safe job_id (1–72 alphanumeric characters).")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
        raise ValueError("Each job needs a title of 1–160 characters.")
    if not isinstance(category, str) or not isinstance(competition, str) or category not in CATEGORIES or competition not in TIERS:
        raise ValueError("Unknown job category or proposal competition.")
    for name in ("payment_verified", "scope_clear", "client_has_hires", "human_performance_required", "contract_active", "qa_revisions_defined"):
        if name in row and type(row[name]) is not bool:
            raise ValueError(f"{name} must be a boolean.")
    budget = row.get("budget_usd")
    if budget is not None:
        if type(budget) not in (int, float) or not math.isfinite(budget) or not 0 <= budget <= 100000:
            raise ValueError("budget_usd must be a finite number from 0 to 100000.")
    economics = estimate_project_economics(row)
    info = CATEGORIES[category]
    human = row.get("human_performance_required", category in {"VOICE", "PHONE_CALLS"})
    score = info["fit"] + TIERS[competition]
    if row.get("payment_verified") is True:
        score += 2
    elif row.get("payment_verified") is False:
        score -= 3
    if row.get("scope_clear") is True:
        score += 2
    elif row.get("scope_clear") is False:
        score -= 2
    if row.get("client_has_hires") is True:
        score += 1
    if human:
        score -= 2
    reasons = []
    if human:
        reasons.append("Real human participation is required; do not use AI to impersonate a performer or caller.")
    if row.get("payment_verified") is False:
        reasons.append("Client payment method is not verified; review payment protection before accepting work.")
    if row.get("scope_clear") is False:
        reasons.append("Clarify deliverables and effort before proposing a price.")
    if competition == "50_plus":
        reasons.append("High application competition; prioritize other comparable jobs.")
    if row.get("payment_verified") is None:
        reasons.append("Payment verification has not been established.")
    if budget is None:
        reasons.append("Budget not independently verified.")
    if row.get("contract_active") is False:
        reasons.append("No active contract verified; do not begin client work.")
    if row.get("qa_revisions_defined") is False:
        reasons.append("Client has not agreed to a paid QA and revision policy.")
    if human:
        verdict = "HUMAN_REQUIRED"
    elif row.get("payment_verified") is False or row.get("scope_clear") is False:
        verdict = "VERIFY_FIRST"
    elif score >= 6:
        verdict = "PRIORITIZE_REVIEW"
    else:
        verdict = "REVIEW"
    return {
        "job_id": identifier, "title": title.strip(), "category": category, "score": score,
        "verdict": verdict, "worker": info["worker"], "agent_can_prepare": info["tasks"],
        "requires_human_review": True, "warnings": reasons,
        "decision": "HUMAN_APPROVAL_REQUIRED", "economics": economics,
    }


class FreelanceOperationsIntelligenceView(APIView):
    permission_classes = [IsAuthenticated, FounderFreelancePermission]
    throttle_classes = [FreelanceThrottle]

    def get(self, request):
        return Response({
            "agent": "Freelance Operations", "reports_to": "Sydney · Chief of Staff",
            "mode": "RULE_BASED_PILOT", "model_calls": 0, "model_cost_usd": "0.00",
            "upwork_authenticated": False, "auto_apply": False, "client_delivery_enabled": False,
            "available_categories": sorted(CATEGORIES), "max_jobs": MAX_JOBS,
            "economics": "Optional gross equal-split per-person estimates only; no fee or tax assumptions.",
            "notice": "Evaluate founder-supplied job facts only; no live Upwork sync or external actions.",
        })

    def post(self, request):
        payload = request.data
        if not isinstance(payload, dict) or set(payload) != {"jobs"}:
            return Response({"detail": "Supply only a jobs array."}, status=400)
        rows = payload["jobs"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_JOBS:
            return Response({"detail": "Provide 1–12 job records."}, status=400)
        try:
            assessments = [assess(row) for row in rows]
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        ids = [x["job_id"] for x in assessments]
        if len(set(ids)) != len(ids):
            return Response({"detail": "Duplicate job_id is not supported."}, status=400)
        assessments.sort(key=lambda a: (a["verdict"] != "PRIORITIZE_REVIEW", -a["score"], a["job_id"]))
        return Response({
            "agent": "Freelance Operations", "reports_to": "Sydney · Chief of Staff",
            "mode": "RULE_BASED_PILOT", "model_calls": 0, "model_cost_usd": "0.00",
            "ranked": assessments, "external_actions": 0, "proposals_submitted": 0,
            "approval_required": True,
            "notice": "Recommendations use submitted facts, not live Upwork data. This action did not submit or spend anything.",
        })
