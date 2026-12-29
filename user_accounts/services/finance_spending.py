"""Deterministic, read-only posted spending summary (no bank API calls)."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0")
CATEGORIES = {
    "FOOD_AND_DRINK": "Food & drink",
    "GENERAL_MERCHANDISE": "Shopping",
    "HOME_IMPROVEMENT": "Home improvement",
    "MEDICAL": "Health",
    "PERSONAL_CARE": "Personal care",
    "ENTERTAINMENT": "Entertainment",
    "TRANSPORTATION": "Transportation",
    "TRAVEL": "Travel",
    "RENT_AND_UTILITIES": "Rent & utilities",
    "GENERAL_SERVICES": "Services",
    "GOVERNMENT_AND_NON_PROFIT": "Taxes & donations",
    "BANK_FEES": "Bank fees",
    # Manual categories use these names.
    "GROCERIES": "Groceries",
    "UTILITIES": "Utilities",
    "INSURANCE": "Insurance",
    "SUBSCRIPTIONS": "Subscriptions",
    "HEALTH": "Health",
    "CHILDCARE": "Childcare",
    "PHONE": "Phone",
    "INTERNET": "Internet",
    "HOUSING": "Housing",
    "VEHICLE": "Vehicle",
}


def _category(primary, detail):
    if detail == "FOOD_AND_DRINK_GROCERIES":
        return "GROCERIES"
    return primary


def classify_flow(amount, primary, detail, *, manual_income=False, explicit_transfer=False):
    """Plaid amount positive = outflow; negative = inflow. Never infer income from sign alone."""
    p = str(primary or "").strip().upper()
    d = str(detail or "").strip().upper()
    if explicit_transfer or p in {"TRANSFER", "TRANSFER_IN", "TRANSFER_OUT", "CREDIT_CARD_PAYMENT"} or d.startswith(("TRANSFER_IN_", "TRANSFER_OUT_")) or d in {"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", "CREDIT_CARD_PAYMENT"}:
        return "transfer"
    if not amount:
        return "zero"
    if p in {"LOAN_PAYMENTS", "DEBT", "MORTGAGE"}:
        return "debt_payment" if amount > 0 else "review"
    if p == "INCOME" or manual_income:
        return "income" if amount < 0 else "review"
    if p in CATEGORIES:
        return "purchase" if amount > 0 else "refund"
    # No guessed merchant-name heuristics or double-claiming unknown transfers.
    return "review"


def _money(value):
    return str(value.quantize(Decimal("0.01")))


def summarize_spending(rows, start, end):
    daily = defaultdict(lambda: ZERO)
    categories = defaultdict(lambda: ZERO)
    amounts = defaultdict(lambda: ZERO)
    counts = defaultdict(int)
    seen = set()
    for row in rows:
        # Caller supplies an authenticated owner's visible accounts only.
        if not start <= row.date <= end:
            continue
        provider_id = row.provider_transaction_id
        if provider_id:
            if provider_id in seen:
                continue
            seen.add(provider_id)
        if row.pending:
            counts["pending"] += 1
            continue
        if (row.account.currency or "").upper() != "USD" or ("currency" in (row.metadata or {}) and row.metadata["currency"] != "USD"):
            counts["other_currency"] += 1
            continue
        try:
            amount = Decimal(str(row.amount))
        except (InvalidOperation, ValueError, TypeError):
            counts["review"] += 1
            continue
        if not amount.is_finite():
            counts["review"] += 1
            continue
        # A manual row on a connected account may duplicate imported history.
        # Do not guess a match by date/amount or silently count both.
        if not provider_id and getattr(row.account, "connection_id", None):
            counts["review"] += 1
            amounts["review"] += abs(amount)
            continue
        primary = str(row.category_primary or "").strip().upper()
        detail = str(row.category_detailed or "").strip().upper()
        flow = classify_flow(amount, primary, detail,
                             manual_income=bool(row.is_income and not provider_id),
                             explicit_transfer=bool(row.is_transfer))
        counts[flow] += 1
        amounts[flow] += abs(amount)
        if flow == "purchase":
            categories[_category(primary, detail)] += amount
            daily[row.date] += amount
    total = amounts["purchase"]
    days = (end - start).days + 1
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "days": days,
        "currency": "USD",
        "gross_categorized_purchases": _money(total),
        "average_daily_purchases": _money(total / days),
        "recorded_income": _money(amounts["income"]),
        "categorized_refunds": _money(amounts["refund"]),
        "debt_payments": _money(amounts["debt_payment"]),
        "transfer_activity": _money(amounts["transfer"]),
        "review_activity": _money(amounts["review"]),
        "review_count": counts["review"],
        "excluded_pending_count": counts["pending"],
        "excluded_non_usd_count": counts["other_currency"],
        "categorized_purchase_count": counts["purchase"],
        "posted_classification_count": sum(counts[x] for x in ("purchase", "refund", "income", "debt_payment", "transfer", "review", "zero")),
        "categories": [
            {"category": key, "label": CATEGORIES[key], "amount": _money(value)}
            for key, value in sorted(categories.items(), key=lambda pair: (-pair[1], pair[0]))
        ],
        "daily": [{"date": (start + timedelta(days=i)).isoformat(), "amount": _money(daily[start + timedelta(days=i)])} for i in range(days)],
    }
