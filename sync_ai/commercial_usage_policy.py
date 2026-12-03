"""Pure commercial usage decisions. No charges, grants, provider calls or writes.

Server callers must supply verified account entitlements and reconciled integer
cent amounts. This is not the existing founder pilot budget implementation.
"""
TOPUP_PRICE_CENTS = 500
LOW_PERCENT = 80
REMINDER_PERCENT = 90


def _nonnegative(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected nonnegative integer cents")
    return value


def usage_decision(used_cents, limit_cents):
    used, limit = _nonnegative(used_cents), _nonnegative(limit_cents)
    if not limit:
        return {"status": "exhausted", "percent": None, "offer_topup": False,
                "reminder": False, "metered_access": False}
    percent = min(100, used * 100 // limit)
    return {"status": "exhausted" if used >= limit else "low" if percent >= LOW_PERCENT else "good",
            "percent": percent, "offer_topup": percent >= LOW_PERCENT,
            "reminder": percent >= REMINDER_PERCENT,
            "metered_access": used < limit}


def topup_provider_capacity(processing_cents, other_direct_cents):
    """Maximum additional provider reserve at 80% target gross margin."""
    return max(0, TOPUP_PRICE_CENTS // 5 - _nonnegative(processing_cents)
               - _nonnegative(other_direct_cents))


def supplemental_capacity(net_revenue_cents, committed_cents):
    """Conservative aggregate headroom, not a transfer of customer entitlements."""
    return max(0, _nonnegative(net_revenue_cents) // 5 - _nonnegative(committed_cents))
