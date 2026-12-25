"""Return provisional owner-reported monthly receipts without fabricating payment dates."""
import re
from decimal import Decimal
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from .billing_views import _workspace
from .models import PMDocumentPacket, PMTenant
from .ledger_audit_views import _allocation, _json_allocation

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def owner_payment_review(request,tenant_id):
    ws=_workspace(request)
    tenant=PMTenant.objects.filter(workspace=ws,pk=tenant_id).first()
    if not tenant:return Response({"detail":"Tenant not found."},status=404)
    all_rows=list(tenant.ledger_entries.filter(workspace=ws).order_by("entry_date","id"))
    allocation=_json_allocation(_allocation(all_rows))
    ledger=[row for row in all_rows if row.entry_type=="PAYMENT"]
    receipts_by_month={}
    for receipt in ledger:
        category=receipt.category.strip().upper().replace(" ","_")
        if category=="RENT_HOUSING" or (category=="RENT" and receipt.payment_method=="HOUSING_AUTHORITY"):
            bucket="housing"
        elif category in ("RENT","RENT_TENANT") and receipt.payment_method!="HOUSING_AUTHORITY":
            bucket="tenant"
        else:
            continue  # utility, late fees, deposits and other receipts are not rent
        month=receipt.entry_date.strftime("%Y-%m")
        amounts=receipts_by_month.setdefault(month,{"tenant":Decimal("0"),"housing":Decimal("0")})
        amounts[bucket]+=receipt.amount
    reversed_refs={row.reference for row in all_rows if row.entry_type=="CHARGE"}
    temporary_credits={}
    for row in all_rows:
        match=re.fullmatch(r"OWNER-REPORTED-RENT-ADJUSTMENT-(\d{4}-(?:0[1-9]|1[0-2]))",str(row.reference or ""))
        if (not match or row.entry_type!="CREDIT" or row.category not in ("RENT","RENT_TENANT")
                or row.payment_method=="HOUSING_AUTHORITY" or f"REVERSAL-{row.id}" in reversed_refs
                or row.entry_date.strftime("%Y-%m")!=match.group(1)):
            continue
        month=match.group(1)
        temporary_credits[month]=temporary_credits.get(month,Decimal("0"))+row.amount
    temporary_credit_by_month={key:str(value) for key,value in temporary_credits.items()}
    posted_by_month={month:{key:str(value) for key,value in amounts.items()}
                     for month,amounts in receipts_by_month.items()}
    fees=sum((x.amount if x.entry_type in ("CHARGE","ADJUSTMENT") else -x.amount
              for x in tenant.ledger_entries.filter(workspace=ws,category="LATE_FEE")
              if x.entry_type in ("CHARGE","ADJUSTMENT","CREDIT")),Decimal("0"))
    posted_rent=sum((row.amount if row.entry_type in ("CHARGE","ADJUSTMENT") else -row.amount
                     for row in all_rows if row.category in ("RENT","RENT_TENANT")
                     and row.payment_method!="HOUSING_AUTHORITY"),Decimal("0"))
    packet=PMDocumentPacket.objects.filter(
        workspace=ws,tenant=tenant,
        packet_type="ROXANA_2026_OWNER_REPORTED_PAYMENT_REVIEW").order_by("-id").first()
    if not packet:
        return Response({"report":None,"posted_by_month":posted_by_month,"temporary_credit_by_month":temporary_credit_by_month,"existing_late_fees":str(fees),"posted_rent_balance":str(posted_rent),"posted_housing_unpaid":allocation["housing_unpaid"],"detail":"No owner-reported undated payments are pending review."})
    source=dict(packet.field_data or {})
    months=[]
    for row in source.get("monthly_payment_summary",[]):
        item=dict(row)
        month=item.get("month","")
        posted=receipts_by_month.get(month,{}).get("tenant",Decimal("0"))
        item["tenant_paid_already_posted"]=str(posted)
        item["tenant_payment_not_yet_posted"]=str(max(Decimal("0"),
            Decimal(str(item.get("reported_tenant_paid") or "0"))-posted)) if month!="2026-02" else "0.00"
        temp=temporary_credits.get(month,Decimal("0"))
        item["temporary_reconciliation_credit"]=str(temp)
        item["uncredited_reported_amount"]=str(max(Decimal("0"),Decimal(item["tenant_payment_not_yet_posted"])-temp))
        months.append(item)
    after=[x for x in months if x.get("month")!="2026-02"]
    pending=sum((Decimal(x["tenant_payment_not_yet_posted"]) for x in after),Decimal("0"))
    uncredited=sum((Decimal(x["uncredited_reported_amount"]) for x in after),Decimal("0"))
    posted_balance=sum((x.amount if x.entry_type in ("CHARGE","ADJUSTMENT") else -x.amount
        for x in tenant.ledger_entries.filter(workspace=ws).exclude(category="RENT_HOUSING")
         if x.category.strip().upper().replace(" ","_")!="SECURITY_DEPOSIT"
         and x.payment_method!="HOUSING_AUTHORITY"),Decimal("0"))
    return Response({"posted_by_month":posted_by_month,"temporary_credit_by_month":temporary_credit_by_month,"existing_late_fees":str(fees),"posted_housing_unpaid":allocation["housing_unpaid"],"report":{
        "months":months,"reported_by_owner":True,
        "pending_tenant_receipts_without_dated_transactions":str(pending),
        "posted_tenant_balance":str(posted_balance),
        "pending_uncredited_amount":str(uncredited),
        "provisional_tenant_balance_if_verified":str(posted_balance-uncredited),
        "posted_rent_balance":str(posted_rent),
        "provisional_rent_balance_if_verified":str(posted_rent-uncredited),
        "existing_late_fees":str(fees),
        "potential_additional_late_fees_unposted":source.get("max_additional_late_fees_to_review","0.00"),
        "housing_separate":source.get("mha_unreceived_from_march_to_september","0.00"),
        "security_deposit_applied":"0.00",
        "status":"RECEIPT_MATCHING_PENDING" if pending else "RECEIPTS_MATCH_LEDGER",
        "source_note":source.get("source_note",""),
        "notice":"Undated owner-reported amounts are provisional. Explicit temporary reconciliation credits are already reflected in the posted balance, not receipts; reverse them before matching actual dated receipts. Existing fees are unchanged."
    }})
