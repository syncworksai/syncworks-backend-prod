"""Server-authored customer-request receipts; no schema or external delivery.

This ledger covers explicitly instrumented core request transitions only. It does
not claim a historical backfill or a complete event stream of other modules.
"""
from django.db.models import Q
from user_accounts.models import AuditLog, BusinessMember, Ticket, TicketOperationalProfile, TicketQuote
from user_accounts.models.billing import Invoice

ACTION = "customer_request.lifecycle.v1"
EARLY = {Ticket.Status.NEW, Ticket.Status.ASSIGNED, Ticket.Status.ACCEPTED}
FINAL = {Ticket.Status.CANCELLED, Ticket.Status.COMPLETED, Ticket.Status.PAID, Ticket.Status.CLOSED}
REASONS = {"capacity", "area", "service", "timing", "scope", "details", "other"}
LABELS = {
    "created": "Request created", "marketplace_submitted": "Sent to Marketplace",
    "direct_assigned": "Sent to selected business", "provider_assigned": "Business assigned",
    "marketplace_passed": "An eligible business passed", "provider_accepted": "Business accepted",
    "provider_declined": "Business declined; action needed", "customer_rerouted": "Sent to Marketplace by you",
    "customer_cancelled": "Request cancelled by you", "scheduled": "Scheduled", "en_route": "En route",
    "on_site": "On site", "started": "Work started", "completed": "Work completed", "invoice_sent": "Invoice sent",
    "quote_requested": "Quote requested", "quote_sent": "Quote sent", "quote_approved": "Quote approved",
    "quote_rejected": "Quote rejected", "awaiting_approval": "Awaiting approval",
    "archived": "Business archived this request", "restored": "Business restored this request",
}


def events_for(ticket):
    return AuditLog.objects.filter(action=ACTION, metadata__ticket_id=ticket.pk).order_by("created_at", "pk")


def managed(ticket):
    # Internal business quick-intake and imported tickets have no customer
    # ServiceRequest. Older Marketplace records can be identified by queue entry.
    return bool(ticket.service_request_id or ticket.is_marketplace or AuditLog.objects.filter(
        action="marketplace.queue_entered.v1", metadata__ticket_id=ticket.pk).exists())


def append_event(ticket, event, actor, *, previous_status="", business=None, reason_code="", previous_accepted_at=None):
    if event not in LABELS or not managed(ticket):
        return None
    business = business or ticket.assigned_business
    route_origin = "MARKETPLACE" if ticket.is_marketplace or AuditLog.objects.filter(action="marketplace.queue_entered.v1", metadata__ticket_id=ticket.pk).exists() else ("DIRECT" if business else "UNKNOWN")
    details = {
        "ticket_id": ticket.pk, "event": event, "service_id": ticket.category_id, "service_request_id": ticket.service_request_id,
        "business_id": business.pk if business else None,
        "business_name": business.name if business else "",
        "previous_status": str(previous_status or ""), "new_status": str(ticket.status), "route_origin": route_origin,
    }
    if reason_code in REASONS:
        details["reason_code"] = reason_code
    if previous_accepted_at:
        details["previous_accepted_at"] = previous_accepted_at.isoformat()
    return AuditLog.objects.create(actor=actor, action=ACTION, metadata=details)


def latest_resolution(ticket):
    return events_for(ticket).filter(metadata__event__in=["provider_declined", "customer_rerouted", "customer_cancelled"]).last()


def needs_attention(ticket):
    if ticket.assigned_business_id or ticket.is_marketplace or ticket.status != Ticket.Status.NEW:
        return False
    last = latest_resolution(ticket)
    return bool(last and last.metadata.get("event") == "provider_declined")


def requires_review(ticket):
    if ticket.status not in EARLY or any(getattr(ticket, field, None) for field in (
        "scheduled_at", "en_route_at", "on_site_at", "started_at", "awaiting_approval_at", "completed_at",
        "invoiced_at", "paid_at", "closed_at", "cancelled_at", "cash_confirmed_at", "archived_at",
        "cash_fee_invoiced_month", "total_amount_cents", "assigned_member_id",
    )):
        return True
    if Invoice.objects.filter(ticket=ticket).exists() or TicketQuote.objects.filter(ticket=ticket).exists():
        return True
    if TicketOperationalProfile.objects.filter(ticket=ticket).filter(
        Q(scheduled_start__isnull=False) | Q(scheduled_end__isnull=False) | Q(actual_started_at__isnull=False) | Q(actual_finished_at__isnull=False)
    ).exists():
        return True
    # Partner-dispatched work must not be silently unwound.
    from user_accounts.models import PartnerWorkTicket
    return PartnerWorkTicket.objects.filter(source_ticket=ticket).exists()


def can_cancel(ticket):
    return managed(ticket) and not ticket.assigned_business_id and not requires_review(ticket) and ticket.status == Ticket.Status.NEW


def can_reroute(ticket):
    if not can_cancel(ticket) or ticket.is_marketplace or not ticket.category_id:
        return False
    from user_accounts.services.tickets import valid_marketplace_zip, _ticket_zip
    cat = ticket.category
    return bool(cat.is_active and cat.key != "syncworks-demo-hvac" and not cat.children.filter(is_active=True).exists() and valid_marketplace_zip(_ticket_zip(ticket)))


def customer_projection(ticket):
    if not managed(ticket):
        return None
    if ticket.status == Ticket.Status.CANCELLED:
        state = "cancelled"
    elif ticket.status in {Ticket.Status.COMPLETED, Ticket.Status.PAID, Ticket.Status.CLOSED}:
        state = "completed"
    elif needs_attention(ticket):
        state = "needs_attention" if not requires_review(ticket) else "review_required"
    elif ticket.assigned_business_id:
        state = "active"
    elif requires_review(ticket):
        state = "review_required"
    else:
        state = "open"
    result = []
    for row in events_for(ticket):
        details = row.metadata
        event = details.get("event")
        if event not in LABELS:
            continue
        projected = {"type": event, "at": row.created_at.isoformat(), "label": LABELS[event], "ticket_number": ticket.pk}
        if event != "marketplace_passed" and details.get("business_name"):
            projected["business_name"] = details["business_name"]
        result.append(projected)
    return {"state":state, "can_cancel":can_cancel(ticket), "can_reroute":can_reroute(ticket), "requires_review_for_changes":requires_review(ticket), "events":result}


def provider_can_decline_assigned(ticket, user, business):
    if not user or not business or not ticket.customer_visible or ticket.assigned_business_id != business.pk or not managed(ticket) or requires_review(ticket):
        return False
    from user_accounts.services.tickets import business_routing_unlocked
    if not business_routing_unlocked(business):
        return False
    return business.owner_id == user.pk or BusinessMember.objects.filter(business=business, user=user, is_active=True, can_assign_tickets=True).exists()
