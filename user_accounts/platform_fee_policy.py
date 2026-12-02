"""Pure proposed SBO fee policy. Not wired into live checkout yet.

Amounts are integer USD cents; PM fees and historical invoices are excluded.
Processing surcharges require a separate payment-method eligibility policy.
"""
from dataclasses import dataclass

PLATFORM_FEE_BPS = 100
PLATFORM_FEE_MIN_CENTS = 50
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
    """Calculate 1% rounded half-up, with $0.50 minimum and $20 cap on positive charges."""
    if type(service_cents) is not int or service_cents < 0:
        raise ValueError("Service amount must be nonnegative integer cents")
    fee = min(max(PLATFORM_FEE_MIN_CENTS,
                  (service_cents * PLATFORM_FEE_BPS + 5000) // 10000),
              PLATFORM_FEE_CAP_CENTS) if service_cents else 0
    return CustomerFeeQuote(service_cents, fee)
