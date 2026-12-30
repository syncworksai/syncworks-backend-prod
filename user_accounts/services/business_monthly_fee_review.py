"""Synthetic monthly platform-fee review; no provider, DB or access mutations.

A future immutable ledger and authenticated provider adapter must supply the
evidence. This code creates no invoice, payment method, notification or lock.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from user_accounts.services.business_commercial_policy import (
    POLICY_VERSION, PLANS, transaction_fee_preview_cents,
)

RESTRICTION_REVIEW_DAYS = 90
PRESERVED = ("read_only_history","export","active_customer_jobs","active_job_status",
             "billing","pay","support","appeal")


def _aware(value):
    return isinstance(value,datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _cents(value):
    return type(value) is int and value>=0


def _exact_business(value):
    return type(value) is int and value>0


def _month(period, billing_timezone):
    if not isinstance(period,str) or len(period)!=7:
        raise ValueError("Choose a calendar billing month YYYY-MM.")
    try:
        day=date.fromisoformat(period+"-01")
        zone=ZoneInfo(billing_timezone)
    except (ValueError,TypeError,ZoneInfoNotFoundError) as exc:
        raise ValueError("Verified calendar month and IANA billing timezone required.") from exc
    next_day=date(day.year+int(day.month==12),1 if day.month==12 else day.month+1,1)
    return datetime(day.year,day.month,1,tzinfo=zone),datetime(next_day.year,next_day.month,1,tzinfo=zone)


def review_month(business_id, period, billing_timezone, collections, *, as_of):
    if not _exact_business(business_id) or not _aware(as_of):
        raise ValueError("Exact business ID and aware review timestamp required.")
    start,end=_month(period,billing_timezone)
    by_id={};conflicts=set();unknown_dates=0
    for row in collections:
        if row.business_id!=business_id:
            continue
        key=row.collection_id
        if not isinstance(key,str) or not key.strip():
            unknown_dates+=1
            continue
        prior=by_id.get(key)
        if prior is not None and prior!=row:
            conflicts.add(key)
        by_id[key]=row
    lines=[];held=0
    for key,row in by_id.items():
        if key in conflicts:
            # The conflicting receipt might belong to this or another month;
            # hold reconciliation rather than double-billing either period.
            held+=1
            continue
        if not _aware(row.collected_at):
            unknown_dates+=1
            continue
        if not start<=row.collected_at<end:
            continue
        if row.collected_at>as_of:
            held+=1
            continue
        amount=transaction_fee_preview_cents(row)
        if amount is None:
            held+=1
            continue
        lines.append({"collection_id":key,"fee_cents":amount,"tier_at_collection":row.tier_at_collection})
    lines.sort(key=lambda row:row["collection_id"])
    accrued=sum(row["fee_cents"] for row in lines)
    canonical={"business_id":business_id,"period":period,"billing_timezone":billing_timezone,
               "policy_version":POLICY_VERSION,"lines":lines}
    digest=sha256(json.dumps(canonical,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {**canonical,"ledger_digest":digest,"period_start":start.isoformat(),"period_end_exclusive":end.isoformat(),
        "accrued_fee_preview_cents":accrued,"verified_transaction_count":len(lines),
        "held_transaction_count":held,"unassigned_date_receipt_count":unknown_dates,
        "as_of":as_of.isoformat(),"month_closed":as_of>=end,"reconciliation_complete_preview":held==0 and unknown_dates==0,
        "status":"review_only","finalization_enabled":False,"payment_link":None,
        "idempotency_key_preview":f"platform-fee:{business_id}:{period}:{digest}",
        "coverage_note":"Only verified synthetic collection evidence; held/undated receipts prevent finalization. New months do not erase prior balances."}


@dataclass(frozen=True)
class CurrentPlanEvidence:
    business_id: int
    period: str
    tier: str
    verified: bool
    initial_period_no_prior_verified: bool = False


@dataclass(frozen=True)
class ApprovedAddonEvidence:
    business_id: int
    period: str
    code: str
    amount_cents: int
    approval_receipt: str
    verified: bool


def _digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def review_combined_invoice(business_id, period, billing_timezone, current_plan, *,
                            as_of, prior_month=None, prior_month_verified=False,
                            approved_addons=(), finalized_line_keys=()):
    """One synthetic invoice: current base and prior verified variable fee.

    Stable line keys are business/type/period, independent of amount, tier or
    digest. The prior ledger digest is pinned on the fee line as evidence;
    changing it cannot silently create a second fee for the same month. A
    future transaction must atomically reserve/check these keys. Existing
    finalized lines hold this review rather than constructing a partial bill.
    """
    if not _exact_business(business_id) or not _aware(as_of):
        raise ValueError("Exact business ID and aware review timestamp required.")
    start,end=_month(period,billing_timezone)
    prior_period=(start.date()-timedelta(days=1)).strftime("%Y-%m")
    blockers=[]; lines=[]; fee=None; base=None; addons=None
    seen=set()
    def add(line):
        key=line["line_key"]
        if key in seen:
            blockers.append("duplicate proposed line")
        else:
            seen.add(key); lines.append(line)
    def key(kind,p,code=None):
        return f"platform:{business_id}:{kind}:{p}"+(f":{code}" if code else "")
    if not start<=as_of:
        blockers.append("current base month has not started")
    if (not isinstance(current_plan,CurrentPlanEvidence) or current_plan.verified is not True
        or current_plan.business_id!=business_id or not _exact_business(current_plan.business_id)
        or current_plan.period!=period or current_plan.tier not in PLANS):
        blockers.append("current business plan not verified")
    else:
        plan=PLANS[current_plan.tier]; base=plan.monthly_cents
        add({"line_key":key("base",period),"kind":"base_subscription","service_period":period,
             "tier":plan.code,"amount_cents":base})
    initial=(isinstance(current_plan,CurrentPlanEvidence) and current_plan.verified is True
             and current_plan.initial_period_no_prior_verified is True
             and current_plan.business_id==business_id and current_plan.period==period)
    if prior_month is None:
        if initial:
            fee=0
        else:
            blockers.append("prior fee month missing or unverified")
    elif initial:
        blockers.append("initial-period evidence conflicts with supplied prior month")
    else:
        try:
            prior_start,prior_end=_month(prior_period,billing_timezone)
            prior_canonical={k:prior_month[k] for k in ("business_id","period","billing_timezone","policy_version","lines")}
            prior_lines=prior_month["lines"]
            valid=(prior_month_verified is True and prior_month["business_id"]==business_id
                   and _exact_business(prior_month["business_id"])
                   and prior_month["period"]==prior_period and prior_month["billing_timezone"]==billing_timezone
                   and prior_month["policy_version"]==POLICY_VERSION and prior_month["month_closed"] is True
                   and prior_month["reconciliation_complete_preview"] is True
                   and prior_month["held_transaction_count"]==0 and prior_month["unassigned_date_receipt_count"]==0
                   and prior_month["period_start"]==prior_start.isoformat()
                   and prior_month["period_end_exclusive"]==prior_end.isoformat() and as_of>=prior_end
                   and prior_month["ledger_digest"]==_digest(prior_canonical)
                   and isinstance(prior_lines,list) and all(isinstance(row,dict) and
                       isinstance(row.get("collection_id"),str) and row["collection_id"] and
                       _cents(row.get("fee_cents")) and row["fee_cents"]<=5000 and
                       row.get("tier_at_collection") in PLANS and
                       (PLANS[row["tier_at_collection"]].transaction_fee_bps!=0 or row["fee_cents"]==0)
                       for row in prior_lines)
                   and len({row["collection_id"] for row in prior_lines})==len(prior_lines)
                   and _cents(prior_month["accrued_fee_preview_cents"])
                   and prior_month["accrued_fee_preview_cents"]==sum(row["fee_cents"] for row in prior_lines))
        except (KeyError,TypeError,ValueError,AttributeError):
            valid=False
        if not valid:
            blockers.append("prior fee month does not match verified closed ledger")
        else:
            fee=prior_month["accrued_fee_preview_cents"]
            if fee:
                add({"line_key":key("prior-fee",prior_period),"kind":"prior_variable_fee",
                     "service_period":prior_period,"source_ledger_digest":prior_month["ledger_digest"],"amount_cents":fee})
    addons=0
    for item in approved_addons:
        if (not isinstance(item,ApprovedAddonEvidence) or item.verified is not True
            or item.business_id!=business_id or not _exact_business(item.business_id) or item.period!=period
            or not isinstance(item.code,str) or not item.code.strip() or ":" in item.code
            or not _cents(item.amount_cents) or not isinstance(item.approval_receipt,str) or not item.approval_receipt.strip()):
            blockers.append("optional add-on not explicitly verified")
            continue
        addons+=item.amount_cents
        add({"line_key":key("addon",period,item.code),"kind":"approved_addon","service_period":period,
             "code":item.code,"approval_receipt":item.approval_receipt,"amount_cents":item.amount_cents})
    # Evidence from the authoritative finalized-line registry, not past unpaid
    # balances or a UI-supplied list. In this synthetic contract it is a fixture.
    if seen.intersection(finalized_line_keys):
        blockers.append("a proposed line has already been finalized")
    lines.sort(key=lambda row:row["line_key"])
    canonical={"business_id":business_id,"period":period,"billing_timezone":billing_timezone,
               "policy_version":POLICY_VERSION,"lines":lines}
    digest=_digest(canonical)
    total=None if blockers else sum(row["amount_cents"] for row in lines)
    return {**canonical,"ledger_digest":digest,"prior_fee_period":prior_period,
        "base_subscription_preview_cents":base,"prior_fee_preview_cents":fee,
        "addons_preview_cents":addons,"invoice_total_preview_cents":total,
        "blockers":blockers,"reconciliation_complete_preview":not blockers,
        "status":"review_only","finalization_enabled":False,"payment_link":None,
        "idempotency_key_preview":f"platform-invoice:{business_id}:{period}:{digest}",
        "coverage_note":"One current-month platform invoice; old unpaid invoices remain separate. Fee basis comes only from verified pre-tax service collection evidence. Synthetic review only, no provider or ledger mutation."}


@dataclass(frozen=True)
class FinalizedInvoiceEvidence:
    business_id: int
    period: str
    ledger_digest: str
    stripe_account_id: str
    stripe_customer_id: str
    invoice_id: str
    currency: str
    amount_due_cents: int
    due_date: date
    finalized_verified: bool
    livemode: bool


@dataclass(frozen=True)
class VerifiedInvoiceWebhook:
    event_id: str
    event_type: str
    signature_verified: bool
    provider_receipt_verified: bool
    business_id: int
    period: str
    ledger_digest: str
    stripe_account_id: str
    stripe_customer_id: str
    invoice_id: str
    currency: str
    amount_due_cents: int
    amount_paid_cents: int
    amount_remaining_cents: int
    paid_out_of_band: bool
    actual_platform_collection_verified: bool
    livemode: bool
    paid_at: datetime | None = None


def _combined_review_intact(month):
    try:
        canonical={k:month[k] for k in ("business_id","period","billing_timezone","policy_version","lines")}
        lines=month["lines"]
        keys=[line["line_key"] for line in lines]
        base=[line for line in lines if line["kind"]=="base_subscription"]
        fee=[line for line in lines if line["kind"]=="prior_variable_fee"]
        addons=[line for line in lines if line["kind"]=="approved_addon"]
        return (month["policy_version"]==POLICY_VERSION and month["ledger_digest"]==_digest(canonical)
                and len(set(keys))==len(lines) and len(base)==1 and len(fee)<=1
                and len(base)+len(fee)+len(addons)==len(lines)
                and all(_cents(line["amount_cents"]) for line in lines)
                and month["invoice_total_preview_cents"]==sum(line["amount_cents"] for line in lines)
                and month["base_subscription_preview_cents"]==base[0]["amount_cents"]
                and month["prior_fee_preview_cents"]==sum(line["amount_cents"] for line in fee)
                and month["addons_preview_cents"]==sum(line["amount_cents"] for line in addons))
    except (KeyError,TypeError,ValueError,AttributeError):
        return False


def _invoice_matches(month,invoice):
    return bool(_combined_review_intact(month) and invoice and invoice.finalized_verified is True
        and type(invoice.livemode) is bool
        and month.get("reconciliation_complete_preview") is True and _cents(month.get("invoice_total_preview_cents"))
        and invoice.business_id==month["business_id"] and invoice.period==month["period"]
        and invoice.ledger_digest==month["ledger_digest"] and invoice.currency=="USD"
        and _cents(invoice.amount_due_cents) and invoice.amount_due_cents==month["invoice_total_preview_cents"]
        and type(invoice.due_date) is date
        and all(isinstance(x,str) and x.strip() for x in
            (invoice.stripe_account_id,invoice.stripe_customer_id,invoice.invoice_id)))


def _webhook_matches(invoice,event):
    return bool(event.signature_verified is True and event.provider_receipt_verified is True
        and isinstance(event.event_id,str) and event.event_id.strip()
        and type(event.livemode) is bool and event.livemode is invoice.livemode
        and event.business_id==invoice.business_id and event.period==invoice.period
        and event.ledger_digest==invoice.ledger_digest and event.stripe_account_id==invoice.stripe_account_id
        and event.stripe_customer_id==invoice.stripe_customer_id and event.invoice_id==invoice.invoice_id
        and event.currency==invoice.currency and _cents(event.amount_due_cents) and event.amount_due_cents==invoice.amount_due_cents)


def review_invoice_month(month, invoice, events, *, as_of_date, prior_warning_verified=False, open_appeal=False):
    """No actual invoice reconciliation or restriction, only synthetic decisions.

    A matching invoice.paid event is insufficient by itself (out-of-band or
    credits can mark an invoice paid). Require exact signed, independently
    verified provider receipt and actual platform collection for the full
    amount. Conflicts/partial/refund/dispute/reversal go to review.
    """
    if type(as_of_date) is not date:
        raise ValueError("Explicit review calendar date required.")
    base={"business_id":month["business_id"],"period":month["period"],"status":"unfinalized_review",
          "invoice_owed_preview_cents":month["invoice_total_preview_cents"],"invoice_collected_verified_preview_cents":None,
          "invoice_outstanding_preview_cents":None,"prior_fee_collected_verified_preview_cents":None,"overdue_days":None,"warning_recommended":False,
          "restriction_review_recommended":False,"restriction_enforcement_enabled":False,
          "preserved_functions":list(PRESERVED),"payment_link":None}
    if not _invoice_matches(month,invoice):
        return base
    base.update(status="open_review",invoice_collected_verified_preview_cents=0, prior_fee_collected_verified_preview_cents=0,
                invoice_outstanding_preview_cents=invoice.amount_due_cents,
                overdue_days=max(0,(as_of_date-invoice.due_date).days))
    seen={};conflict=False;review=False;paid=False;fail=False;paid_dates=set()
    for e in events:
        if e.invoice_id!=invoice.invoice_id:
            continue # unrelated months/invoices never affect this one
        if not _webhook_matches(invoice,e):
            review=True
            continue
        prior=seen.get(e.event_id)
        if prior is not None:
            if prior!=e:
                conflict=True
            continue
        seen[e.event_id]=e
        if e.event_type in {"charge.dispute.created","charge.refunded","invoice.voided","invoice.marked_uncollectible","invoice.payment_reversed","refund.created"}:
            review=True
        elif e.event_type=="invoice.payment_failed":
            fail=True
        elif e.event_type=="invoice.paid":
            if (e.paid_out_of_band is not False or e.actual_platform_collection_verified is not True
                or not _cents(e.amount_paid_cents) or e.amount_paid_cents!=invoice.amount_due_cents
                or not _cents(e.amount_remaining_cents) or e.amount_remaining_cents!=0):
                review=True
            else:
                paid=True
                if _aware(e.paid_at):
                    paid_dates.add(e.paid_at)
    if len(paid_dates)>1:
        review=True
    if conflict or review:
        base.update(status="reconciliation_review",invoice_collected_verified_preview_cents=None, prior_fee_collected_verified_preview_cents=None,
                    invoice_outstanding_preview_cents=None)
        return base
    if paid:
        base.update(status="paid_verified_preview",invoice_collected_verified_preview_cents=invoice.amount_due_cents,
                    prior_fee_collected_verified_preview_cents=month["prior_fee_preview_cents"], invoice_outstanding_preview_cents=0,overdue_days=0,
                    verified_payment_timestamp=next(iter(paid_dates)).isoformat() if paid_dates else None)
        return base
    if invoice.amount_due_cents==0:
        base.update(status="zero_due_review",invoice_outstanding_preview_cents=0)
        return base
    if base["overdue_days"]>0:
        base["status"]="overdue_review"
        base["warning_recommended"]=True
    elif fail:
        base["status"]="payment_failed_review"
        base["warning_recommended"]=True
    if base["overdue_days"]>=RESTRICTION_REVIEW_DAYS and prior_warning_verified is True and open_appeal is False:
        # Proposed restriction concerns new business work only. No mutation,
        # no surprise lock and no loss of ongoing customer/service access.
        base["restriction_review_recommended"]=True
    return base


@dataclass(frozen=True)
class HostedAutopayConsent:
    business_id: int
    stripe_account_id: str
    stripe_customer_id: str
    payment_method_token: str
    hosted_setup_verified: bool
    authorized_owner_verified: bool
    explicit_monthly_platform_fee_consent: bool
    consent_at: datetime
    revoked_at: datetime | None
    terms_version: str
    livemode: bool


def autopay_review_eligible(invoice, consent, *, as_of, required_terms_version):
    """A verified token/setup is not consent. No card or charge action."""
    return bool(invoice and invoice.finalized_verified is True and consent and isinstance(required_terms_version,str) and required_terms_version.strip() and _aware(as_of) and _aware(consent.consent_at)
        and consent.consent_at<=as_of and consent.revoked_at is None
        and consent.business_id==invoice.business_id
        and consent.stripe_account_id==invoice.stripe_account_id
        and consent.stripe_customer_id==invoice.stripe_customer_id
        and type(consent.livemode) is bool and consent.livemode is invoice.livemode
        and isinstance(consent.payment_method_token,str) and consent.payment_method_token.startswith("pm_")
        and consent.hosted_setup_verified is True and consent.authorized_owner_verified is True
        and consent.explicit_monthly_platform_fee_consent is True
        and consent.terms_version==required_terms_version)


def review_month_portfolio(months, invoices, events, *, as_of_date, prior_warnings=(), open_appeal=False):
    """Preserve each month independently; reused invoice IDs or duplicate
    finalized evidence fail closed rather than marking both paid."""
    months=list(months)
    if len({m["business_id"] for m in months})>1:
        raise ValueError("Review only one business portfolio at a time.")
    if len({m["period"] for m in months})!=len(months):
        raise ValueError("Duplicate months require reconciliation.")
    invoice_by_period={};duplicate_periods=set();invoice_ids={}
    for inv in invoices:
        if months and inv.business_id!=months[0]["business_id"]:
            continue
        prior=invoice_by_period.get(inv.period)
        if prior is not None and prior!=inv:
            duplicate_periods.add(inv.period)
        invoice_by_period[inv.period]=inv
        other=invoice_ids.get(inv.invoice_id)
        if other is not None and other!=inv.period:
            duplicate_periods.update({other,inv.period})
        invoice_ids[inv.invoice_id]=inv.period
    finalized_line_periods={}
    for month in months:
        if not _invoice_matches(month,invoice_by_period.get(month["period"])):
            continue
        for line in month["lines"]:
            previous=finalized_line_periods.get(line["line_key"])
            if previous is not None:
                duplicate_periods.update({previous,month["period"]})
            finalized_line_periods[line["line_key"]]=month["period"]
    results=[]
    for month in sorted(months,key=lambda row:row["period"]):
        period=month["period"]
        row=review_invoice_month(month,invoice_by_period.get(period),events,as_of_date=as_of_date,
            prior_warning_verified=period in prior_warnings,open_appeal=open_appeal)
        if period in duplicate_periods:
            row.update(status="reconciliation_review",invoice_collected_verified_preview_cents=None, prior_fee_collected_verified_preview_cents=None,
                invoice_outstanding_preview_cents=None,warning_recommended=False,restriction_review_recommended=False)
        results.append(row)
    return {"months":results,
            "verified_known_outstanding_preview_cents":sum(row["invoice_outstanding_preview_cents"] for row in results if row["invoice_outstanding_preview_cents"] is not None),
            "unreconciled_month_count":sum(row["invoice_outstanding_preview_cents"] is None for row in results),
            "restriction_review_recommended":any(row["restriction_review_recommended"] for row in results),
            "restriction_enforcement_enabled":False,"coverage_note":"Known verified subset only; unresolved months are not assumed zero."}


def founder_monthly_projection(accrual, current_plan, proposed_next_tier, portfolio, *, as_of, consent_review_verified=None):
    """Synthetic read-only projection; actual founder authorization belongs to
    the future endpoint. No provider IDs, customer details or card data exposed.
    Missing collection timestamps leave month-to-date collection unknown.
    """
    business_id=accrual["business_id"]
    if not _exact_business(business_id) or not _aware(as_of):
        raise ValueError("Exact business and aware as-of required.")
    start,end=_month(accrual["period"],accrual["billing_timezone"])
    if not start<=as_of<end or accrual.get("as_of")!=as_of.isoformat():
        raise ValueError("Projection requires an accrual for the same as-of billing month and timestamp.")
    if proposed_next_tier not in PLANS:
        raise ValueError("Choose a proposed next tier for review.")
    verified_tier=(current_plan.tier if isinstance(current_plan,CurrentPlanEvidence)
        and current_plan.verified is True and current_plan.business_id==business_id
        and current_plan.period==accrual["period"] and current_plan.tier in PLANS else None)
    rows=portfolio["months"]
    if any(row["business_id"]!=business_id for row in rows):
        raise ValueError("Cannot mix business portfolio evidence.")
    dated_collected=0; dated_fee_collected=0; unknown_payment_dates=False
    for row in rows:
        if row["status"]!="paid_verified_preview":
            continue
        try:
            paid_at=datetime.fromisoformat(row.get("verified_payment_timestamp") or "")
        except (ValueError,TypeError):
            unknown_payment_dates=True
            continue
        if not _aware(paid_at):
            unknown_payment_dates=True
        elif paid_at>as_of:
            unknown_payment_dates=True
        elif start<=paid_at<=as_of:
            dated_collected+=row["invoice_collected_verified_preview_cents"]
            dated_fee_collected+=row["prior_fee_collected_verified_preview_cents"]
    accrued=accrual["accrued_fee_preview_cents"]
    projected_base=PLANS[proposed_next_tier].monthly_cents
    return {"business_id":business_id,"as_of":as_of.isoformat(),"period":accrual["period"],
            "verified_current_tier":verified_tier,"proposed_next_tier":proposed_next_tier,
            "verified_subset_accrued_fee_preview_cents":accrued,
            "accrual_complete_preview":accrual["reconciliation_complete_preview"],
            "known_owed_outstanding_preview_cents":portfolio["verified_known_outstanding_preview_cents"],
            "invoice_collected_mtd_verified_subset_preview_cents":dated_collected,
            "fee_collected_mtd_verified_subset_preview_cents":dated_fee_collected,
            "unknown_payment_dates":unknown_payment_dates,
            "projected_next_invoice_base_cents":projected_base,
            "projected_next_invoice_accrued_fee_subset_cents":accrued,
            "projected_next_invoice_subtotal_preview_cents":projected_base+accrued,
            "unreconciled_month_count":portfolio["unreconciled_month_count"],
            "overdue_month_count":sum(row["status"]=="overdue_review" for row in rows),
            "refund_dispute_or_provider_review_month_count":sum(row["status"]=="reconciliation_review" for row in rows),
            "consent_review_verified":consent_review_verified is True,
            "status":"projection_only","hosted_invoice_enabled":False,"autopay_enabled":False,
            "restriction_enforcement_enabled":False,"provider_activation_verified":False,
            "coverage_note":"Projection is accrued-to-date verified subset, not future collections or a finalized invoice. Missing/held/refund receipts and approved add-ons may change the final total. No charges or activation."}
