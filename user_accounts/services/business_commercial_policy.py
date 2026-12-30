"""Founder-approved commercial terms, REVIEW ONLY.

Not connected to Stripe, entitlement, settlement, invoice, cash-fee or monthly
billing writers. Future activation needs a verified business-tier binding and
transaction-level collection/fee settlement reconciliation. No charge is made.
"""
from dataclasses import dataclass, asdict
from datetime import datetime

POLICY_VERSION = "2026-12-30-business-pricing-review"
LEADS_ONLY = "LEADS_ONLY"
CRM_LEADS_METERED = "CRM_LEADS_METERED"
FULL_BUSINESS_FLAT = "FULL_BUSINESS_FLAT"


@dataclass(frozen=True)
class BusinessPlan:
    code: str
    label: str
    monthly_cents: int
    transaction_fee_bps: int
    transaction_fee_cap_cents: int | None
    fee_payer: str | None
    description: str


PLANS = {
    LEADS_ONLY: BusinessPlan(LEADS_ONLY, "Leads Only", 2995, 0, None, None,
        "Eligible leads only; independent business arranges service and payment directly. Monthly subscription only."),
    CRM_LEADS_METERED: BusinessPlan(CRM_LEADS_METERED, "Full Business · CRM + Leads", 4995, 100, 5000, "BUSINESS",
        "CRM, leads and business tools. Business liable for 1% of eligible actually collected pre-tax service subtotal recorded in SyncWorks, capped at $50 per transaction. Optional transparent customer pass-through only if lawful and verified."),
    FULL_BUSINESS_FLAT: BusinessPlan(FULL_BUSINESS_FLAT, "Full Business · Flat", 9995, 0, None, None,
        "CRM, leads and business tools at a flat monthly price. No additional 1% SyncWorks platform transaction fee."),
}


def _valid_business_id(value):
    return type(value) is int and value > 0


def plan_review(business_id):
    if not _valid_business_id(business_id):
        raise ValueError("An exact existing business ID is required.")
    return {
        "business_id": business_id, "policy_version": POLICY_VERSION,
        "plans": [asdict(plan) for plan in PLANS.values()],
        "checkout_enabled": False, "current_plan": None,
        "entitlement_status": "unverified", "upgrade_mode": "same_business_replacement",
        "proration_status": "pending", "downgrade_effective_date": "pending",
        "eligibility_status": "pending_verification", "minimum_fee_cents": None,
        "minimum_fee_status": "not_confirmed",
        "transaction_fee_basis": "eligible_collected_pre_tax_service_subtotal",
        "tax_excluded": True, "platform_fee_itself_excluded": True,
        "customer_pass_through": "optional_only_where_lawful_verified_itemized_business_remains_liable",
        "processing_costs": "Separate processor/external POS charges are paid by the business or customer under their arrangement; not absorbed by SyncWorks.",
        "monthly_fee_billing": {"status":"review_only","hosted_invoice_enabled":False,"autopay_enabled":False,"restriction_enforcement_enabled":False,"overdue_review_threshold_days":90},
        "notes": "Only one business tier may be active. Review does not create a business, change a subscription, collect money or activate features. Trial/promo/seat terms, tax, refunds, proration and effective dates need separate confirmation.",
    }


def replacement_review(business_id, from_code, to_code):
    if not _valid_business_id(business_id) or from_code not in PLANS or to_code not in PLANS:
        raise ValueError("Review exactly one existing business and two known business tiers.")
    return {
        "business_id": business_id, "from_plan": from_code, "to_plan": to_code,
        "monthly_difference_cents": PLANS[to_code].monthly_cents-PLANS[from_code].monthly_cents,
        "new_monthly_cents": PLANS[to_code].monthly_cents,
        "upgrade_mode": "same_business_replacement", "creates_new_business": False,
        "dual_subscription": False, "proration_status": "pending",
        "effective_date_status": "pending", "checkout_enabled": False,
        "current_plan_verified": False,
    }


@dataclass(frozen=True)
class CollectionEvidence:
    business_id: int
    collection_id: str
    tier_at_collection: str
    tier_verified: bool
    method: str
    currency: str
    collected_cents: int
    eligible_principal_cents: int
    actually_collected_verified: bool
    syncworks_record_verified: bool
    eligibility_verified: bool
    is_eligible: bool
    refund_or_dispute_state: str = "NONE"
    collected_at: datetime | None = None
    service_subtotal_cents: int | None = None
    sales_tax_cents: int | None = None
    platform_fee_pass_through_cents: int | None = None
    other_disclosed_charges_cents: int | None = None
    breakdown_verified: bool = False
    pass_through_lawful_verified: bool = False


@dataclass(frozen=True)
class PlatformFeeSettlementEvidence:
    business_id: int
    collection_id: str
    settlement_reference: str
    amount_cents: int
    verified: bool
    status: str = "COLLECTED"


METHODS = {"CARD", "CASH", "CHECK", "EXTERNAL_POS", "VENMO", "CASH_APP"}


def _cents(value):
    return type(value) is int and value >= 0


def transaction_fee_preview_cents(evidence):
    """No invoice/status inference. Return None if any policy input is unverified.

    Actual collected eligible principal must already be verified by a future
    authoritative reconciler. Tax/tip/refund/partial allocation rules are not
    decided here. A non-None result is a mathematical *preview*, not an amount
    booked or collected from a business.
    """
    if (
        not _valid_business_id(evidence.business_id)
        or not isinstance(evidence.collection_id, str) or not evidence.collection_id.strip()
        or evidence.tier_at_collection not in PLANS or evidence.tier_verified is not True
        or evidence.currency != "USD" or evidence.method not in METHODS
        or evidence.actually_collected_verified is not True
        or evidence.syncworks_record_verified is not True
        or evidence.eligibility_verified is not True or type(evidence.is_eligible) is not bool
        or evidence.refund_or_dispute_state != "NONE"
        or not _cents(evidence.collected_cents) or not _cents(evidence.eligible_principal_cents)
        or evidence.breakdown_verified is not True
        or not all(_cents(v) for v in (evidence.service_subtotal_cents,evidence.sales_tax_cents,evidence.platform_fee_pass_through_cents,evidence.other_disclosed_charges_cents))
        or evidence.collected_cents != evidence.service_subtotal_cents+evidence.sales_tax_cents+evidence.platform_fee_pass_through_cents+evidence.other_disclosed_charges_cents
        or evidence.eligible_principal_cents != (evidence.service_subtotal_cents if evidence.is_eligible else 0)
        or (evidence.platform_fee_pass_through_cents>0 and evidence.pass_through_lawful_verified is not True)
    ):
        return None
    plan=PLANS[evidence.tier_at_collection]
    if not evidence.is_eligible or not plan.transaction_fee_bps:
        return None if evidence.platform_fee_pass_through_cents else 0
    # One percent per verified collection, integer half-up rounding; no minimum
    # assumed. Do not round monthly aggregate volume or apply one cap per month.
    fee=min(plan.transaction_fee_cap_cents, (evidence.eligible_principal_cents+50)//100)
    if evidence.platform_fee_pass_through_cents>fee:
        return None  # cannot label markup as the SyncWorks platform fee
    return fee


def fee_reconciliation_preview(business_id, collections, settlements):
    """Synthetic reconciliation preview. Separate owed from verified collected.

    Identical duplicated collection/settlement evidence is deduplicated;
    conflicting evidence is held. Tier is taken at time of collection, not the
    current plan. A paid customer invoice is not proof that the platform fee
    was collected. Actual payment/refund/chargeback policy remains held.
    """
    if not _valid_business_id(business_id):
        raise ValueError("Exact business ID required.")
    by_id={}
    conflicts=set()
    invalid_count=0
    for row in collections:
        if row.business_id!=business_id:
            continue
        if not isinstance(row.collection_id,str) or not row.collection_id.strip():
            invalid_count+=1
            continue
        prior=by_id.get(row.collection_id)
        if prior is not None and prior!=row:
            conflicts.add(row.collection_id)
        by_id[row.collection_id]=row
    by_reference={}
    conflicting_references=set()
    invalid_settlement=0
    for receipt in settlements:
        if receipt.business_id!=business_id:
            continue
        if not _valid_business_id(receipt.business_id):
            invalid_settlement+=1
            continue
        if (not isinstance(receipt.settlement_reference,str) or not receipt.settlement_reference.strip()
            or not isinstance(receipt.collection_id,str) or not receipt.collection_id.strip()):
            invalid_settlement+=1
            continue
        prior=by_reference.get(receipt.settlement_reference)
        if prior is not None and prior!=receipt:
            conflicting_references.add(receipt.settlement_reference)
            conflicts.add(prior.collection_id)
            conflicts.add(receipt.collection_id)
        by_reference[receipt.settlement_reference]=receipt
    for ref,receipt in by_reference.items():
        if ref in conflicting_references:
            continue
        if receipt.collection_id not in by_id:
            invalid_settlement+=1
            continue
        if receipt.verified is not True or receipt.status!="COLLECTED" or not _cents(receipt.amount_cents):
            conflicts.add(receipt.collection_id)
            invalid_settlement+=1
    due=collected=0
    reviewed=0
    held=invalid_count
    per_transaction=[]
    for key,row in by_id.items():
        fee=transaction_fee_preview_cents(row)
        if key in conflicts or fee is None:
            held+=1
            per_transaction.append({"collection_id":key,"status":"held","fee_owed_preview_cents":None,"fee_collected_verified_preview_cents":None})
            continue
        receipts=[p for ref,p in by_reference.items() if ref not in conflicting_references and p.collection_id==key]
        paid=sum(p.amount_cents for p in receipts)
        if paid>fee:
            held+=1
            invalid_settlement+=1
            per_transaction.append({"collection_id":key,"status":"held","fee_owed_preview_cents":None,"fee_collected_verified_preview_cents":None})
            continue
        reviewed+=1
        due+=fee
        collected+=paid
        per_transaction.append({"collection_id":key,"status":"reviewed","fee_owed_preview_cents":fee,"fee_collected_verified_preview_cents":paid})
    return {"business_id":business_id,"policy_version":POLICY_VERSION,"status":"preview_only",
        "reviewed_transaction_count":reviewed,"held_transaction_count":held,
        "invalid_settlement_count":invalid_settlement,
        "fee_owed_preview_cents":due,"fee_collected_verified_preview_cents":collected,
        "fee_outstanding_preview_cents":due-collected,
        "transactions":per_transaction,"coverage_note":"Verified synthetic subset only. Held records are excluded, not assumed zero; no billing or collection occurred."}
