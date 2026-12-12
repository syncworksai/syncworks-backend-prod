"""Pure household cash-flow primitives. No persistence or external calls."""
from decimal import Decimal, InvalidOperation

def money(value):
    if value is None or isinstance(value, bool):
        raise ValueError("A confirmed monetary amount is required")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid monetary amount")
    if not amount.is_finite() or amount < 0:
        raise ValueError("Amounts must be finite and nonnegative")
    return amount.quantize(Decimal("0.01"))

def monthly_snapshot(*, net_income, essential_expenses, debt_minimums, other_commitments):
    """Inputs are monthly amounts, with shared obligations counted once.
    Unknown amounts must not be represented as zero.
    """
    income = sum(map(money, net_income), Decimal("0.00"))
    essentials = sum(map(money, essential_expenses), Decimal("0.00"))
    debt = sum(map(money, debt_minimums), Decimal("0.00"))
    other = sum(map(money, other_commitments), Decimal("0.00"))
    remainder = income - essentials - debt - other
    return {"net_income": income, "essential_expenses": essentials,
            "debt_minimums": debt, "other_commitments": other,
            "monthly_remainder": remainder,
            "status": "deficit" if remainder < 0 else "balanced" if remainder == 0 else "surplus"}

def compare_monthly_scenarios(baseline, alternative, *, upfront_cost):
    """Cash-flow comparison, not an affordability or lending decision."""
    improvement = alternative["monthly_remainder"] - baseline["monthly_remainder"]
    cost = money(upfront_cost)
    return {"monthly_improvement": improvement, "upfront_cost": cost,
            "simple_break_even_months": cost / improvement if improvement > 0 else None}
