"""Read-only Sydney launcher eligibility from server-owned payment evidence."""
from django.utils import timezone
from user_accounts.models import AuditLog
from user_accounts.models.stripe_webhook_event import StripeWebhookEvent
from .jarvis_product import is_test_access

ACTION = "sync_assistant.subscription.access"
PAID_PLANS = {"PERSONAL", "FAMILY", "EXECUTIVE"}
EVENT_TYPES = {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}


def _positive_int(value):
    try:
        result = int(value)
        return result if result > 0 else 0
    except (ValueError, TypeError, OverflowError):
        return 0


def record_subscription_evidence(event, user, expected_price):
    """Called only after the existing signature-verification and idempotency gate.

    A verified live subscription status event with the correct product, plan and
    matching actual price is the only paid grant. Checkout/profile state alone
    cannot enable the launcher. A changed price or nonactive status denies it.
    """
    event_type = event.get("type")
    obj = event.get("data", {}).get("object", {})
    meta = obj.get("metadata") or {}
    event_id = str(event.get("id") or "")
    subscription_id = str(obj.get("id") or "")
    created = _positive_int(event.get("created"))
    if (
        event_type not in EVENT_TYPES or event.get("livemode") is not True
        or not event_id or not subscription_id or not created
        or meta.get("sync_product") != "ASSISTANT" or str(meta.get("user_id")) != str(user.pk)
    ):
        return
    plan = str(meta.get("jarvis_plan") or "").upper()
    items = (obj.get("items") or {}).get("data") or []
    matched = [item for item in items if (item.get("price") or {}).get("id") == expected_price] if expected_price else []
    price_verified = bool(plan in PAID_PLANS and expected_price and meta.get("price_id") == expected_price and matched)
    period_end = _positive_int(obj.get("current_period_end"))
    if not period_end and matched:
        ends = [_positive_int(item.get("current_period_end")) for item in matched]
        if all(ends):
            period_end = min(ends)
    status = str(obj.get("status") or "").lower()
    # No AI trial has been authorized: active paid subscriptions only.
    active = event_type != "customer.subscription.deleted" and price_verified and status == "active" and period_end > created
    record = {"event_id": event_id, "subscription_id": subscription_id, "provider_created": created, "period_end": period_end, "active": active}
    if not AuditLog.objects.filter(actor=user, action=ACTION, metadata__event_id=event_id).exists():
        AuditLog.objects.create(actor=user, action=ACTION, metadata=record)


def has_sydney_bubble_access(user):
    if not getattr(user, "is_authenticated", False):
        return False
    if is_test_access(user):
        return True
    # Ignore client-writable profile JSON and generic module billing state.
    rows = list(AuditLog.objects.filter(actor=user, action=ACTION).order_by("-id").values_list("metadata", flat=True)[:200])
    verified_ids = set(StripeWebhookEvent.objects.filter(
        stripe_event_id__in=[row.get("event_id") for row in rows],
        endpoint="sync_assistant", livemode=True, status=StripeWebhookEvent.Status.PROCESSED,
        event_type__in=EVENT_TYPES,
    ).values_list("stripe_event_id", flat=True))
    latest = {}
    for row in rows:
        if row.get("event_id") not in verified_ids or not row.get("subscription_id"):
            continue
        key = row["subscription_id"]
        previous = latest.get(key)
        created = _positive_int(row.get("provider_created"))
        prior_created = _positive_int(previous.get("provider_created")) if previous else -1
        # Stripe may deliver events out of order; never use receipt order for access.
        # On simultaneous conflicting events, denial wins.
        if created > prior_created or (created == prior_created and row.get("active") is not True):
            latest[key] = row
    now = int(timezone.now().timestamp())
    return any(row.get("active") is True and _positive_int(row.get("period_end")) > now for row in latest.values())
