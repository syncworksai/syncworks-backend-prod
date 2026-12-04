"""SyncInbox managed-service commercial policy. No billing or model calls here."""
from decimal import Decimal, ROUND_DOWN

TARGET_MARGIN = Decimal("0.80")
PLANS = {
    "BASIC": {"price_cents":4999,"monthly_emails":1500,"ai_cap_cents":200},
    "PROFESSIONAL": {"price_cents":14999,"monthly_emails":6000,"ai_cap_cents":500},
    "EXECUTIVE": {"price_cents":29999,"monthly_emails":15000,"ai_cap_cents":1000},
}

def cost_policy(plan, *, payment_fee_cents=0, hosting_cents=0,
                labor_cents=0, other_cents=0, ai_spent_cents=0):
    """Calculate remaining AI headroom after all allocated direct costs.

    Inputs must be verified or explicitly estimated by the service operator.
    This is a pure policy calculation, not an entitlement or spend reservation.
    """
    if plan not in PLANS:
        raise ValueError("Unknown SyncInbox plan")
    amounts=(payment_fee_cents,hosting_cents,labor_cents,other_cents,ai_spent_cents)
    if any(type(v) is not int or v<0 for v in amounts):
        raise ValueError("Costs must be nonnegative whole cents")
    p=PLANS[plan]
    ceiling=int((Decimal(p["price_cents"])*(1-TARGET_MARGIN)).to_integral_value(rounding=ROUND_DOWN))
    non_ai=sum(amounts[:4])
    ai_limit=min(p["ai_cap_cents"],max(0,ceiling-non_ai))
    return {**p,"target_margin_percent":80,"direct_cost_ceiling_cents":ceiling,
            "allocated_non_ai_cents":non_ai,"effective_ai_limit_cents":ai_limit,
            "remaining_ai_cents":max(0,ai_limit-ai_spent_cents),
            "margin_target_met":non_ai+ai_spent_cents<=ceiling,
            "optional_ai_paused":ai_spent_cents>=ai_limit or non_ai>ceiling,
            "warning_80":ai_limit>0 and ai_spent_cents*100>=ai_limit*80,
            "warning_90":ai_limit>0 and ai_spent_cents*100>=ai_limit*90,
            "billing_enabled":False,"runtime_enforcement_enabled":False}
