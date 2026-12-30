"""Owner-only KPI foundation for server-recorded request lifecycle events.

No estimates/backfills. The event receipt is the source of truth, not current
ticket status, free-form messages, GPS, or mutable timestamp columns.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median

from django.utils import timezone

from user_accounts.models import AuditLog, Ticket
from user_accounts.services.tickets import business_routing_unlocked, marketplace_tickets_for_business

ACTION = "customer_request.lifecycle.v1"
KNOWN = {
    "created", "marketplace_submitted", "direct_assigned", "provider_assigned", "marketplace_passed",
    "provider_accepted", "provider_declined", "customer_rerouted", "customer_cancelled",
    "scheduled", "en_route", "on_site", "started", "completed", "invoice_sent",
    "quote_requested", "quote_sent", "quote_approved", "quote_rejected", "awaiting_approval",
}
DURATIONS = {
    "assignment_to_accept": ("direct_assigned", "provider_accepted"),
    "accept_to_schedule": ("provider_accepted", "scheduled"),
    "dispatch_to_arrival": ("en_route", "on_site"),
    "work_start_to_completion": ("started", "completed"),
    "accept_to_completion": ("provider_accepted", "completed"),
}


def summarize_recorded_events(rows, *, business_id, starts_at, ends_at):
    """Pure aggregation scoped to one business and a bounded event window.

    Only event pairs wholly observed in the window are sampled. A decline or
    explicit reroute breaks the current attempt so a new provider's completion
    can never be attributed to an earlier accepted attempt.
    """
    receipts = []
    for row in rows:
        stamp, meta = row.get("created_at"), row.get("metadata")
        if not isinstance(meta, dict) or meta.get("business_id") != business_id:
            continue
        if not stamp or not starts_at <= stamp < ends_at:
            continue
        ticket_id, event = meta.get("ticket_id"), meta.get("event")
        if not isinstance(ticket_id, int) or ticket_id <= 0 or event not in KNOWN:
            continue
        route=meta.get("route_origin")
        if route not in {"DIRECT", "MARKETPLACE"}:
            route = "UNKNOWN"
        receipts.append((stamp, row.get("id") or 0, ticket_id, event, route))
    receipts.sort()
    counts, tickets, attempts, sample_seconds = Counter(), set(), defaultdict(dict), defaultdict(list)
    post_accept_declines = 0
    marketplace_decisions = {}
    for stamp, _, ticket_id, event, route in receipts:
        attempt = attempts[ticket_id]
        # A duplicate identical observed transition does not create a second
        # sample. Explicit reassignment/reroute can start a new observed attempt.
        if event in {"direct_assigned", "provider_assigned"}:
            if attempt.get("last_event") == event:
                continue
            attempt.clear()
        if event in {"provider_declined", "customer_rerouted", "customer_cancelled"}:
            if attempt.get("last_event") == event:
                continue
            if event == "provider_declined" and "provider_accepted" in attempt:
                post_accept_declines += 1
            counts[event] += 1
            tickets.add(ticket_id)
            attempt.clear()
            attempt["last_event"] = event
            continue
        if event in attempt:
            continue
        counts[event] += 1
        tickets.add(ticket_id)
        if route == "MARKETPLACE" and event in {"provider_accepted", "marketplace_passed"}:
            marketplace_decisions.setdefault(ticket_id, event)
        attempt[event] = stamp
        attempt["last_event"] = event
        for label, (start_event, end_event) in DURATIONS.items():
            if event == end_event and start_event in attempt:
                interval = (stamp - attempt[start_event]).total_seconds()
                if interval >= 0:
                    sample_seconds[label].append(interval)
    durations = {}
    for key in DURATIONS:
        samples = sample_seconds[key]
        durations[key] = {
            "sample_count": len(samples),
            "median_seconds": round(median(samples), 2) if samples else None,
            "mean_seconds": round(sum(samples) / len(samples), 2) if samples else None,
        }
    marketplace_accepted = sum(event == "provider_accepted" for event in marketplace_decisions.values())
    marketplace_passed = sum(event == "marketplace_passed" for event in marketplace_decisions.values())
    return {
        "recorded_ticket_count": len(tickets),
        "recorded_marketplace_decisions": {
            "accepted": marketplace_accepted, "passed": marketplace_passed,
            "denominator_distinct_tickets_with_first_recorded_decision": len(marketplace_decisions),
            "accept_share_of_recorded_decisions": round(marketplace_accepted / len(marketplace_decisions), 4) if marketplace_decisions else None,
            "definition": "Observed first decision per business and ticket in this window, not eligible lead exposure or conversion.",
        },
        "event_counts": {key: counts[key] for key in sorted(KNOWN)},
        "recorded_post_accept_declines": post_accept_declines,
        "durations": durations,
        "unavailable": {
            "lead_acceptance_rate": "No verified eligible-offer exposure denominator.",
            "on_time_completion_rate": "No immutable promised deadline event.",
            "no_show_rate": "No verified no-show event and appointment denominator.",
            "technician_utilization": "No verified scheduled versus worked-hour ledger linked here.",
            "first_time_fix_rate": "No verified rework relationship and denominator.",
            "invoice_total_collected_refunded": "Requires separate invoice, settlement and refund records; not inferred from lifecycle.",
            "sales_conversion_retention": "Requires stable prospect and repeat-customer cohorts.",
        },
    }


def owner_lifecycle_snapshot(business, *, days=30, now=None):
    now = now or timezone.now()
    starts = now - timedelta(days=days)
    # History stays with the business recorded in the event even when a
    # customer subsequently chooses a different business. Exclude demo,
    # imported, deleted and explicitly excluded records from operational KPIs.
    events = AuditLog.objects.filter(
        action=ACTION, metadata__business_id=business.pk, created_at__gte=starts,
        created_at__lt=now,
    ).order_by("created_at", "pk").values("id", "created_at", "metadata")
    rows = [] if business.is_demo or business.exclude_from_kpis else list(events)
    ids = {
        row["metadata"].get("ticket_id") for row in rows
        if isinstance(row.get("metadata"), dict) and isinstance(row["metadata"].get("ticket_id"), int)
    }
    verified_ids = set(Ticket.objects.filter(
        pk__in=ids, service_request__isnull=False, is_imported=False,
        exclude_from_operational_kpis=False,
    ).values_list("pk", flat=True))
    rows = [row for row in rows if row["metadata"].get("ticket_id") in verified_ids]
    result = summarize_recorded_events(rows, business_id=business.pk, starts_at=starts, ends_at=now)
    # Point-in-time queue count is not a cumulative exposure denominator or
    # paid entitlement. A held/locked/not-opted-in business has no asserted count.
    count = None
    if business_routing_unlocked(business) and business.accepts_marketplace_tickets and not business.is_demo and not business.exclude_from_kpis:
        count = marketplace_tickets_for_business(business).count()
    return {
        "business_id": business.pk, "source": ACTION,
        "window_start": starts.isoformat(), "window_end_exclusive": now.isoformat(),
        "eligible_open_requests_now": count,
        "coverage_note": "Observed server lifecycle events only; historical gaps are not estimated. Duration samples require both recorded events within this window. No paid-plan entitlement is asserted.",
        **result,
    }
