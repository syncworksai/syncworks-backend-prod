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


def next_offer(used_cents, limit_cents, *, initial_sent=False,
               initial_declined=False, reminder_sent=False, purchased=False):
    """Pure decision for one verified billing period.

    Caller must atomically persist notification delivery claims. No notification
    is sent by this function; a purchase suppresses further unsolicited offers.
    """
    flags = (initial_sent, initial_declined, reminder_sent, purchased)
    if any(type(flag) is not bool for flag in flags):
        raise ValueError("Expected boolean offer state")
    if (initial_declined or reminder_sent) and not initial_sent:
        raise ValueError("Invalid offer history")
    if reminder_sent and not initial_declined:
        raise ValueError("Reminder requires a declined initial offer")
    decision = usage_decision(used_cents, limit_cents)
    if purchased:
        return None
    if decision["offer_topup"] and not initial_sent:
        return "initial"
    if decision["reminder"] and initial_declined and not reminder_sent:
        return "reminder"
    return None


def current_period_credit(*, now, period_start, period_end, credit_cents):
    """Return remaining eligible credit amount for its original billing period.

    Caller supplies verified payment/grant amount and canonical billing bounds;
    this does not reconcile spending, authorize a purchase or reserve a call.
    """
    from datetime import datetime, timezone
    dates = (now, period_start, period_end)
    if any(not isinstance(value, datetime) or value.utcoffset() is None for value in dates):
        raise ValueError("Expected timezone-aware billing timestamps")
    now, start, end = (value.astimezone(timezone.utc) for value in dates)
    if start >= end:
        raise ValueError("Invalid billing period")
    credit = _nonnegative(credit_cents)
    return credit if start <= now < end else 0


def validate_manual_grant(amount_cents, available_reserve_cents, *, approved):
    """Check a proposed preset/custom grant; not a persistent authorization.

    Caller must verify founder authority, approval identity, period, reason,
    and recheck aggregate reserve under an atomic lock before recording a grant.
    """
    amount = _nonnegative(amount_cents)
    reserve = _nonnegative(available_reserve_cents)
    if approved is not True:
        raise ValueError("Explicit founder approval required")
    if amount == 0 or amount > reserve:
        raise ValueError("Grant exceeds available discretionary reserve")
    return amount
