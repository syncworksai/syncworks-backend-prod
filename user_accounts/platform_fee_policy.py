"""Pure proposed SBO fee policy. Not wired into live checkout yet.

Amounts are integer USD cents; PM fees and historical invoices are excluded.
Processing surcharges require a separate payment-method eligibility policy.
"""
from dataclasses import dataclass

PLATFORM_FEE_BPS = 100
PLATFORM_FEE_CAP_CENTS = 2000


@dataclass(frozen=True)
class CustomerFeeQuote:
    service_cents: int
    platform_fee_cents: int

    @property
    def customer_total_before_processing_cents(self) -> int:
        return self.service_cents + self.platform_fee_cents

    @property
    def business_service_proceeds_before_processing_cents(self) -> int:
        return self.service_cents


def quote_customer_platform_fee(service_cents: int) -> CustomerFeeQuote:
    """Calculate 1% rounded half-up to cents, capped at $20 per charge."""
    if type(service_cents) is not int or service_cents < 0:
        raise ValueError("Service amount must be nonnegative integer cents")
    fee = min((service_cents * PLATFORM_FEE_BPS + 5000) // 10000,
              PLATFORM_FEE_CAP_CENTS)
    return CustomerFeeQuote(service_cents, fee)
