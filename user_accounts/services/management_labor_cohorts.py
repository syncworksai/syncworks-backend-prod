"""Synthetic-only future-source contract for management labor cohorts.

No live ORM/API binding: current technician actions are not a verified interval
ledger and invoice/quote quantities are not verified labor hours. This pure
function must not be fed inferred durations, free-text units, or private GPS.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from statistics import median

MIN_COHORT = 5


@dataclass(frozen=True)
class VerifiedLaborJob:
    business_id: int
    ticket_id: int
    service_leaf_id: int | None
    complexity_key: str | None
    completed_at: datetime
    exact_service_verified: bool
    complexity_verified: bool
    active_intervals_verified: bool
    active_seconds: int | None
    travel_seconds: int | None
    parts_pause_seconds: int | None
    other_pause_seconds: int | None
    missing_timestamp_count: int
    approved_correction_count: int
    pending_correction_count: int
    quoted_labor_seconds: int | None
    quoted_labor_verified: bool
    billed_labor_seconds: int | None
    billed_labor_verified: bool
    excluded: bool = False


def _seconds(value):
    return type(value) is int and value >= 0


def _hours(seconds):
    return float((Decimal(str(seconds))/Decimal(3600)).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP))


def _distribution(values):
    if len(values)<MIN_COHORT:
        return {"sample_count":len(values),"median_hours":None,"mean_hours":None}
    return {"sample_count":len(values),"median_hours":_hours(median(values)),
            "mean_hours":_hours(Decimal(sum(values))/Decimal(len(values)))}


def _pairs(pairs):
    if len(pairs)<MIN_COHORT:
        return {"sample_count":len(pairs),"actual":None,"basis":None,"difference":None}
    actual=[x[0] for x in pairs]; basis=[x[1] for x in pairs]
    return {"sample_count":len(pairs),"actual":_distribution(actual),"basis":_distribution(basis),
            "difference":_distribution([a-b for a,b in pairs])}


def management_labor_cohorts(jobs, *, business_id, starts_at, ends_at):
    """Per-job total verified crew labor, exact service and approved complexity.

    One row per job from a future authoritative reconciler. Duplicate tickets
    are held, not counted twice. Individual performance/rank is deliberately
    not returned. Comparison uses matching jobs on each separate quote/bill basis.
    """
    rows=[j for j in jobs if j.business_id==business_id and not j.excluded
          and starts_at<=j.completed_at<ends_at]
    counts={}
    for j in rows: counts[j.ticket_id]=counts.get(j.ticket_id,0)+1
    duplicates={tid for tid,n in counts.items() if n>1}
    invalid_scope=0
    grouped={}
    for j in rows:
        if j.ticket_id in duplicates:
            continue
        if not j.exact_service_verified or not j.complexity_verified or not j.service_leaf_id or not j.complexity_key:
            invalid_scope+=1
            continue
        grouped.setdefault((j.service_leaf_id,j.complexity_key),[]).append(j)
    results=[]
    for (service,complexity),cohort in sorted(grouped.items()):
        valid=[j for j in cohort if j.active_intervals_verified and _seconds(j.active_seconds)
               and j.missing_timestamp_count==0 and j.pending_correction_count==0]
        quote=[(j.active_seconds,j.quoted_labor_seconds) for j in valid
               if j.quoted_labor_verified and _seconds(j.quoted_labor_seconds)]
        billed=[(j.active_seconds,j.billed_labor_seconds) for j in valid
                if j.billed_labor_verified and _seconds(j.billed_labor_seconds)]
        results.append({
            "service_leaf_id":service,"complexity_key":complexity,"observed_jobs":len(cohort),
            "complete_active_labor_jobs":len(valid),
            "missing_timestamp_count":sum(max(j.missing_timestamp_count,0) for j in cohort),
            "approved_correction_count":sum(max(j.approved_correction_count,0) for j in cohort),
            "pending_correction_count":sum(max(j.pending_correction_count,0) for j in cohort),
            "active_labor":_distribution([j.active_seconds for j in valid]),
            # These are separately verified intervals, never subtracted from
            # wall clock or included as productive labor.
            "travel":_distribution([j.travel_seconds for j in valid if _seconds(j.travel_seconds)]),
            "parts_pause":_distribution([j.parts_pause_seconds for j in valid if _seconds(j.parts_pause_seconds)]),
            "other_pause":_distribution([j.other_pause_seconds for j in valid if _seconds(j.other_pause_seconds)]),
            "actual_vs_quoted_labor":_pairs(quote),
            "actual_vs_billed_labor":_pairs(billed),
        })
    return {"business_id":business_id,"window_start":starts_at.isoformat(),"window_end_exclusive":ends_at.isoformat(),
            "status":"synthetic_contract_only","minimum_complete_comparable_jobs":MIN_COHORT,
            "duplicate_ticket_count_held":len(duplicates),"unverified_service_or_complexity_jobs":invalid_scope,
            "cohorts":results,"individual_technician_comparison":"not implemented; management human review only"}
