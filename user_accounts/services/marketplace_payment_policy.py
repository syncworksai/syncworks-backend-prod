"""Review-only proposed SyncWorks marketplace fee policy.

This module intentionally does NOT create a charge, modify invoices, transfer
funds, or turn on customer-facing fees. Production rollout requires consumer
disclosure approval, tax and card-network review, Connect integration, and
payment/refund reconciliation.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class MarketplacePaymentQuote:
    service_subtotal: Decimal
    customer_platform_fee: Decimal
    customer_total_before_tax: Decimal
    connected_business_gross: Decimal
    platform_gross_fee: Decimal


def proposed_marketplace_quote(service_subtotal, platform_fee_bps=100):
    """Historical uncapped quote, retained for comparison (not current pilot pricing).

    A platform-service fee is never a card surcharge.

    Assumes connected business receives service subtotal through destination
    charges and platform collects customer fee as Stripe application fee.
    Does NOT model taxes, processing costs, refunds, or local requirements.
    """
    amount = Decimal(str(service_subtotal))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Service subtotal must be finite and non-negative.")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Service subtotal must be expressed in cents.")
    if not isinstance(platform_fee_bps, int) or isinstance(platform_fee_bps, bool) or platform_fee_bps != 100:
        raise ValueError("Only the proposed 1% fee is supported in this review-only quote.")
    fee = (amount * Decimal(platform_fee_bps) / Decimal("10000")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return MarketplacePaymentQuote(
        service_subtotal=amount, customer_platform_fee=fee,
        customer_total_before_tax=amount + fee,
        connected_business_gross=amount, platform_gross_fee=fee,
    )


# Approved v2 policy preview. Keep the legacy proposal callable for historical
# comparisons; do not route checkout or cash invoices to this until rollout.
APPROVED_FEE_POLICY_VERSION = "2026-12-03-v2"


def approved_platform_fee_cents(amount_cents, *, transaction_kind):
    """Provider-independent preview for positive, eligible USD principal.

    Eligibility, rent installment grouping, payer selection, tax, refunds and
    processor settlement are separate concerns. Zero principal is not charged.
    Unknown types and invalid currency representations fail closed.
    """
    if type(amount_cents) is not int or amount_cents < 0:
        raise ValueError("Non-negative integer USD cents required.")
    if transaction_kind not in ("rent", "standard", "social_group"):
        raise ValueError("Unsupported transaction kind.")
    if amount_cents == 0:
        return 0
    if transaction_kind == "rent":
        return 100
    # Integer half-up rounding of one percent, then per-transaction bounds.
    return min(2000, max(50, (amount_cents + 50) // 100))


# Dec 29 founder direction: 1% per eligible transaction, capped at $50.
# The earlier Dec 3 fee preview remains a historical comparison only.
PILOT_FEE_PREVIEW_VERSION = "2026-12-29-pilot-review"


def pilot_platform_fee_preview_cents(amount_cents):
    """Preview 1% of eligible USD principal, rounded half-up, capped at $50.

    No minimum is assumed in this preview pending the founder's decision.
    This deliberately does not assign a payer, charge tax/processing costs,
    determine transaction eligibility, add invoice lines, or record collection.
    It is not a checkout or settlement authority.
    """
    if type(amount_cents) is not int or amount_cents < 0:
        raise ValueError("Non-negative integer USD cents required.")
    return min(5000, (amount_cents + 50) // 100)
