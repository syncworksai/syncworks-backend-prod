"""Held pure policy design. No model, route, writes, notification or fee.

The real activation needs an immutable event ledger, reviewed policy snapshots,
customer/owner scope, row locks, idempotency, and acceptance/change concurrency
tests. These values are proposals only, never operational authorization.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from .advance_ride import unique_local_instant, zone_for

UTC = timezone.utc
LATE_TERMS = "After cutoff, an operator must review the cancellation. No automatic fee or charge."
FREE_TERMS = "Cancellation requested at or before the reviewed cutoff is free. Accepted rides still require operator acknowledgement."


def reviewed_priority(value=None):
    """Customer preference only, never a scheduling or capacity decision."""
    if value is None:return "STANDARD"
    if not isinstance(value,str) or value not in ("STANDARD","TIME_SENSITIVE"):
        raise ValueError("Choose a supported request preference.")
    return value


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Use an explicit aware timestamp.")
    return value.astimezone(UTC)


def _naive_clock(value):
    if not isinstance(value,time) or value.tzinfo is not None:
        raise ValueError("Enter a local wall-clock time.")
    return value


@dataclass(frozen=True)
class CancellationSnapshot:
    policy_revision: str
    timezone_name: str
    ride_date: date
    pickup_start: datetime
    configured_local_cutoff: time
    cutoff: datetime
    free_terms: str = FREE_TERMS
    late_terms: str = LATE_TERMS


def reviewed_snapshot(*, policy_revision, timezone_name, ride_date, pickup_time, cancellation_time):
    """Freeze local cutoff at request review; never reinterpret old requests."""
    if not isinstance(policy_revision,str) or not 1<=len(policy_revision)<=80 or any(not c.isprintable() for c in policy_revision):
        raise ValueError("Review an exact policy revision.")
    if not isinstance(ride_date,date) or isinstance(ride_date,datetime):
        raise ValueError("Choose an explicit ride date.")
    zone=zone_for(timezone_name)
    pickup=unique_local_instant(ride_date,_naive_clock(pickup_time),zone)
    cutoff=unique_local_instant(ride_date,_naive_clock(cancellation_time),zone)
    # Never promise a free cancellation after the requested pickup begins.
    return CancellationSnapshot(policy_revision,timezone_name,ride_date,pickup,cancellation_time,min(cutoff,pickup))


@dataclass(frozen=True)
class CancellationPlan:
    prior_status: str
    proposed_status: str
    event: str
    requested_at: datetime
    reviewed_cutoff: datetime
    free_by_request_time: bool
    requires_owner_acknowledgement: bool
    automatic_fee: bool = False
    dispatch_confirmed: bool = False


def propose_cancellation(*, snapshot, status, requested_at, work_started=False):
    if not isinstance(snapshot,CancellationSnapshot) or type(work_started) is not bool:
        raise ValueError("Reviewed policy and work-state evidence are required.")
    when=_aware(requested_at)
    free=when<=snapshot.cutoff
    if status in ("CANCELLED","DECLINED"):
        return CancellationPlan(status,status,"ALREADY_TERMINAL",when,snapshot.cutoff,free,False)
    if work_started or status in ("IN_PROGRESS","COMPLETED","INVOICED","PAID"):
        # Never silently cancel or change work/settled history even if a
        # previously published cutoff would otherwise be free.
        return CancellationPlan(status,status,"POST_WORK_MANUAL_REVIEW",when,snapshot.cutoff,free,True)
    if status not in ("REQUESTED","ACCEPTED"):
        raise ValueError("Unsupported ride state; review manually.")
    if status=="REQUESTED" and free:
        return CancellationPlan(status,"CANCELLED","CUSTOMER_WITHDRAWN_PREACCEPT",when,snapshot.cutoff,True,False)
    if free:
        return CancellationPlan(status,"CANCELLATION_REQUESTED","CUSTOMER_CANCEL_REQUESTED",when,snapshot.cutoff,True,True)
    return CancellationPlan(status,"CANCELLATION_REVIEW","CUSTOMER_LATE_CANCEL_REVIEW",when,snapshot.cutoff,False,True)


@dataclass(frozen=True)
class CancellationAcknowledgement:
    proposed_status: str | None
    event: str
    requested_at: datetime
    acknowledged_at: datetime
    free_by_request_time: bool
    automatic_fee: bool = False


def acknowledge_cancellation(*, plan, owner_acknowledged_at, work_started=False):
    """Pure proposed acknowledgement, never an authorization or database write."""
    if not isinstance(plan,CancellationPlan) or type(work_started) is not bool:
        raise ValueError("Use a reviewed cancellation request.")
    when=_aware(owner_acknowledged_at)
    if when<plan.requested_at:
        raise ValueError("Acknowledgement cannot precede request.")
    if plan.proposed_status not in ("CANCELLATION_REQUESTED","CANCELLATION_REVIEW") or not plan.requires_owner_acknowledgement:
        raise ValueError("No pending cancellation acknowledgement.")
    if work_started:
        return CancellationAcknowledgement(None,"POST_WORK_MANUAL_REVIEW",plan.requested_at,when,plan.free_by_request_time)
    # The customer request timestamp, not the owner's reply time, governs
    # cutoff classification. Late review never authorizes collection.
    return CancellationAcknowledgement("CANCELLED","OWNER_ACKNOWLEDGED_CANCELLATION",plan.requested_at,when,plan.free_by_request_time)


@dataclass(frozen=True, repr=False)
class TripRevision:
    revision: str
    requested_start: datetime
    pickup_address: str
    dropoff_address: str
    pickup_zip: str
    destination_zip: str
    luggage_count: int | None = None


@dataclass(frozen=True, repr=False)
class ChangeProposal:
    current: TripRevision
    proposed: TripRevision
    requested_at: datetime
    event: str
    current_status: str
    owner_acknowledgement_required: bool
    revalidation_required: bool = True
    automatic_fee: bool = False
    overwrote_current: bool = False


def propose_change(*, current, proposed, status, requested_at, work_started=False):
    """Hold a separate proposed revision. Eligibility is always rechecked later."""
    if not isinstance(current,TripRevision) or not isinstance(proposed,TripRevision) or type(work_started) is not bool:
        raise ValueError("Review distinct immutable trip revisions.")
    when=_aware(requested_at)
    if work_started or status not in ("REQUESTED","ACCEPTED"):
        raise ValueError("Changes require manual review after work or terminal state.")
    if current.revision==proposed.revision or _aware(proposed.requested_start)<=when:
        raise ValueError("Provide a new future trip revision.")
    return ChangeProposal(current,proposed,when,"CUSTOMER_CHANGE_REVIEW_REQUESTED",status,status=="ACCEPTED")
