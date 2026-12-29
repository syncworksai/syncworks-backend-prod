"""Fail-closed pilot invoice checkout policy; does not affect settlement webhooks."""
from django.conf import settings


def invoice_test_checkout_available() -> bool:
    if getattr(settings, "STRIPE_INVOICE_TEST_CHECKOUT_ENABLED", False) is not True:
        return False
    if getattr(settings, "STRIPE_IS_LIVE_MODE", None) is not False:
        return False
    key = str(getattr(settings, "STRIPE_SECRET_KEY", "") or "").strip()
    webhook = str(
        getattr(settings, "STRIPE_INVOICE_WEBHOOK_SECRET", "")
        or getattr(settings, "STRIPE_WEBHOOK_SECRET", "")
        or ""
    ).strip()
    # Mode inference alone is insufficient: unknown keys default to false.
    return key.startswith("sk_test_") and len(key) > len("sk_test_") and webhook.startswith("whsec_") and len(webhook) > len("whsec_")
