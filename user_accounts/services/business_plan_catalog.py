"""Approved 2027 business plan policy; informational, not billing authority.

Existing subscriptions and billing records are not repriced. Checkout and
fee settlement stay held until account, eligibility and renewal mapping are
verified in the Stripe sandbox.
"""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class BusinessPlan:
    monthly_cents: int
    introductory_monthly_cents: int | None = None
    introductory_months: int = 0
    fee_basis_points: int = 0
    fee_cap_cents: int = 0


BUSINESS_PLANS = MappingProxyType({
    "LEADS": BusinessPlan(2995, 1995, 12),
    "SBO": BusinessPlan(4995, 1995, 12, 100, 5000),
    "SBO_FLAT": BusinessPlan(9995),
})
BUSINESS_CHECKOUT_RELEASED = False
