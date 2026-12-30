"""Explicit provider archive policy. Archive never changes payment or job state."""
from django.db.models import Q
from user_accounts.models import BusinessMember, InvoiceEvent, PartnerWorkTicket, Ticket, TicketOperationalProfile
from user_accounts.models.billing import Invoice


HISTORY_STATUSES = {Ticket.Status.CANCELLED, Ticket.Status.COMPLETED, Ticket.Status.PAID, Ticket.Status.CLOSED}
ARCHIVE_TERMINAL = {Ticket.Status.CANCELLED, Ticket.Status.PAID, Ticket.Status.CLOSED}


def authorized(ticket, user, business):
    if not user or not business or ticket.assigned_business_id != business.pk:
        return False
    from user_accounts.services.tickets import business_routing_unlocked
    if not business_routing_unlocked(business):
        return False
    return business.owner_id == user.pk or BusinessMember.objects.filter(
        business=business, user=user, is_active=True, can_close_tickets=True,
    ).exists()


def _recorded_card_settlement(invoice):
    if invoice.status != Invoice.Status.PAID or not invoice.paid_at or invoice.total <= 0 or invoice.amount_paid != invoice.total:
        return False
    # The current external-payment recording path marks PAID for reconciliation;
    # there is no independent reconciled flag. Do not infer settlement from it.
    if invoice.payment_method != Invoice.PaymentMethod.CARD:
        return False
    if invoice.platform_fee_amount > 0 and not (invoice.platform_fee_collected and invoice.platform_fee_collected_at):
        return False
    refs = [v for v in (invoice.stripe_payment_intent_id, invoice.stripe_charge_id) if v]
    return bool(refs and InvoiceEvent.objects.filter(
        invoice=invoice, event_type=InvoiceEvent.EventType.PAID,
        payment_source="SYNC_CARD", external_reference__in=refs, amount=invoice.total,
    ).exists())


def settled_terminal(ticket):
    if ticket.status not in ARCHIVE_TERMINAL or not ticket.assigned_business_id or ticket.is_marketplace:
        return False
    ops = TicketOperationalProfile.objects.filter(ticket=ticket)
    if ops.filter(actual_started_at__isnull=False, actual_finished_at__isnull=True).exists():
        return False
    work_recorded = ops.filter(Q(actual_started_at__isnull=False) | Q(actual_finished_at__isnull=False) | Q(actual_work_seconds__gt=0)).exists()
    # Partner accounting has an independent settlement path; no false archive
    # eligibility until linked partner reconciliation is explicitly modeled.
    if PartnerWorkTicket.objects.filter(source_ticket=ticket).exists():
        return False
    paid = False
    for invoice in Invoice.objects.filter(ticket=ticket):
        if invoice.status == Invoice.Status.VOID and invoice.amount_paid == 0 and not invoice.paid_at and not invoice.stripe_charge_id and not invoice.stripe_transfer_id:
            continue
        if not _recorded_card_settlement(invoice):
            return False
        paid = True
    if ticket.status == Ticket.Status.CANCELLED and paid:
        return False  # a paid cancellation may require a refund/reconciliation
    if ticket.status == Ticket.Status.PAID or ticket.paid_at or ticket.total_amount_cents or ticket.completed_at or ticket.started_at or ticket.on_site_at or ticket.cash_confirmed_at or ticket.actual_customer_amount_cents or ticket.actual_cost_cents or work_recorded:
        return paid
    # Cancelled or closed without work, payment or unresolved invoice.
    return ticket.status in {Ticket.Status.CANCELLED, Ticket.Status.CLOSED}


def capabilities(ticket, user, business):
    allowed = authorized(ticket, user, business)
    return {
        "provider_can_archive": bool(allowed and not ticket.archived_at and settled_terminal(ticket)),
        "provider_can_unarchive": bool(allowed and ticket.archived_at),
    }


def customer_history_q():
    return Q(status__in=HISTORY_STATUSES) | Q(archived_at__isnull=False)
