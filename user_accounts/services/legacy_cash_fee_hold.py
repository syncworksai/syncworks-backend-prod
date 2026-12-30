"""Legacy settlement remains disabled until replacement policy is verified."""
HOLD_REASON = (
    "Legacy cash fee billing, collection, and automatic lockout are on hold. "
    "Existing records remain available for review; no charge or settlement is authorized."
)


class LegacyCashFeeHold(RuntimeError):
    pass


def require_legacy_cash_fee_clearance():
    # No bypass through caller input, environment, Stripe key, or a role.
    # Replace this legacy policy only after review of verified entitlements,
    # transaction evidence, hosted billing, consent, settlement and notices.
    raise LegacyCashFeeHold(HOLD_REASON)
