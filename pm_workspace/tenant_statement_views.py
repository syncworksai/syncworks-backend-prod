"""Authenticated, read-only tenant statements from scoped posted ledger records."""
from datetime import date
from decimal import Decimal
import re

from django.db.models import Q
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .billing_views import _workspace, _tenant_for_workspace
from .ledger_audit_views import _historical_provisional_pairs
from .models import PMDocumentPacket, PMLedgerEntry, PMTenant

ZERO = Decimal("0.00")
RENT = {"RENT", "RENT_TENANT", "RENT_HOUSING"}

def _money(value):
    return str(value.quantize(Decimal("0.01")))

def _category(row):
    return (row.category or "").strip().upper().replace(" ", "_")

def _payer(row):
    if _category(row) == "SECURITY_DEPOSIT":
        return "ESCROW"
    return "HOUSING" if _category(row) == "RENT_HOUSING" or row.payment_method == PMLedgerEntry.Method.HOUSING_AUTHORITY else "TENANT"

def _signed(row):
    return row.amount if row.entry_type in ("CHARGE", "ADJUSTMENT") else -row.amount

def _safe_category(category):
    # Free-form owner category and memo may contain private notes. Only
    # published accounting labels are shown, never arbitrary metadata.
    if category in RENT | {"LATE_FEE", "SECURITY_DEPOSIT", "UTILITY", "OTHER", "ADJUSTMENT"}:
        return category
    return "OTHER"

def _statement(tenant):
    rows = list(PMLedgerEntry.objects.filter(workspace_id=tenant.workspace_id, tenant_id=tenant.id)
                .filter(Q(lease__isnull=True) | Q(lease__workspace_id=tenant.workspace_id, lease__tenant_id=tenant.id))
                .order_by("entry_date", "id"))
    # The exact native correction relation is verified by the same helper used
    # in historical late-fee previews. Keep both audit rows visible, with zero
    # statement effect, and the actual dated PAYMENT once.
    replaced = _historical_provisional_pairs(rows, date.max)
    by_id = {row.id: row for row in rows}
    balances = {payer:ZERO for payer in ("TENANT","HOUSING","ESCROW")}
    rent_balance = {"TENANT":ZERO,"HOUSING":ZERO}
    receipts = {"TENANT":ZERO,"HOUSING":ZERO}
    fees_charged = fees_waived = fee_credits = ZERO
    items=[]
    months={}
    # The existing owner-approved opening reconciliation references an actual
    # ledger entry. Expose only validated month attribution, never packet notes.
    opening_packet=PMDocumentPacket.objects.filter(workspace_id=tenant.workspace_id,tenant_id=tenant.id,
        packet_type="ROXANA_2026_OWNER_APPROVED_RECONCILIATION").order_by("-id").first()
    opening_data=opening_packet.field_data if opening_packet and isinstance(opening_packet.field_data,dict) else {}
    opening=opening_data.get("opening_arrears",{})
    opening_row=None
    opening_month=None
    try:
        candidate=by_id.get(int(opening.get("entry_id")))
        period=str(opening.get("period",""))
        if candidate and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])",period) and candidate.entry_type=="CHARGE" and _category(candidate) in ("RENT","RENT_TENANT") and candidate.entry_date.isoformat()==opening.get("opening_date") and candidate.amount==Decimal(str(opening.get("tenant_opening_owed"))):
            opening_row=candidate.id
            opening_month=period
    except (ValueError,TypeError,ArithmeticError,AttributeError):
        pass
    for row in rows:
        category=_category(row)
        payer=_payer(row)
        signed=_signed(row)
        effect=ZERO if row.id in replaced else signed
        label = "Replaced provisional credit" if row.id in replaced and row.entry_type=="CREDIT" else "Linked noncash reversal" if row.id in replaced else row.entry_type.title()
        month=row.entry_date.strftime("%Y-%m")
        applied_month=opening_month if row.id==opening_row else month
        if row.id==opening_row: label="Opening rent arrears"
        waiver=re.fullmatch(r"LATE-WAIVE-(\d+)",row.reference or "") if category=="LATE_FEE" and row.entry_type=="CREDIT" else None
        if waiver:
            original=by_id.get(int(waiver.group(1)))
            if original and _category(original)=="LATE_FEE" and original.entry_type=="CHARGE" and original.amount==row.amount:
                applied_month=original.entry_date.strftime("%Y-%m")
                label="Late fee waived"
                fees_waived += row.amount
            else:
                fee_credits += row.amount
        elif category=="LATE_FEE" and row.entry_type in ("CHARGE","ADJUSTMENT"):
            fees_charged+=row.amount
        elif category=="LATE_FEE" and row.entry_type=="CREDIT":
            fee_credits+=row.amount
        balances[payer]+=effect
        if category in RENT and payer in rent_balance:
            rent_balance[payer]+=effect
            if row.entry_type=="PAYMENT":
                receipts[payer]+=row.amount
        month_row=months.setdefault(applied_month,{"month":month,"tenant_rent_net":ZERO,"housing_rent_net":ZERO,"tenant_receipts":ZERO,"housing_receipts":ZERO,"late_fee_net":ZERO})
        if category in RENT and payer in rent_balance:
            if row.entry_type=="PAYMENT":
                month_row["tenant_receipts" if payer=="TENANT" else "housing_receipts"]+=row.amount
            else:
                month_row["tenant_rent_net" if payer=="TENANT" else "housing_rent_net"]+=effect
        if category=="LATE_FEE":
            target=months.setdefault(applied_month,{"month":applied_month,"tenant_rent_net":ZERO,"housing_rent_net":ZERO,"tenant_receipts":ZERO,"housing_receipts":ZERO,"late_fee_net":ZERO})
            target["late_fee_net"]+=effect
        items.append({"id":row.id,"date":row.entry_date.isoformat(),"month":month,"applies_to_month":applied_month,
                      "type":row.entry_type,"category":_safe_category(category),"payer":payer,"label":label,
                      "amount":_money(row.amount),"posted_effect":_money(signed),"statement_effect":_money(effect),
                      "payment_method":row.payment_method if row.payment_method in PMLedgerEntry.Method.values else "",
                      "tenant_running":_money(balances["TENANT"]),"housing_running":_money(balances["HOUSING"]),
                      "escrow_running":_money(balances["ESCROW"])})
    # Explicit reference-only schedule entries are not charges or receipts.
    packet=PMDocumentPacket.objects.filter(workspace_id=tenant.workspace_id,tenant_id=tenant.id,
        packet_type="PM_SIMPLE_MONTHLY_RENT_SCHEDULE").order_by("-id").first()
    reference=[]
    data=packet.field_data if packet and isinstance(packet.field_data,dict) else {}
    for row in data.get("months",[]) if isinstance(data.get("months",[]),list) else []:
        if not isinstance(row,dict): continue
        month=str(row.get("month",""))
        status=str(row.get("source_status","")).upper()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])",month) or not ("REFERENCE_ONLY" in status or status=="HISTORICAL_REFERENCE"):
            continue
        item={"month":month,"label":"Previously settled — reference only" if "PAID" in status or "SETTLED" in status else "Historical reference — not posted","affects_balance":False}
        for key in ("rent","tenant","mha","abated"):
            try:
                amount=Decimal(str(row.get(key)))
                if amount.is_finite() and Decimal("0")<=amount<=Decimal("9999999.99"):item[key]=_money(amount)
            except (ValueError,TypeError,ArithmeticError):pass
        reference.append(item)
    return {"tenant":{"id":tenant.id,"name":f"{tenant.first_name} {tenant.last_name}".strip(),"property_name":tenant.property_name,"unit_label":tenant.unit_label},
        "management":{"name":tenant.workspace.name},"statement_date":timezone.localdate().isoformat(),
        "reference_months":reference,"months":[{key:(_money(value) if isinstance(value,Decimal) else value) for key,value in item.items()} for _,item in sorted(months.items())],
        "rows":items,"totals":{"tenant_balance":_money(balances["TENANT"]),"housing_balance":_money(balances["HOUSING"]),
          "escrow_balance":_money(balances["ESCROW"]),"tenant_rent_balance":_money(rent_balance["TENANT"]),"housing_rent_balance":_money(rent_balance["HOUSING"]),
          "tenant_receipts":_money(receipts["TENANT"]),"housing_receipts":_money(receipts["HOUSING"]),
          "late_fees_charged":_money(fees_charged),"late_fees_waived":_money(fees_waived),
          "other_fee_credits":_money(fee_credits),"late_fees_net":_money(fees_charged-fees_waived-fee_credits)}}

def _private_response(data):
    response=Response(data)
    response["Cache-Control"]="private, no-store"
    return response

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def owner_tenant_statement(request,tenant_id):
    tenant=_tenant_for_workspace(_workspace(request),tenant_id)
    if not tenant:return Response({"detail":"Tenant not found."},status=404)
    return _private_response(_statement(tenant))

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def resident_tenant_statement(request,tenant_id):
    # A copied URL is only an address. It cannot grant access to another
    # person's resident account, owner workspace, or lease.
    tenant=PMTenant.objects.filter(pk=tenant_id,user=request.user,status=PMTenant.Status.CONNECTED,workspace__is_active=True).first()
    if not tenant:return Response({"detail":"Tenant statement unavailable."},status=404)
    return _private_response(_statement(tenant))
