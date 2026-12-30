"""Founder-only, sealed Growth publishing. Default OFF; no legacy job can publish."""
import hashlib
import json
import os
import re
import uuid
from datetime import datetime,timedelta,timezone as utc_timezone,date
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
from cryptography.fernet import Fernet,InvalidToken
from django.conf import settings
from django.db import transaction,IntegrityError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.contrib.auth import get_user_model
from sync_ai.founder_access import founder_authorized,get_verified_founder
from platform_growth.models import (FounderPublishBatch,FounderPublishEntry,GrowthChannelConnection,GrowthOAuthToken,
    GrowthContentDraft,GrowthContentQueueItem,GrowthScheduledPostJob)

CENTRAL=ZoneInfo("America/Chicago")
FIRST_AUTOMATED=date(2027,1,6)  # Pilot dates through Jan 5 already scheduled outside SyncWorks.
SUPPORTED={"v24.0","v25.0","v26.0"}
HASH=re.compile(r"^[0-9a-f]{64}$")
ID=re.compile(r"^[0-9]{1,64}$")
RECEIPT=re.compile(r"^[A-Za-z0-9_.:/-]{1,180}$")
MAX_ROWS=14


class PublishGateError(Exception):
    pass


def enabled():
    return os.getenv("GROWTH_FOUNDER_PUBLISH_ENABLED","").lower()=="true"


def _pins():
    page=os.getenv("GROWTH_FOUNDER_PAGE_ID","").strip()
    ig=os.getenv("GROWTH_FOUNDER_IG_ID","").strip()
    if not ID.fullmatch(page) or not ID.fullmatch(ig):
        raise PublishGateError("Exact founder publishing account pins unavailable.")
    return page,ig


def _owner(owner):
    founder=get_verified_founder()
    if not founder or not founder_authorized(owner) or founder.pk!=owner.pk:
        raise PublishGateError("Verified founder required.")
    return founder


def _lock_owner(owner):
    founder=_owner(owner)
    locked=get_user_model().objects.select_for_update().get(pk=founder.pk)
    if not founder_authorized(locked):
        raise PublishGateError("Verified founder required.")
    return locked


def _hash(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


def _asset_origin():
    raw=os.getenv("GROWTH_FOUNDER_ASSET_ORIGIN","").rstrip("/")
    parts=urlparse(raw)
    if parts.scheme!="https" or not parts.netloc or parts.username or parts.password or parts.path or parts.query or parts.fragment:
        raise PublishGateError("Approved durable marketing asset origin unavailable.")
    return raw


def _asset_url_valid(url,digest):
    return url==_asset_origin()+"/sha256/"+digest+".jpg"


def _row_snapshot(row):
    return {"platform":row.platform,"page_id":row.page_id,"account_id":row.account_id,
            "run_at":row.run_at.astimezone(utc_timezone.utc).isoformat(),"caption":row.caption,
            "asset_url":row.asset_url,"asset_sha256":row.asset_sha256,"manual":row.manual,
            "manual_receipt":row.manual_receipt,"ai_generated":row.ai_generated,"slot_key":row.slot_key}


def _manifest(batch):
    return _hash([_row_snapshot(row) for row in batch.entries.order_by("id")])


def normalize(rows,*,simulation=False):
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_ROWS:
        raise PublishGateError("Review one to fourteen channel rows.")
    page,ig=("SIMULATED_PAGE","SIMULATED_IG") if simulation else _pins()
    result=[];slots=set()
    for raw in rows:
        if not isinstance(raw,dict) or set(raw)-{"platform","scheduled_at","caption","asset_url","asset_sha256","manual","manual_receipt","ai_generated"}:
            raise PublishGateError("Unsupported row fields.")
        target=raw.get("platform")
        if target not in ("facebook","instagram"):
            raise PublishGateError("Only Facebook and Instagram single-image posts are supported.")
        manual=raw.get("manual",False)
        ai=raw.get("ai_generated",False)
        if type(manual) is not bool or type(ai) is not bool:
            raise PublishGateError("Explicit boolean row choices required.")
        try:
            stamp=parse_datetime(str(raw.get("scheduled_at","")))
        except (ValueError,TypeError):
            raise PublishGateError("Invalid schedule date.")
        if not stamp or timezone.is_naive(stamp) or stamp.second or stamp.microsecond or stamp.utcoffset()!=stamp.astimezone(CENTRAL).utcoffset():
            raise PublishGateError("Provide a minute-specific Central-time date with its offset.")
        if not manual and (stamp.astimezone(CENTRAL).date()<FIRST_AUTOMATED or stamp<=timezone.now()):
            raise PublishGateError("Automated rows must be future dates from Jan 6 onward; earlier dates are manually scheduled.")
        caption=raw.get("caption")
        if not isinstance(caption,str) or len(caption)>2200 or not caption.strip():
            raise PublishGateError("A reviewed caption is required (maximum 2200 characters).")
        asset_hash=raw.get("asset_sha256","");asset_url=raw.get("asset_url","")
        if not isinstance(asset_hash,str) or not HASH.fullmatch(asset_hash) or not isinstance(asset_url,str) or len(asset_url)>500:
            raise PublishGateError("A JPEG asset SHA-256 is required.")
        if not simulation and not manual and not _asset_url_valid(asset_url,asset_hash):
            raise PublishGateError("Only reviewed immutable marketing assets on approved storage may publish.")
        receipt=raw.get("manual_receipt","")
        if not isinstance(receipt,str) or (receipt and not RECEIPT.fullmatch(receipt)) or (manual and not receipt):
            raise PublishGateError("An external/manual receipt reference is required for a manual row.")
        if receipt and not manual:
            raise PublishGateError("Receipt is only for a manual row.")
        acct=page if target=="facebook" else ig
        slot=_hash([target,acct,stamp.astimezone(utc_timezone.utc).isoformat()])
        if slot in slots:
            raise PublishGateError("Duplicate account and scheduled minute in batch.")
        slots.add(slot)
        result.append({"platform":target,"page_id":page,"account_id":acct,"run_at":stamp.astimezone(utc_timezone.utc).isoformat(),
                       "caption":caption,"asset_sha256":asset_hash,"asset_url":asset_url,"manual":manual,"manual_receipt":receipt,
                       "ai_generated":ai,"slot_key":slot})
    return result


def _connection(owner):
    page,ig=_pins()
    conn=GrowthChannelConnection.objects.filter(created_by=owner,provider="META",external_account_id=page,status="CONNECTED").first()
    if not conn:
        raise PublishGateError("Founder Page connection not confirmed.")
    meta=conn.metadata or {};selected=meta.get("selected_account") or {}
    actual_ig=(selected.get("instagram_business_account") or {}).get("id")
    if meta.get("account_kind")!="facebook_page" or str(selected.get("id"))!=page or str(actual_ig)!=ig:
        raise PublishGateError("Exact connected Page and Instagram identity not confirmed.")
    return conn


def preview(owner,rows,*,simulation=True):
    _owner(owner)
    data=normalize(rows,simulation=simulation)
    digest=_hash(data)
    if simulation:
        return {"simulation":True,"manifest_hash":digest,"rows":data,"persisted":False}
    if not enabled():
        raise PublishGateError("Founder publishing is disabled.")
    try:
        with transaction.atomic():
            owner=_lock_owner(owner);conn=_connection(owner)
            batch=FounderPublishBatch.objects.create(owner=owner,manifest_hash=digest)
            for row in data:
                FounderPublishEntry.objects.create(batch=batch,connection=conn,**{**row,"run_at":parse_datetime(row["run_at"])})
        return {"simulation":False,"manifest_hash":digest,"batch_id":batch.id,"rows":data,"persisted":True}
    except IntegrityError:
        raise PublishGateError("An existing draft, manual receipt or publishing attempt holds this account and time.")


def approve(owner,batch_id,digest,*,confirmed=False,external_reviewed=False):
    if not enabled() or confirmed is not True or external_reviewed is not True:
        raise PublishGateError("Publishing disabled or exact batch and external calendar not confirmed.")
    with transaction.atomic():
        owner=_lock_owner(owner);batch=FounderPublishBatch.objects.select_for_update().filter(pk=batch_id,owner=owner).first()
        if not batch or batch.status!="DRAFT" or digest!=batch.manifest_hash or _manifest(batch)!=digest:
            raise PublishGateError("Batch changed or already handled. Review again.")
        conn=_connection(owner)
        rows=list(batch.entries.select_for_update().order_by("id"))
        for row in rows:
            if row.connection_id!=conn.pk or (not row.manual and row.run_at<=timezone.now()):
                raise PublishGateError("Account or schedule changed. Review a new batch.")
            if row.manual:
                row.status="MANUAL_REPORTED";row.save(update_fields=["status","updated_at"]);continue
            draft=GrowthContentDraft.objects.create(title="Founder approved social post",body=row.caption,media_urls=[row.asset_url],
                status="APPROVED",source="FOUNDER_BATCH",created_by=owner,metadata={"sealed_batch":batch.id})
            item=GrowthContentQueueItem.objects.create(draft=draft,channel_connection=conn,status="SCHEDULED",scheduled_for=row.run_at,
                created_by=owner,metadata={"target_platform":row.platform,"media_url":row.asset_url,"sealed_batch":batch.id})
            job=GrowthScheduledPostJob.objects.create(queue_item=item,run_at=row.run_at,status="PENDING",created_by=owner)
            row.job=job;row.status="PENDING";row.save(update_fields=["job","status","updated_at"])
        batch.status="APPROVED";batch.approved_at=timezone.now();batch.external_schedule_reviewed=True
        batch.save(update_fields=["status","approved_at","external_schedule_reviewed","updated_at"])
        return {"approved":True,"batch_id":batch.id,"queued":sum(not r.manual for r in rows),"manual":sum(r.manual for r in rows)}


def revoke(owner,batch_id):
    with transaction.atomic():
        owner=_lock_owner(owner);batch=FounderPublishBatch.objects.select_for_update().filter(pk=batch_id,owner=owner).first()
        if not batch or batch.status not in ("APPROVED","DRAFT"):
            raise PublishGateError("Batch unavailable.")
        rows=list(batch.entries.select_for_update())
        preserved=0
        canceled=0
        for row in rows:
            if row.status in ("CLAIMED","UNKNOWN","PUBLISHED","EXTERNAL_REPORTED","MANUAL_REPORTED") or row.attempt_id:
                preserved+=1
                continue
            canceled+=1
            row.status="CANCELED";row.save(update_fields=["status","updated_at"])
            if row.job_id:
                GrowthScheduledPostJob.objects.filter(pk=row.job_id).update(status="CANCELED")
                GrowthContentQueueItem.objects.filter(pk=row.job.queue_item_id).update(status="CANCELED")
        batch.status="CANCELED";batch.save(update_fields=["status","updated_at"])
    return {"revoked":True,"canceled_unattempted":canceled,"preserved_attempted_or_manual":preserved,"manual_external_unchanged":True}


def reconcile(owner,entry_id,receipt):
    if not isinstance(receipt,str) or not RECEIPT.fullmatch(receipt):
        raise PublishGateError("Exact manually verified external receipt required.")
    with transaction.atomic():
        owner=_lock_owner(owner)
        row=FounderPublishEntry.objects.select_for_update().filter(pk=entry_id,batch__owner=owner,status__in=("CLAIMED","UNKNOWN")).first()
        if not row:
            raise PublishGateError("No uncertain attempt to reconcile.")
        # Never falsely certify a provider result or re-enable a retry.
        row.status="EXTERNAL_REPORTED";row.reconciliation_receipt=receipt
        row.save(update_fields=["status","reconciliation_receipt","updated_at"])
    return {"reconciled":True,"provider_verified":False,"retry_enabled":False}


def _check(row,now):
    founder=_owner(row.batch.owner)
    if not enabled() or row.batch.status!="APPROVED" or not row.batch.approved_at or not row.batch.external_schedule_reviewed or _manifest(row.batch)!=row.batch.manifest_hash:
        raise PublishGateError("Batch permission or immutable manifest changed.")
    conn=_connection(founder)
    page,ig=_pins()
    if row.manual or row.connection_id!=conn.id or row.page_id!=page or row.account_id!=(page if row.platform=="facebook" else ig):
        raise PublishGateError("Account pin changed.")
    job=row.job
    if not job or row.run_at>now or job.run_at!=row.run_at or job.created_by_id!=founder.pk or job.queue_item.created_by_id!=founder.pk:
        raise PublishGateError("Schedule or ownership changed.")
    item=job.queue_item;draft=item.draft
    if (item.status!="SCHEDULED" or item.channel_connection_id!=conn.id or item.scheduled_for!=row.run_at or draft.created_by_id!=founder.pk
            or draft.source!="FOUNDER_BATCH" or draft.status!="APPROVED" or draft.body!=row.caption or draft.media_urls!=[row.asset_url]
            or (item.metadata or {}).get("target_platform")!=row.platform or (item.metadata or {}).get("media_url")!=row.asset_url
            or (item.metadata or {}).get("no_external_post") or (draft.metadata or {}).get("no_external_post")):
        raise PublishGateError("Queue or approved caption/asset changed.")
    return conn


def _grant(conn,row,now):
    # Legacy plaintext tokens are never accepted. A separate, future reviewed
    # provider verification must populate these server-only fields; this PR does not.
    version=str(getattr(settings,"META_GRAPH_API_VERSION",""))
    if version not in SUPPORTED:
        raise PublishGateError("Explicit supported Meta Graph version required.")
    token=conn.oauth_tokens.filter(provider="META",is_active=True,created_by_id=row.batch.owner_id).order_by("-created_at").first()
    if not token or not token.encrypted_publishing_token or not token.expires_at or token.expires_at<=now+timedelta(minutes=5):
        raise PublishGateError("Verified encrypted publishing grant unavailable.")
    grant=token.publishing_grant or {}
    required={"pages_show_list","pages_read_engagement","pages_manage_posts"}
    if row.platform=="instagram":
        required|={"instagram_basic","instagram_content_publish"}
    verified=parse_datetime(str(grant.get("verified_at","")))
    app_id=str(getattr(settings,"META_APP_ID","")).strip()
    if (not app_id or grant.get("app_id")!=app_id or grant.get("page_id")!=row.page_id
            or grant.get("instagram_id")!=_pins()[1] or not required.issubset(set(grant.get("granted_scopes",[])))
            or "CREATE_CONTENT" not in grant.get("page_tasks",[]) or not verified or timezone.is_naive(verified)
            or not now-timedelta(hours=24)<=verified<=now):
        raise PublishGateError("Actual granted Meta scopes/identity/tasks must be freshly verified.")
    try:
        access=Fernet(os.environ["GROWTH_FOUNDER_PUBLISH_KEY"].encode()).decrypt(token.encrypted_publishing_token.encode()).decode()
        if not access:
            raise ValueError()
    except (KeyError,ValueError,InvalidToken,UnicodeError,TypeError):
        raise PublishGateError("Encrypted publishing grant unavailable.")
    return version,access


def _held(row,reason):
    row.status="HELD";row.last_error=reason[:180];row.save(update_fields=["status","last_error","updated_at"])
    if row.job_id:
        GrowthScheduledPostJob.objects.filter(pk=row.job_id).update(status="PAUSED",last_error=reason[:180])


def prepare_due(*,limit=50,now=None):
    counts={"ready":0,"skipped":0}
    if not enabled():
        return counts
    now=now or timezone.now()
    ids=list(FounderPublishEntry.objects.filter(status="PENDING",run_at__lte=now).order_by("run_at","id").values_list("id",flat=True)[:limit])
    for pk in ids:
        with transaction.atomic():
            hint=FounderPublishEntry.objects.get(pk=pk)
            FounderPublishBatch.objects.select_for_update().get(pk=hint.batch_id)
            row=FounderPublishEntry.objects.select_for_update().get(pk=pk)
            if row.status!="PENDING":
                counts["skipped"]+=1;continue
            try:
                _check(row,now)
                if row.job.status!="PENDING":raise PublishGateError("Job state changed.")
            except PublishGateError as exc:
                _held(row,str(exc));counts["skipped"]+=1;continue
            row.status="READY";row.save(update_fields=["status","updated_at"])
            row.job.status="READY";row.job.save(update_fields=["status","updated_at"])
            counts["ready"]+=1
    return counts


def publish_due(*,limit=25,now=None):
    counts={"published":0,"failed":0,"skipped":0}
    if not enabled():
        return counts
    now=now or timezone.now()
    ids=list(FounderPublishEntry.objects.filter(status="READY",run_at__lte=now).order_by("run_at","id").values_list("id",flat=True)[:limit])
    for pk in ids:
        with transaction.atomic():
            # Lock batch before row, same order as revoke/approve. Claim is durable
            # BEFORE any network call; crash leaves CLAIMED, never retry automatically.
            hint=FounderPublishEntry.objects.get(pk=pk)
            FounderPublishBatch.objects.select_for_update().get(pk=hint.batch_id)
            row=FounderPublishEntry.objects.select_for_update().select_related("batch","job").get(pk=pk)
            if row.status!="READY" or row.attempt_id or row.run_at>now:
                counts["skipped"]+=1;continue
            try:
                conn=_check(row,now)
                if row.job.status!="READY":raise PublishGateError("Job state changed.")
                version,access=_grant(conn,row,now)
            except PublishGateError as exc:
                _held(row,str(exc));counts["failed"]+=1;continue
            row.status="CLAIMED";row.attempt_id=uuid.uuid4();row.attempted_at=now
            row.save(update_fields=["status","attempt_id","attempted_at","updated_at"])
            GrowthScheduledPostJob.objects.filter(pk=row.job_id).update(status="PAUSED",attempts=1,last_attempt_at=now)
            attempt=row.attempt_id
        # All exceptions, even uncertain responses after Meta accepted the action,
        # are held for review. No retries or second container creation.
        try:
            from platform_growth.services.founder_social_adapter import dispatch
            result=dispatch(row,version,access)
            if not result or not isinstance(result,str) or len(result)>180:
                raise PublishGateError("Provider receipt missing.")
        except Exception:
            FounderPublishEntry.objects.filter(pk=pk,attempt_id=attempt,status="CLAIMED").update(status="UNKNOWN",last_error="Provider outcome not confirmed. Reconcile manually; never retry automatically.")
            counts["failed"]+=1;continue
        with transaction.atomic():
            row=FounderPublishEntry.objects.select_for_update().get(pk=pk)
            if row.attempt_id!=attempt or row.status!="CLAIMED":
                counts["skipped"]+=1;continue
            row.status="PUBLISHED";row.external_id=result;row.save(update_fields=["status","external_id","updated_at"])
            job=row.job;job.status="COMPLETED";job.metadata={"external_post_id":result,"target_platform":row.platform,"publish_status":"COMPLETED"}
            job.save(update_fields=["status","metadata","updated_at"])
            item=job.queue_item;item.status="POSTED";item.posted_at=timezone.now()
            item.metadata={**(item.metadata or {}),"external_post_id":result,"target_platform":row.platform,"provider":"META" if row.platform=="facebook" else "INSTAGRAM"}
            item.save(update_fields=["status","posted_at","metadata","updated_at"])
            counts["published"]+=1
    return counts
