"""Deterministic, zero-provider-call gig economics for Sydney's freelance triage.

Only evaluate explicitly supplied estimates. Do not imply a quote, signed contract,
confirmed fee, or payment protection. Human work stays human.
"""
from __future__ import annotations

import math


def estimate_project_economics(row):
    """Return an optional equal-split economics assessment; never perform writes."""
    fields = ("project_total_usd", "participants", "hours_per_person", "extra_hours_per_person")
    if not any(field in row for field in fields):
        return None
    if not all(field in row for field in fields[:3]):
        raise ValueError("project_total_usd, participants, and hours_per_person must be provided together.")
    total = row["project_total_usd"]
    participants = row["participants"]
    hours = row["hours_per_person"]
    extra = row.get("extra_hours_per_person", 0)
    if type(total) not in (float, int) or not math.isfinite(total) or not 0 <= total <= 100000:
        raise ValueError("project_total_usd must be a finite amount between 0 and 100000.")
    if type(participants) is not int or not 1 <= participants <= 20:
        raise ValueError("participants must be an integer from 1 to 20.")
    for name, val in (("hours_per_person", hours), ("extra_hours_per_person", extra)):
        if type(val) not in (float, int) or not math.isfinite(val) or not 0 <= val <= 2000:
            raise ValueError(f"{name} must be a finite nonnegative number no higher than 2000.")
    if hours + extra <= 0:
        raise ValueError("Total estimated hours per person must be greater than zero.")
    gross_share = total / participants
    rate = gross_share / (hours + extra)
    return {
        "calculation_basis": "Assumes equal payment split; not verified by provider.",
        "gross_share_per_person_usd": round(gross_share, 2),
        "effective_hourly_gross_usd": round(rate, 2),
        "hours_per_person_including_extra": round(hours + extra, 2),
        "excludes": "Platform fees, taxes, payment transfer costs, unplanned retakes and delays.",
        "warning": "Negotiate a paid scope and written QA/revision limits before starting." if extra > 0 else "Allow for setup, reviews, retakes and administration before committing.",
    }
