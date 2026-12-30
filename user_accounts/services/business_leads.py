"""Read-only lead review. Real count/upgrade/alerts intentionally unavailable."""
from django.utils import timezone


def held_marketplace_review(business_id):
    return {
        "business_id": business_id,
        "status": "unavailable",
        "scope_version": None,
        "entitlement_verified": False,
        "eligible_count": None,
        "upgrade_enabled": False,
        "email_alerts_enabled": False,
    }


def _verified_entitlement(business, entitlement, now):
    return bool(
        business.is_active
        and entitlement
        and entitlement.business_id == business.pk
        and entitlement.state == "VERIFIED"
        and entitlement.plan in ("LEADS", "FULL")
        and entitlement.provider_subscription_id
        and entitlement.provider_price_id
        and entitlement.verified_at
        and entitlement.verified_at <= now
        and entitlement.verified_through
        and entitlement.verified_through > now
    )


def eligible_count_preview(*, business, entitlement, strict_queryset, now=None):
    """Offline candidate only. Future caller must pin strict_queryset to exact service/geo helper.

    Never used by a route until plan pricing, settlement and strict routing are verified.
    """
    now = now or timezone.now()
    if not _verified_entitlement(business, entitlement, now):
        return None
    return strict_queryset(business).count()


def email_alert_preview(*, business, entitlement, verification, strict_queryset, ticket_id, now=None):
    """Offline candidate: no email, enqueue, customer details, or recipient exposure.

    Exact eligibility must be checked again at any future send; never use the old broad helper.
    """
    now = now or timezone.now()
    if not _verified_entitlement(business, entitlement, now):
        return None
    address = (business.business_email or "").strip()
    if (
        not address
        or not verification
        or verification.business_id != business.pk
        or not verification.email_verified
        or verification.status != "VERIFIED"
        or entitlement.alert_consent_owner_id != business.owner_id
        or entitlement.alert_consent_address.strip() != address
        or not entitlement.alert_consent_at
        or entitlement.alert_consent_at > now
        or not strict_queryset(business).filter(pk=ticket_id).exists()
    ):
        return None
    return {
        "subject": "New eligible SyncWorks lead",
        "body": "A new opportunity matches your business. Sign in to SyncWorks to review your eligible leads.",
    }

def accepted_provider_preview(*, customer_id, ticket, business, entitlement, now=None):
    """Customer-only read model candidate, not wired to live serialization."""
    now = now or timezone.now()
    if (
        not customer_id
        or not ticket.customer_visible
        or ticket.archived_at is not None
        or not ticket.accepted_at
        or ticket.accepted_at > now
        or ticket.customer_id != customer_id
        or ticket.assigned_business_id != business.pk
        or ticket.status not in (
            "ACCEPTED", "SCHEDULED", "EN_ROUTE", "ON_SITE", "IN_PROGRESS",
            "NEEDS_QUOTE", "QUOTED", "QUOTE_REJECTED", "APPROVED",
            "AWAITING_APPROVAL", "COMPLETED", "INVOICED", "PAID", "CLOSED"
        )
    ):
        return None
    text = "Independent service provider. Confirm service and payment arrangements with the business."
    if _verified_entitlement(business, entitlement, now):
        if entitlement.plan == "LEADS":
            text = "Independent provider using SyncWorks Leads — arrange service/payment directly with them."
        else:
            text = "Independent provider using Full Business. Job status and invoicing can be managed in SyncWorks where available."
    return {"ticket_number": ticket.pk, "business_name": business.name, "provider_description": text}
