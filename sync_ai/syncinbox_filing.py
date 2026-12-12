"""Founder filing pilot. No automatic worker activation, sending or deletion."""
from urllib.parse import quote
import requests
from django.contrib.auth import get_user_model
from django.db import transaction
from user_accounts.models import AuditLog
from .assist_multi_mailbox_views import settings, graph, access_token, account_event, decrypt, GRAPH
from .assist_mail_router import filing_policy, apply_filing_policy, route, job_prefs
from .syncinbox_intents import classify_intents

INTENT="syncinbox.move.intent"
RECEIPT="syncinbox.move.receipt"
FAILED="syncinbox.move.unconfirmed"

def run_filing(user, account, *, preview=False):
    from .assist_pilot_views import _pilot
    if not _pilot(user):
        return {"status":"BLOCKED","reason":"Private pilot only.","moved":0}
    cfg=settings()
    if not cfg:
        return {"status":"BLOCKED","reason":"Outlook unavailable.","moved":0}
    receipts=[]
    # Serialize manual filing runs for this owner. Each move commits its intent
    # before the provider call, then records the result separately.
    for step in range(1 if preview else 5):
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            record=account_event(user,account)
            if not record or not record.metadata.get("archive_permission"):
                return {"status":"BLOCKED","reason":"Write permission required.","moved":len(receipts),"items":receipts}
            rules=filing_policy(user,account)
            if not rules:
                return {"status":"BLOCKED","reason":"Save explicit filing rules first.","moved":len(receipts),"items":receipts}
            try:
                token=access_token(user,cfg,account)
                if "mail.readwrite" not in str(decrypt(cfg,account_event(user,account)).get("scope","")).lower().split():
                    raise ValueError("Write permission missing.")
                inbox=graph(user,cfg,account,"/me/mailFolders/inbox")
                messages=graph(user,cfg,account,"/me/mailFolders/inbox/messages",params={
                    "$top":75,"$orderby":"receivedDateTime desc",
                    "$select":"id,internetMessageId,parentFolderId,subject,from,bodyPreview,hasAttachments,importance"})
                prefs=job_prefs(user)
                candidate=None
                for msg in messages.get("value",[]):
                    mid=msg.get("id")
                    if not mid or not msg.get("internetMessageId") or msg.get("parentFolderId")!=inbox.get("id"):
                        continue
                    if classify_intents(msg)["keep_visible"]:
                        continue
                    row=apply_filing_policy(msg,route(msg,prefs),rules)
                    dest=row.get("proposed_folder_id")
                    if row["filing_action"]!="SUGGEST_FOLDER" or not dest or dest==inbox.get("id"):
                        continue
                    if AuditLog.objects.filter(actor=user,action=INTENT,metadata__account_id=account,metadata__internet_id=msg["internetMessageId"]).exists():
                        continue
                    verified=graph(user,cfg,account,"/me/mailFolders/"+quote(dest,safe=""))
                    if verified.get("id")!=dest or verified.get("displayName")!=row.get("proposed_folder"):
                        continue
                    # Only direct children of a user-created or explicitly selected
                    # folder are eligible; reject system destinations by ID.
                    prohibited=set()
                    for name in ("deleteditems","junkemail","drafts","sentitems","outbox","archive"):
                        prohibited.add(graph(user,cfg,account,"/me/mailFolders/"+name).get("id"))
                    if dest in prohibited:
                        continue
                    candidate=(msg,dest,row)
                    break
                if not candidate:
                    return {"status":"PREVIEW" if preview else "DONE","moved":len(receipts),"items":receipts,"eligible":0,"note":"No further eligible matches in latest 75 messages."}
                msg,dest,row=candidate
                if preview:
                    return {"status":"PREVIEW","moved":0,"eligible":1,
                            "note":"At least one eligible saved-rule match; no mailbox changes."}
                intent=AuditLog.objects.create(actor=user,action=INTENT,metadata={
                    "account_id":account,"internet_id":msg["internetMessageId"],"original_id":msg["id"],
                    "source_folder":inbox["id"],"destination":dest,"subject":row["subject"]})
            except (ValueError,requests.RequestException,KeyError,TypeError):
                return {"status":"BLOCKED","moved":len(receipts),"items":receipts,"reason":"Could not verify mailbox or destination."}
        # Do not retry any uncertain provider write. A later run excludes the intent.
        try:
            if not account_event(user,account):
                raise ValueError("Disconnected.")
            result=requests.post(GRAPH+"/me/messages/"+quote(msg["id"],safe="")+"/move",
                headers={"Authorization":"Bearer "+token},json={"destinationId":dest},timeout=15)
            if result.status_code!=201:
                raise ValueError("Move not confirmed.")
            body=result.json()
            if not body.get("id") or body.get("parentFolderId")!=dest:
                raise ValueError("Incomplete receipt.")
            receipt={"account_id":account,"intent_id":intent.pk,"original_id":msg["id"],
                "moved_id":body["id"],"source_folder":inbox["id"],"destination":dest,"subject":row["subject"],
                "folder":row["proposed_folder"]}
            AuditLog.objects.create(actor=user,action=RECEIPT,metadata=receipt)
            receipts.append({"subject":row["subject"],"folder":row["proposed_folder"]})
        except (ValueError,requests.RequestException,TypeError):
            AuditLog.objects.create(actor=user,action=FAILED,metadata={"account_id":account,"intent_id":intent.pk})
            return {"status":"PARTIAL","moved":len(receipts),"items":receipts,"uncertain":True,"note":"Stopped after an unconfirmed move. Reconcile Outlook before retrying."}
    return {"status":"DONE","moved":len(receipts),"items":receipts,"note":"Five-message founder pilot limit reached."}
