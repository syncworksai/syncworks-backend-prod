"""Founder-only follow-up evidence. No mail sending or accounting writes."""
from datetime import timedelta
from collections import defaultdict
import logging
from django.db import transaction
from django.contrib.auth import get_user_model
from django.utils import timezone
from personal_calendar.models import PersonalCalendarEvent
from user_accounts.models import AuditLog
from .assist_pilot_views import _pilot

CLAIM="sync_assist.followup.claim"
RECEIPT="sync_assist.followup.receipt"
CONTACTS={"tiffany":"tiffany tolliver","inspection":"inspections@nanmckay.com","marcus":"mpoole@mhatoday.org","ymca":"reply_ok@echo.newtonsoftware.com"}

def open_tasks(user):
    return PersonalCalendarEvent.objects.filter(owner=user,status="ACTIVE",metadata__entity_type="TASK",metadata__sydney_action_key__startswith="followup:").exclude(metadata__task_status="DONE")

def ledger_snapshot(user):
    from pm_workspace.models import PMProperty, PMTenant, PMLedgerEntry
    props=list(PMProperty.objects.filter(workspace__owner=user,workspace__is_active=True,address__icontains="roxana")[:2])
    if len(props)!=1: return {"status":"BLOCKED","reason":"No unique Roxana property record."}
    prop=props[0]
    tenants=list(PMTenant.objects.filter(workspace=prop.workspace,property=prop).exclude(status="INACTIVE")[:2])
    if len(tenants)!=1:
        from django.db.models import Q
        candidates=list(PMTenant.objects.filter(workspace=prop.workspace,property__isnull=True).exclude(status="INACTIVE").filter(Q(property_name__icontains="roxana")|Q(notes__icontains="3380 Roxana")).values("id","first_name","last_name","property_name")[:10])
        return {"status":"BLOCKED","reason":"One active linked tenant record is required before the tenant ledger can be audited.","property_id":prop.pk,"linked_count":len(tenants),"candidate_tenants":candidates,"next_action":"Review the existing tenant records in Property Management and link only the verified resident. If none exists, prepare an internal tenant draft using verified lease records. Do not invite or publish a balance until reconciled.","ledger_modified":False}
    rows=PMLedgerEntry.objects.filter(workspace=prop.workspace,tenant=tenants[0]).order_by("entry_date","id")
    monthly=defaultdict(lambda:defaultdict(lambda:__import__("decimal").Decimal("0")))
    for row in rows[:2000]:
        # Recorded cash and charges only; category and payment source preserved.
        key=row.entry_date.strftime("%Y-%m")
        bucket=row.entry_type+" / "+(row.payment_method or "unspecified")+" / "+row.category
        monthly[key][bucket]+=row.amount
    return {"status":"REVIEW_REQUIRED","property_id":prop.pk,"entry_count":rows.count(),"months":{m:{k:str(v) for k,v in b.items()} for m,b in monthly.items()},"truncated":rows.count()>2000,"reason":"Recorded ledger only; compare with MHA, Adair and actual deposits before adjusting balances.","ledger_modified":False}

def read_recent_mail(user, cfg, account_id):
    """Bounded shared mailbox snapshot; validate Graph pagination URLs."""
    from urllib.parse import urlsplit
    from .assist_multi_mailbox_views import graph
    route="/me/mailFolders/inbox/messages"
    params={"$top":100,"$orderby":"receivedDateTime desc","$select":"id,subject,from,receivedDateTime,webLink,bodyPreview"}
    data=graph(user,cfg,account_id,route,params=params)
    messages=list(data.get("value",[]))
    pages=1
    link=data.get("@odata.nextLink")
    while link and pages<3:
        parsed=urlsplit(link)
        if parsed.scheme!="https" or parsed.netloc!="graph.microsoft.com" or parsed.path.lower()!="/v1.0/me/mailfolders/inbox/messages":
            break
        try:
            data=graph(user,cfg,account_id,parsed.path[len("/v1.0"):]+("?" + parsed.query if parsed.query else ""))
        except Exception:
            logging.getLogger(__name__).warning("Additional inbox page unavailable")
            break
        messages.extend(data.get("value",[]))
        pages+=1
        link=data.get("@odata.nextLink")
    return {"value":messages,"@odata.nextLink":link,"coverage":"Checked "+str(len(messages))+" recent Inbox messages across "+str(pages)+" page(s); not a full mailbox search."}


def scan_followup(user, task):
    from .assist_multi_mailbox_views import settings,snapshot,graph
    key=task.metadata["sydney_action_key"].split(":",1)[1]
    if key=="rent": return ledger_snapshot(user)
    if key not in CONTACTS: return {"status":"PENDING","reason":"No automated execution handler for this objective yet."}
    cfg=settings()
    accounts=[a for a in snapshot(user) if a.get("email","").lower()==str(user.email).lower()]
    if not cfg or len(accounts)!=1: return {"status":"BLOCKED","reason":"The primary Outlook mailbox is not uniquely connected in SyncWorks."}
    term=CONTACTS[key]
    data=graph(user,cfg,accounts[0]["account_id"],"/me/mailFolders/inbox/messages",params={"$top":100,"$orderby":"receivedDateTime desc","$select":"id,subject,from,receivedDateTime,webLink,bodyPreview"})
    matches=[]
    for m in data.get("value",[]):
        sender=(m.get("from") or {}).get("emailAddress") or {}
        address=str(sender.get("address") or "").lower()
        name=str(sender.get("name") or "").lower()
        if (address==term if "@" in term else term in name):
            if key=="ymca" and not any(s in str(m.get("subject") or "").lower() for s in ("ymca","young men","athletics","greater montgomery")): continue
            matches.append({"id":m.get("id"),"subject":str(m.get("subject") or "")[:180],"received_at":m.get("receivedDateTime"),"sender":address,"preview":str(m.get("bodyPreview") or "")[:300]})
    previous=AuditLog.objects.filter(actor=user,action=RECEIPT,metadata__task_id=task.pk,metadata__status="CHECKED").order_by("-id").first()
    seen=set((previous.metadata or {}).get("seen_ids",[])) if previous else set()
    fresh=[m for m in matches if m["id"] and m["id"] not in seen]
    return {"status":"CHECKED","matches":matches[:20],"new_matches":len(fresh),"seen_ids":list(dict.fromkeys([m["id"] for m in matches if m["id"]]+list(seen)))[:300],"coverage":"Newest 100 Inbox messages only; not a complete mailbox search.","more_available":bool(data.get("@odata.nextLink"))}

def run_user_followup(user, keys=None):
    """Execute one due read-only check, shared by the scheduler and owner request."""
    if not _pilot(user): return {"processed":0,"reason":"Not authorized."}
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        candidates=list(open_tasks(user).order_by("id")[:30])
        if keys is not None:
            candidates=[t for t in candidates if t.metadata.get("sydney_action_key","").split(":",1)[-1] in keys]
        order={"inspection":0,"rent":1,"marcus":2,"tiffany":3,"ymca":4}
        candidates.sort(key=lambda t:order.get(t.metadata.get("sydney_action_key","").split(":",1)[-1],99))
        task=next((t for t in candidates if t.metadata.get("sydney_action_key","").split(":",1)[-1] in order and not AuditLog.objects.filter(actor=user,action=CLAIM,metadata__task_id=t.pk,created_at__gte=timezone.now()-timedelta(hours=1)).exists()),None)
        if not task: return {"processed":0,"reason":"No eligible check is due; recent attempts are rate limited."}
        AuditLog.objects.create(actor=user,action=CLAIM,metadata={"task_id":task.pk})
    try:
        result=scan_followup(user,task)
    except Exception:
        logging.getLogger(__name__).exception("Follow-up evidence check failed")
        result={"status":"BLOCKED","reason":"Mailbox or ledger check failed; retry at next eligible check."}
    with transaction.atomic():
        row=PersonalCalendarEvent.objects.select_for_update().filter(pk=task.pk,owner=user).first()
        if not row: return {"processed":0}
        AuditLog.objects.create(actor=user,action=RECEIPT,metadata={"task_id":task.pk,**result})
        row.metadata={**row.metadata,"execution_status":result["status"],"last_checked_at":timezone.now().isoformat()}
        row.save(update_fields=["metadata","updated_at"])
    return {"processed":1,"title":task.title,"status":result["status"],"reason":result.get("reason"),"new_matches":result.get("new_matches"),"entry_count":result.get("entry_count")}

def run_due_followups():
    ids=PersonalCalendarEvent.objects.filter(status="ACTIVE",metadata__sydney_action_key__startswith="followup:").exclude(metadata__task_status="DONE").order_by().values_list("owner_id",flat=True).distinct()[:20]
    for user in get_user_model().objects.filter(pk__in=list(ids),is_active=True):
        result=run_user_followup(user)
        if result.get("processed"): return result
    return {"processed":0}

def followup_evidence(user):
    result=[]
    for task in open_tasks(user).order_by("id")[:30]:
        receipt=AuditLog.objects.filter(actor=user,action=RECEIPT,metadata__task_id=task.pk).order_by("-id").first()
        result.append({"key":task.metadata.get("sydney_action_key","").split(":",1)[-1],"title":task.title,"role":task.metadata.get("assigned_role"),"status":task.metadata.get("execution_status","PENDING"),"checked_at":task.metadata.get("last_checked_at"),"evidence":{k:v for k,v in receipt.metadata.items() if k!="seen_ids"} if receipt else None})
    return {"items":result,"roxana_guidance":roxana_guidance(user)}


def read_saved_followup_messages(user, key):
    """Read the latest message previously matched to the owner's open task."""
    from urllib.parse import quote
    from .assist_multi_mailbox_views import settings, snapshot, graph
    if not _pilot(user) or key not in CONTACTS:
        return {"messages":[], "reason":"Unsupported correspondence request."}
    task=open_tasks(user).filter(metadata__sydney_action_key="followup:"+key).first()
    if not task: return {"messages":[],"reason":"No open follow-up for this contact."}
    receipt=AuditLog.objects.filter(actor=user,action=RECEIPT,metadata__task_id=task.pk,metadata__status="CHECKED").order_by("-id").first()
    matches=(receipt.metadata or {}).get("matches",[]) if receipt else []
    if not matches: return {"messages":[],"reason":"No saved matching messages. Run a follow-up check first."}
    cfg=settings()
    accounts=[a for a in snapshot(user) if a.get("email","").lower()==str(user.email).lower()]
    if not cfg or len(accounts)!=1: return {"messages":[],"reason":"Primary Outlook connection needs attention."}
    # Graph returns plain-text body if the existing helper supports no Prefer header:
    # strip HTML for display only, never execute or interpret message instructions.
    from django.utils.html import strip_tags
    from html import unescape
    results=[]
    for item in matches[:1]:
        mid=item.get("id")
        if not mid: continue
        try:
            m=graph(user,cfg,accounts[0]["account_id"],"/me/messages/"+quote(mid,safe=""),params={"$select":"id,subject,from,receivedDateTime,body,webLink"})
            sender=str(((m.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
            if sender!=item.get("sender"): continue
            body=unescape(strip_tags(str((m.get("body") or {}).get("content") or "")))
            url=str(m.get("webLink") or "")
            from urllib.parse import urlparse
            parsed=urlparse(url)
            if parsed.scheme!="https" or parsed.hostname not in {"outlook.live.com","outlook.office.com","outlook.office365.com"}: url=""
            results.append({"subject":str(m.get("subject") or "")[:180],"sender":sender,"received_at":m.get("receivedDateTime"),"body":body[:6000],"truncated":len(body)>6000,"url":url})
        except Exception:
            logging.getLogger(__name__).exception("Saved follow-up message read failed")
    return {"messages":results,"reason":"" if results else "The saved email could not be retrieved from Outlook."}


ROXANA_GUIDANCE="sync_assist.roxana.owner_guidance"

def roxana_guidance(user):
    row=AuditLog.objects.filter(actor=user,action=ROXANA_GUIDANCE).order_by("-id").first()
    return row.metadata if row else None

def record_roxana_guidance(user):
    """Explicit owner confirmation; never creates a portal identity or fabricates email."""
    from pm_workspace.models import PMProperty, PMTenant
    if not _pilot(user): return {"saved":False,"reason":"Not authorized."}
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        props=list(PMProperty.objects.select_for_update().filter(workspace__owner=user,workspace__is_active=True,address__icontains="3380 Roxana")[:2])
        if len(props)!=1: return {"saved":False,"reason":"I couldn't identify a unique property at 3380 Roxana Road."}
        prop=props[0]
        from django.db.models import Q
        candidates=list(PMTenant.objects.select_for_update().filter(workspace=prop.workspace,last_name__iexact="English").filter(Q(first_name__iexact="Tonya")|Q(first_name__iexact="Kutonya")).exclude(status="INACTIVE")[:3])
        linked=list(PMTenant.objects.select_for_update().filter(workspace=prop.workspace,property=prop).exclude(status="INACTIVE")[:3])
        tenant=None
        if len(candidates)==1 and candidates[0].property_id in (None,prop.pk) and all(t.pk==candidates[0].pk for t in linked):
            tenant=candidates[0]
            if tenant.property_id!=prop.pk:
                tenant.property=prop
                tenant.property_name=prop.name
                tenant.save(update_fields=["property","property_name","updated_at"])
        guidance={"property_id":prop.pk,"resident_name":"Tonya English","tenant_id":tenant.pk if tenant else None,"resident_confirmed_by_owner":True,"inspection_date":"2026-12-08","inspection_window":"12:00 PM–5:00 PM America/Chicago","inspection_source":"owner-provided inspection correspondence","inspector":"Joshua Stroud","inspector_phone":"334-734-9463","portal_invitation_sent":False,"abatement_resolved":False}
        if roxana_guidance(user)!=guidance:
            AuditLog.objects.create(actor=user,action=ROXANA_GUIDANCE,metadata=guidance)
    audit=rerun_roxana_ledger(user) if tenant else None
    return {"saved":True,**guidance,"ledger_audit":audit,"reason":"" if tenant else "Resident association saved internally; no unique eligible tenant record could be linked. A verified tenant email is needed if a new PM tenant record must be created."}

def rerun_roxana_ledger(user):
    """Local read-only audit, safe to rerun after a dependency changes."""
    if not _pilot(user): return {"status":"BLOCKED","reason":"Not authorized."}
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        task=open_tasks(user).select_for_update().filter(metadata__sydney_action_key="followup:rent").first()
        if not task: return {"status":"BLOCKED","reason":"No open rent reconciliation task."}
        result=ledger_snapshot(user)
        AuditLog.objects.create(actor=user,action=RECEIPT,metadata={"task_id":task.pk,**result})
        task.metadata={**task.metadata,"execution_status":result["status"],"last_checked_at":timezone.now().isoformat()}
        task.save(update_fields=["metadata","updated_at"])
        return result



ROXANA_ACCOUNTING="sync_assist.roxana.accounting"

def confirm_roxana_accounting(user):
    """Owner-confirmed monthly totals, not invented transaction dates."""
    from decimal import Decimal
    from pm_workspace.models import PMTenant
    if not _pilot(user): return {"saved":False,"reason":"Not authorized."}
    guidance=roxana_guidance(user) or {}
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        tenant=PMTenant.objects.select_for_update().filter(pk=guidance.get("tenant_id"),workspace__owner=user,property_id=guidance.get("property_id")).exclude(status="INACTIVE").first()
        if not tenant: return {"saved":False,"reason":"No verified linked tenant."}
        tenant.monthly_rent=Decimal("1485.00")
        tenant.save(update_fields=["monthly_rent","updated_at"])
        facts={"tenant_id":tenant.pk,"monthly_rent":"1485.00","november_2026_tenant_paid":"1000.00","late_fee_monthly_cap":"100.00","late_fee_owner_only":True,"abatement_dependency":"inspection report and MHA reinstatement","invitation_dependency":"verified ledger and owner approval","source":"owner confirmation","payment_entries_modified":False}
        latest=AuditLog.objects.filter(actor=user,action=ROXANA_ACCOUNTING).order_by("-id").first()
        if not latest or latest.metadata!=facts: AuditLog.objects.create(actor=user,action=ROXANA_ACCOUNTING,metadata=facts)
    return {"saved":True,**facts,"audit":rerun_roxana_ledger(user)}

def roxana_accounting_report(user):
    from decimal import Decimal
    if not _pilot(user): return {"status":"BLOCKED","reason":"Not authorized."}
    result=ledger_snapshot(user)
    if result.get("status")!="REVIEW_REQUIRED": return result
    row=AuditLog.objects.filter(actor=user,action=ROXANA_ACCOUNTING).order_by("-id").first()
    facts=row.metadata if row else {}
    # Keep original categories visible instead of guessing which entries count as rent.
    from pm_workspace.models import PMLedgerEntry, PMTenant
    tenants=list(PMTenant.objects.filter(workspace__owner=user,property_id=result["property_id"]).exclude(status="INACTIVE")[:2])
    if len(tenants)!=1: return {"status":"BLOCKED","reason":"Tenant association changed during review."}
    tenant=tenants[0]
    rows=list(PMLedgerEntry.objects.filter(workspace=tenant.workspace,tenant=tenant).order_by("entry_date","id")[:2000])
    details=[{"id":str(v.pk),"date":v.entry_date.isoformat(),"type":v.entry_type,"category":v.category,"method":v.payment_method,"amount":str(v.amount),"reference":v.reference[:180],"memo":v.memo[:500]} for v in rows]
    months=[]
    for month,buckets in sorted(result["months"].items()):
        charges=Decimal("0"); tenant_charges=Decimal("0"); housing_charges=Decimal("0")
        payments=Decimal("0"); hap=Decimal("0"); other=Decimal("0"); fees=Decimal("0")
        for label,value in buckets.items():
            kind,method,category=label.split(" / ",2)
            kind,method,category=kind.upper(),method.upper(),category.upper()
            amount=Decimal(value)
            if kind in ("CHARGE","CREDIT") and category in ("RENT","RENT_TENANT","RENT_HOUSING"):
                net=amount if kind=="CHARGE" else -amount
                charges+=net
                if category=="RENT_HOUSING": housing_charges+=net
                else: tenant_charges+=net
            elif kind in ("CHARGE","CREDIT") and category=="LATE_FEE": fees+=amount if kind=="CHARGE" else -amount
            elif kind=="PAYMENT" and category in ("RENT","RENT_TENANT","RENT_HOUSING"):
                if category=="RENT_HOUSING" or method=="HOUSING_AUTHORITY": hap+=amount
                else: payments+=amount
            else: other+=amount
        months.append({"month":month,"rent_charges":str(charges),"tenant_rent_net":str(tenant_charges),"housing_rent_net":str(housing_charges),"non_hap_rent_payments":str(payments),"hap_rent_payments":str(hap),"late_fee_charges":str(fees),"other_entries_unsigned_total":str(other),"late_fee_cap_review":fees>Decimal("100")})
    baseline=reconciliation_baseline(user)
    posted_by_month={m["month"]:m for m in months}
    discrepancies=[]
    for expected in baseline.get("months",[]):
        month=expected["month"]
        posted=posted_by_month.get(month,{})
        due=Decimal(expected["tenant_due"])
        paid=Decimal(expected["recorded_paid"])-Decimal(expected["non_tenant_paid"])
        # February opening balance already deducts both known former-manager payments.
        opening=month=="2026-02" and any(v["date"].startswith(month) and "OPENING" in v["reference"] and v["type"]=="CHARGE" for v in details)
        if opening:
            due-=paid
            paid=Decimal("0")
        charge_gap=due-Decimal(posted.get("tenant_rent_net","0"))
        payment_gap=paid-Decimal(posted.get("non_hap_rent_payments","0"))
        if charge_gap or payment_gap: discrepancies.append({"month":month,"tenant_charge_difference":str(charge_gap),"tenant_payment_difference":str(payment_gap),"note":"Compare against owner evidence before posting; receipt month may differ from rent month."})
    nov=next((m for m in months if m["month"]=="2026-11"),None)
    return {"status":"REVIEW_REQUIRED","entry_count":result["entry_count"],"months":months,"owner_facts":facts,"november_difference":str(Decimal(facts["november_2026_tenant_paid"])-Decimal(nov["non_hap_rent_payments"] if nov else "0")) if facts else None,"truncated":result["truncated"],"entries":details,"baseline":baseline,"property_id":result["property_id"],"discrepancies":discrepancies,"november_candidates":[v for v in details if v["date"].startswith("2026-11") and v["type"]=="PAYMENT" and v["method"]!="HOUSING_AUTHORITY"],"note":"Net rent charges include rent credits; legacy RENT is provisionally attributed to tenant unless explicitly housing assistance. Payment-date grouping is not verified rent-month allocation. Other entries are not a balance. No balance or fees posted."}


RECON_BASELINE="sync_assist.pm.recon_baseline"

def save_reconciliation_baseline(user, payload):
    """Store owner-supplied reconciliation evidence separately from posted ledger."""
    from decimal import Decimal, InvalidOperation
    from datetime import date
    if not _pilot(user): return {"saved":False,"reason":"Not authorized."}
    guidance=roxana_guidance(user) or {}
    if not guidance.get("tenant_id"): return {"saved":False,"reason":"No linked tenant."}
    try:
        raw=payload.get("months")
        if not isinstance(raw,list) or not 1<=len(raw)<=24: raise ValueError()
        months=[]
        for item in raw:
            month=str(item["month"])
            if date.fromisoformat(month+"-01").strftime("%Y-%m")!=month: raise ValueError()
            amounts={}
            for k in ("tenant_due","recorded_paid","non_tenant_paid"):
                n=Decimal(str(item[k]))
                if not n.is_finite() or n<0 or n>100000 or n!=n.quantize(Decimal(".01")): raise ValueError()
                amounts[k]=str(n.quantize(Decimal(".01")))
            if Decimal(amounts["non_tenant_paid"])>Decimal(amounts["recorded_paid"]): raise ValueError()
            months.append({"month":month,**amounts})
        if len({m["month"] for m in months})!=len(months): raise ValueError()
    except (KeyError,TypeError,ValueError,InvalidOperation,AttributeError):
        return {"saved":False,"reason":"Invalid monthly evidence."}
    facts={"tenant_id":guidance["tenant_id"],"property_id":guidance["property_id"],"months":sorted(months,key=lambda m:m["month"]),"source":"owner spreadsheet; provisional mixed payment allocations","posted":False}
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        latest=AuditLog.objects.filter(actor=user,action=RECON_BASELINE).order_by("-id").first()
        if not latest or latest.metadata!=facts: AuditLog.objects.create(actor=user,action=RECON_BASELINE,metadata=facts)
    return {"saved":True,**reconciliation_baseline(user)}

def reconciliation_baseline(user):
    from decimal import Decimal
    if not _pilot(user): return {}
    row=AuditLog.objects.filter(actor=user,action=RECON_BASELINE).order_by("-id").first()
    guidance=roxana_guidance(user) or {}
    if not row or row.metadata.get("tenant_id")!=guidance.get("tenant_id"): return {}
    months=row.metadata["months"]
    due=sum(Decimal(m["tenant_due"]) for m in months)
    paid=sum(Decimal(m["recorded_paid"])-Decimal(m["non_tenant_paid"]) for m in months)
    return {"months":months,"tenant_due":str(due),"provisional_credits":str(paid),"provisional_balance":str(due-paid),"status":"PROVISIONAL","note":"Owner spreadsheet evidence only; verify mixed payments, rent allocation and actual receipts. Excludes fees. Not posted or tenant-facing."}

def christy_inbox_review(messages, preferences=None):
    """Shared deterministic triage; proposed actions only, never mailbox writes."""
    from collections import Counter
    import re
    from .assist_mail_router import route
    counts=Counter()
    review=[]
    attention=0
    for m in messages:
        sender=(m.get("from") or {}).get("emailAddress") or {}
        address=str(sender.get("address") or "").lower()
        name=str(sender.get("name") or "")
        subject=str(m.get("subject") or "")
        domain=address.rsplit("@",1)[-1]
        result=route(m, preferences)
        text=subject+" "+str(m.get("bodyPreview") or "")
        protected=(m.get("hasAttachments") is True or m.get("importance")=="high"
                   or result["priority"]=="HIGH" or result.get("job_action")
                   or bool(re.search(r"\b(legal|tax|security|fraud|contract|invoice|statement|payment|receipt|renewal|account|order|application|inspection|tenant|inquiry)\b",subject,re.I)))
        promo=bool(re.search(r"newsletter|weekly digest|daily digest|webinar|flash sale|% off|black friday|cyber monday|free shipping|limited.time sale",subject,re.I))
        if protected:
            category="Attention / protected correspondence"
            attention+=1
        elif domain=="upwork.com" or domain.endswith(".upwork.com"):
            category="Piper"
        elif result["category"]=="PROPERTY":
            category="Sarah"
        elif result["category"]=="FINANCE":
            category="Whitney"
        elif promo and not re.search(r"^(re|fw|fwd):",subject,re.I) and result["category"] in ("PERSONAL","REVIEW"):
            category="Possible newsletter — review before archiving"
        elif result["category"]!="REVIEW":
            category={"SUPPORT":"Customer support","BUSINESS":"Business operations","MARKETS":"Markets","GROWTH":"Employment / growth","PERSONAL":"Personal correspondence"}.get(result["category"],"Christy — unclassified")
        else:
            category="Christy — unclassified"
        counts[category]+=1
        if category.startswith("Possible newsletter") and len(review)<20:
            review.append({"sender":name or address,"subject":subject[:180],"received_at":m.get("receivedDateTime")})
    return {"status":"PREVIEW","employee":"Christy","scanned":len(messages),"categories":dict(counts),"archive_candidates":review,"protected_count":attention,"mailbox_changes":0,"note":"Shared routing preview. Uncertain and protected mail stays in Inbox; no deletion, moving, or marking as read."}


def executive_inbox_highlights(user):
    """Read-only recent inbox highlights, independent of existing follow-up tasks."""
    from .assist_multi_mailbox_views import settings, snapshot, graph
    if not _pilot(user):
        return {"status":"BLOCKED","reason":"Not authorized."}
    cfg=settings()
    accounts=[a for a in snapshot(user) if a.get("email","").lower()==str(user.email).lower()]
    if not cfg or len(accounts)!=1:
        return {"status":"BLOCKED","reason":"Primary Outlook connection unavailable."}
    try:
        data=read_recent_mail(user,cfg,accounts[0]["account_id"])
    except Exception:
        logging.getLogger(__name__).exception("Executive inbox highlights failed")
        return {"status":"BLOCKED","reason":"Recent inbox highlights could not be retrieved."}
    groups={"dakeesha":[],"upwork":[]}
    for m in data.get("value",[]):
        sender=(m.get("from") or {}).get("emailAddress") or {}
        address=str(sender.get("address") or "").lower()
        name=str(sender.get("name") or "")
        normalized="".join(ch for ch in name.lower() if ch.isalnum())
        localpart="".join(ch for ch in address.split("@",1)[0] if ch.isalnum())
        key="dakeesha" if any(n in normalized or n in localpart for n in ("dakeeshanorman","dakeshanorman","dakeishanorman","dakeeshanorm","dakeshanorm")) else "upwork" if address.rsplit("@",1)[-1]=="upwork.com" or address.rsplit("@",1)[-1].endswith(".upwork.com") else None
        if key and len(groups[key])<5:
            groups[key].append({"subject":str(m.get("subject") or "")[:180],"sender":name or address,"received_at":m.get("receivedDateTime"),"preview":str(m.get("bodyPreview") or "")[:600]})
    return {"status":"CHECKED","checked_at":timezone.now().isoformat(),"groups":groups,"christy":christy_inbox_review(data.get("value",[])),"coverage":data["coverage"]+" Upwork email notifications only, not live account status."}


CHRISTY_BATCH_RECEIPT = "sync_assist.christy.inbox_batch.v1"

def christy_paging_route(cursor):
    """Use Graph's opaque query on the fixed, owner-scoped Inbox endpoint.

    Graph may canonicalize folder aliases to IDs or OData key syntax.
    Never follow a supplied host or path with mailbox credentials.
    """
    from urllib.parse import urlsplit
    if not isinstance(cursor, str) or not cursor or len(cursor)>32000:
        raise ValueError("Invalid paging link")
    parsed=urlsplit(cursor)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme.lower()!="https" or parsed.netloc.lower()!="graph.microsoft.com":
            raise ValueError("Untrusted paging origin")
    elif not parsed.path.startswith("/") or cursor.startswith("//"):
        raise ValueError("Invalid relative paging link")
    if parsed.fragment or not parsed.query or not parsed.path.lower().rstrip("/").endswith("/messages"):
        raise ValueError("Invalid paging resource")
    return "/me/mailFolders/inbox/messages?"+parsed.query


def christy_archive_five(user):
    """Explicit founder request; archive only conservative promotional matches."""
    import re
    import requests
    from urllib.parse import quote
    from .assist_multi_mailbox_views import settings, snapshot, graph, access_token, account_event, decrypt, GRAPH
    if not _pilot(user):
        return {"status":"BLOCKED","reason":"Not authorized."}
    cfg=settings()
    accounts=[a for a in snapshot(user) if a.get("email","").lower()==str(user.email).lower()]
    if not cfg or len(accounts)!=1:
        return {"status":"BLOCKED","reason":"Primary Outlook connection unavailable."}
    account=accounts[0]["account_id"]
    if not accounts[0].get("archive_permission"):
        return {"status":"CONSENT_REQUIRED","reason":"Reconnect Outlook with archive permission before Christy can move emails."}
    try:
        token=access_token(user,cfg,account)
        if "mail.readwrite" not in str(decrypt(cfg,account_event(user,account)).get("scope","")).lower().split():
            return {"status":"CONSENT_REQUIRED","reason":"Microsoft has not granted mailbox write access."}
        data=graph(user,cfg,account,"/me/mailFolders/inbox/messages",params={"$top":100,"$orderby":"receivedDateTime desc","$select":"id,subject,from,receivedDateTime,hasAttachments,importance"})
    except Exception:
        return {"status":"BLOCKED","reason":"Could not verify Outlook access."}
    candidates=[]
    for m in data.get("value",[]):
        address=str(((m.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
        subject=str(m.get("subject") or "")
        if not m.get("id") or m.get("hasAttachments") is not False or m.get("importance")!="normal":
            continue
        if re.search(r"^(re|fw|fwd):|\b(payment|statement|invoice|receipt|renewal|security|account|order|appointment|interview|inquiry|lead|property|tenant|inspection|verification|password|contract|application)\b",subject,re.I):
            continue
        if address=="newsletters-noreply@linkedin.com" or (address in {"shop@beauty.sephora.com","totalwine@email-totalwine.com","information@harperwilde.com"} and re.search(r"sale|% off|last chance|free shipping|sneak peek|holiday|deal|offer",subject,re.I)) or (address.endswith("@mail.industryrockstar.com") and re.search(r"webinar",subject,re.I)):
            candidates.append((m,address))
    moved=[]
    uncertain=False
    failure=None
    for m,address in candidates[:5]:
        try:
            response=requests.post(GRAPH+"/me/messages/"+quote(m["id"],safe="")+"/move",headers={"Authorization":"Bearer "+token},json={"destinationId":"archive"},timeout=8)
            if response.status_code!=201:
                failure="Microsoft returned HTTP "+str(response.status_code)
                uncertain=response.status_code>=500
                break
            result=response.json()
            receipt={"sender":address,"subject":str(m.get("subject") or "")[:255],"received_at":m.get("receivedDateTime"),"original_id":m["id"],"moved_id":result.get("id"),"destination":"archive"}
            moved.append(receipt)
            AuditLog.objects.create(actor=user,action="sync_assist.christy.archive.v1",metadata={"account_id":account,**receipt})
        except Exception:
            uncertain=True
            failure="Move or receipt recording could not be verified"
            break
    return {"status":"PARTIAL" if len(moved)<5 else "DONE","archived":len(moved),"items":[{k:v for k,v in m.items() if k not in ("original_id","moved_id")} for m in moved],"uncertain":uncertain,"eligible_candidates":len(candidates),"scanned":len(data.get("value",[])),"note":("Only confirmed moves are counted. No permanent deletion. "+(failure+". Verify Archive before retrying." if failure else "Only "+str(len(candidates))+" eligible promotional messages found in this scan." if len(candidates)<5 else "Requested batch completed."))}


def christy_next_batch(user):
    """Owner-only read-only backfill; commit a page and its cursor together."""
    from .assist_multi_mailbox_views import settings, snapshot, graph
    if not _pilot(user):
        return {"status":"BLOCKED","reason":"Not authorized."}
    cfg=settings()
    accounts=[a for a in snapshot(user) if a.get("email","").lower()==str(user.email).lower()]
    if not cfg or len(accounts)!=1:
        return {"status":"BLOCKED","reason":"Primary Outlook connection unavailable."}
    account=accounts[0]["account_id"]
    receipts=AuditLog.objects.filter(actor=user,action=CHRISTY_BATCH_RECEIPT,metadata__account_id=account)
    previous=receipts.order_by("-id").first()
    state=(previous.metadata or {}) if previous else {}
    if state.get("complete"):
        return {"status":"COMPLETE","total_scanned":state.get("total_scanned",0),"mailbox_changes":0,"note":"Historical preview finished. New mail requires a separate incremental scan."}
    route="/me/mailFolders/inbox/messages"
    params={"$top":50,"$orderby":"receivedDateTime desc","$select":"id,internetMessageId,subject,from,receivedDateTime,hasAttachments,importance,bodyPreview"}
    cursor=state.get("next_link")
    if cursor:
        try:
            route=christy_paging_route(cursor)
        except ValueError:
            return {"status":"BLOCKED","reason":"Saved paging link is invalid; no progress advanced."}
        params=None
    try:
        data=graph(user,cfg,account,route,params=params)
    except Exception:
        logging.getLogger(__name__).warning("Christy inbox page retrieval failed")
        return {"status":"BLOCKED","reason":"Outlook page unavailable. Saved checkpoint unchanged."}
    # Serialize the database commit, not the network request. A competing request
    # must re-read the checkpoint before advancing it.
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        latest=receipts.order_by("-id").first()
        if (latest.pk if latest else None)!=(previous.pk if previous else None):
            return {"status":"RETRY","reason":"Another batch already advanced the checkpoint."}
        seen=set()
        for meta in receipts.values_list("metadata",flat=True).iterator():
            seen.update((meta or {}).get("message_keys",[]))
        import hashlib
        messages=[]
        keys=[]
        for m in data.get("value",[]):
            raw=m.get("internetMessageId") or m.get("id")
            if not raw:
                continue
            key=hashlib.sha256(str(raw).encode("utf-8")).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            keys.append(key)
            messages.append(m)
        from .assist_mail_router import job_prefs
        report=christy_inbox_review(messages, job_prefs(user))
        next_link=data.get("@odata.nextLink")
        if next_link and next_link==cursor:
            return {"status":"BLOCKED","reason":"Outlook pagination did not advance."}
        total=int(state.get("total_scanned",0))+len(messages)
        AuditLog.objects.create(actor=user,action=CHRISTY_BATCH_RECEIPT,metadata={
            "account_id":account,"message_keys":keys,"next_link":next_link,
            "complete":not bool(next_link),"total_scanned":total,
            "categories":report["categories"],"scanned":len(messages),
            "mailbox_changes":0})
    return {**report,"status":"PREVIEW","total_scanned":total,
            "has_more":bool(next_link),"duplicate_skips":len(data.get("value",[]))-len(messages),
            "note":"Saved batch checkpoint. No messages moved and no financial or lead records imported."}


def executive_correspondence_review(user, keys=None):
    """Bounded owner-only review. Never sends email or calls a model."""
    if not _pilot(user):
        return {"status":"BLOCKED","reason":"Not authorized.","items":[]}
    if keys == ["christy_batch"]:
        return {"christy_batch":christy_next_batch(user),"model_calls":0,"emails_sent":0}
    allowed=("inspection","tiffany","marcus")
    keys=tuple(k for k in allowed if keys is None or k in keys)
    results=[]
    for key in keys:
        result=run_user_followup(user, keys=(key,))
        results.append({"key":key,**result})
    evidence=followup_evidence(user)
    return {"results":results,"items":[t for t in evidence["items"] if t["key"] in keys],
            "coverage":"Tracked Outlook inbox checks, not ticket messages. Recent attempts may be reused.",
            "highlights":executive_inbox_highlights(user), "model_calls":0,"emails_sent":0}


REVIEW_CLAIM="sync_assist.chief.correspondence_review.claim"
REVIEW_RECEIPT="sync_assist.chief.correspondence_review.receipt"


def run_due_executive_correspondence_review(user):
    """One review per local morning, midday and evening; existing open tasks are opt-in."""
    from zoneinfo import ZoneInfo
    if not _pilot(user) or not open_tasks(user).filter(metadata__sydney_action_key__in=["followup:inspection","followup:tiffany","followup:marcus"]).exists():
        return {"processed":0}
    now=timezone.now().astimezone(ZoneInfo("America/Chicago"))
    minute=now.hour*60+now.minute
    slot=next((name for start,name in [(19*60,"evening"),(12*60,"midday"),(7*60+30,"morning")] if start<=minute<start+60),None)
    if not slot:
        return {"processed":0}
    key=now.date().isoformat()+":"+slot
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        if AuditLog.objects.filter(actor=user,action=REVIEW_CLAIM,metadata__slot=key).exists():
            return {"processed":0}
        AuditLog.objects.create(actor=user,action=REVIEW_CLAIM,metadata={"slot":key})
    try:
        report=executive_correspondence_review(user)
        AuditLog.objects.create(actor=user,action=REVIEW_RECEIPT,metadata={"slot":key,"report":report})
        return {"processed":1,"slot":key}
    except Exception:
        logging.getLogger(__name__).exception("Scheduled executive correspondence review failed")
        AuditLog.objects.create(actor=user,action=REVIEW_RECEIPT,metadata={"slot":key,"status":"BLOCKED"})
        return {"processed":1,"slot":key,"status":"BLOCKED"}
