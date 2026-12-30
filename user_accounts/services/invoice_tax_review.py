"""Manual verified invoice-tax and fixed-fare draft preview; never a tax engine.

No jurisdiction or rate is inferred. No database/provider/email/payment writes.
A future owner-authorized issuer must gate on verified tax/provenance and exact
customer service. This does not determine legal taxability or remittance.
"""
from dataclasses import dataclass
from datetime import date,datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json

from user_accounts.services.business_commercial_policy import PLANS, CRM_LEADS_METERED


@dataclass(frozen=True)
class ManualTaxLine:
    line_id: str
    kind: str  # SERVICE_SUBTOTAL / PLATFORM_FEE_PASS_THROUGH / OTHER_DISCLOSED
    subtotal_cents: int
    taxable_cents: int | None
    tax_cents: int | None
    classification: str  # TAXABLE / NONTAXABLE / EXEMPT
    rate_percent: str | None
    jurisdiction: str
    service_location_ref: str  # opaque source receipt, not an exposed street address
    service_category_key: str
    effective_date: date
    transaction_date: date
    provenance_ref: str
    owner_review_verified: bool
    jurisdiction_verified: bool
    taxability_verified: bool
    registration_status: str  # VERIFIED_REGISTERED / VERIFIED_NOT_REQUIRED
    exemption_ref: str | None = None


KINDS={"SERVICE_SUBTOTAL","PLATFORM_FEE_PASS_THROUGH","OTHER_DISCLOSED"}


def _cents(value):
    return type(value) is int and value>=0


def _verified_tax(line, *, transaction_date, location_ref, category_key):
    if (
        line.kind not in KINDS or not isinstance(line.line_id,str) or not line.line_id.strip()
        or not all(_cents(x) for x in (line.subtotal_cents,line.taxable_cents,line.tax_cents))
        or line.taxable_cents>line.subtotal_cents or line.owner_review_verified is not True
        or line.jurisdiction_verified is not True or line.taxability_verified is not True
        or not isinstance(line.jurisdiction,str) or not line.jurisdiction.strip()
        or line.service_location_ref!=location_ref or line.service_category_key!=category_key
        or type(line.effective_date) is not date or type(line.transaction_date) is not date
        or line.transaction_date!=transaction_date or line.effective_date>transaction_date
        or not isinstance(line.provenance_ref,str) or not line.provenance_ref.strip()
    ):
        return False
    try:
        rate=Decimal(line.rate_percent)
    except (TypeError,ValueError,InvalidOperation):
        return False
    if not rate.is_finite() or rate<0 or rate>100:
        return False
    if line.classification=="TAXABLE":
        if line.registration_status!="VERIFIED_REGISTERED":
            return False
        expected=(Decimal(line.taxable_cents)*rate/Decimal(100)).quantize(Decimal("1"),rounding=ROUND_HALF_UP)
        return line.tax_cents==int(expected)
    if line.classification not in {"NONTAXABLE","EXEMPT"} or rate!=0 or line.taxable_cents!=0 or line.tax_cents!=0:
        return False
    if line.registration_status not in {"VERIFIED_REGISTERED","VERIFIED_NOT_REQUIRED"}:
        return False
    return line.classification!="EXEMPT" or bool(isinstance(line.exemption_ref,str) and line.exemption_ref.strip())


def verified_invoice_tax_preview(*, business_id, ticket_id, plan_code, lines, transaction_date,
                                 service_location_ref, service_category_key,
                                 fee_pass_through_lawful_verified=False):
    if type(business_id) is not int or business_id<=0 or type(ticket_id) is not int or ticket_id<=0:
        raise ValueError("Exact business and ticket required.")
    if plan_code not in PLANS or type(transaction_date) is not date:
        raise ValueError("Verified plan review and transaction date required.")
    if not isinstance(service_location_ref,str) or not service_location_ref.strip() or not isinstance(service_category_key,str) or not service_category_key.strip():
        raise ValueError("Actual service location receipt and exact service category required.")
    lines=list(lines)
    duplicate_ids=set()
    seen=set()
    for line in lines:
        if line.line_id in seen: duplicate_ids.add(line.line_id)
        seen.add(line.line_id)
    held=[]
    for line in lines:
        if line.line_id in duplicate_ids or not _verified_tax(line,transaction_date=transaction_date,location_ref=service_location_ref,category_key=service_category_key):
            held.append(line.line_id)
    subtotal=sum(line.subtotal_cents for line in lines if line.kind=="SERVICE_SUBTOTAL" and _cents(line.subtotal_cents))
    pass_through=sum(line.subtotal_cents for line in lines if line.kind=="PLATFORM_FEE_PASS_THROUGH" and _cents(line.subtotal_cents))
    other=sum(line.subtotal_cents for line in lines if line.kind=="OTHER_DISCLOSED" and _cents(line.subtotal_cents))
    fee=min(5000,(subtotal+50)//100) if plan_code==CRM_LEADS_METERED else 0
    if pass_through and (fee_pass_through_lawful_verified is not True or pass_through>fee):
        held.append("platform_fee_pass_through")
    if not lines or not any(line.kind=="SERVICE_SUBTOTAL" for line in lines):
        held.append("service_subtotal")
    total_tax=None if held else sum(line.tax_cents for line in lines)
    canonical={"business_id":business_id,"ticket_id":ticket_id,"plan_code":plan_code,"transaction_date":transaction_date.isoformat(),
      "service_location_ref":service_location_ref,"service_category_key":service_category_key,
      "lines":[{"line_id":line.line_id,"kind":line.kind,"subtotal_cents":line.subtotal_cents,"tax_cents":line.tax_cents,
                "taxable_cents":line.taxable_cents,"jurisdiction":line.jurisdiction,"rate_percent":line.rate_percent,
                "classification":line.classification,"effective_date":line.effective_date.isoformat() if type(line.effective_date) is date else None,
                "provenance_ref":line.provenance_ref,"exemption_ref":line.exemption_ref} for line in sorted(lines,key=lambda x:str(x.line_id))]}
    digest=None if held else sha256(json.dumps(canonical,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"business_id":business_id,"ticket_id":ticket_id,"status":"held_tax_review" if held else "verified_manual_tax_preview",
       "held_line_ids":held,"service_subtotal_cents":subtotal,"sales_tax_cents":total_tax,
       "optional_customer_platform_fee_pass_through_cents":pass_through,
       "other_disclosed_charges_cents":other,"customer_total_preview_cents":None if held else subtotal+total_tax+pass_through+other,
       "platform_fee_math_preview_cents":fee,"platform_fee_earned":False,"tax_excluded_from_platform_fee_basis":True,
       "tax_review_digest":digest,"invoice_issuance_enabled":False,"automatic_tax_enabled":False,
       "coverage_note":"Verified manual tax evidence only; not legal determination or actual tax/fee collection. Business remains liable for any metered platform fee."}


@dataclass(frozen=True)
class FixedFareRule:
    business_id: int
    service_category_key: str
    approved_fare_cents: int
    merchant_owner_verified: bool
    payment_terms: str
    auto_draft_opt_in: bool
    auto_issue_email_opt_in: bool
    effective_date: date
    customer_delivery_permitted: bool


@dataclass(frozen=True)
class CompletedServiceReceipt:
    business_id: int
    ticket_id: int
    service_category_key: str
    completed_at: datetime
    completion_verified: bool
    status: str
    existing_invoice_id: int | None


def fixed_fare_auto_draft_review(rule, receipt, tax_preview):
    """Example taxi fare after verified service completion. Not a ride dispatcher,
    charge, document creation or email workflow. Current ride remains plan-only."""
    valid=bool(rule and receipt and tax_preview
        and rule.business_id==receipt.business_id==tax_preview.get("business_id")
        and receipt.ticket_id==tax_preview.get("ticket_id")
        and rule.service_category_key==receipt.service_category_key
        and rule.merchant_owner_verified is True and rule.auto_draft_opt_in is True
        and rule.payment_terms=="PAYMENT_UPON_DELIVERY"
        and type(rule.effective_date) is date and isinstance(receipt.completed_at,datetime)
        and receipt.completed_at.tzinfo is not None and receipt.completed_at.utcoffset() is not None
        and rule.effective_date<=receipt.completed_at.date()
        and receipt.completion_verified is True and receipt.status=="COMPLETED"
        and receipt.existing_invoice_id is None
        and _cents(rule.approved_fare_cents) and rule.approved_fare_cents==tax_preview.get("service_subtotal_cents")
        and tax_preview.get("status")=="verified_manual_tax_preview" and tax_preview.get("tax_review_digest"))
    return {"status":"ready_for_manual_draft_review" if valid else "held",
        "would_prepare_draft":valid,"draft_created":False,"paid":False,
        "auto_issue_enabled":False,"auto_charge_enabled":False,"email_sent":False,
        "merchant_auto_issue_requested":bool(rule and rule.auto_issue_email_opt_in is True),
        "customer_delivery_permitted":bool(rule and rule.customer_delivery_permitted is True),
        "payment_recording_requires_separate_verified_receipt":True,
        "coverage_note":"Synthetic fixed fare only; completion is not payment. Tax review, issuance, receipt and authorization remain independent."}
