"""Bounded, approved single-image Meta adapter. Never called by legacy queue.

All provider outcomes are treated as uncertain unless a valid receipt is returned.
No network calls are made by tests; live use requires separately verified grants.
"""
import hashlib
import re
from django.utils import timezone
import requests
from platform_growth.models import FounderPublishEntry
from platform_growth.services import founder_publishing as publishing

MAX=8*1024*1024


def _asset(row):
    if not publishing._asset_url_valid(row.asset_url,row.asset_sha256):
        raise publishing.PublishGateError("Asset origin or hash changed.")
    digest=hashlib.sha256()
    with requests.get(row.asset_url,timeout=10,allow_redirects=False,stream=True) as r:
        if r.status_code!=200 or str(r.headers.get("Content-Type","")).split(";")[0].lower()!="image/jpeg":
            raise publishing.PublishGateError("Approved JPEG unavailable.")
        total=0
        for chunk in r.iter_content(chunk_size=65536):
            total+=len(chunk)
            if total>MAX:raise publishing.PublishGateError("Approved JPEG too large.")
            digest.update(chunk)
    if digest.hexdigest()!=row.asset_sha256:
        raise publishing.PublishGateError("Asset checksum changed.")


def _request(method,path,access,version,*,data=None,params=None):
    response=requests.request(method,f"https://graph.facebook.com/{version}/{path}",
        headers={"Authorization":"Bearer "+access,"Accept":"application/json"},data=data,params=params,
        timeout=15,allow_redirects=False)
    if response.status_code!=200:
        raise publishing.PublishGateError("Provider receipt not confirmed.")
    payload=response.json()
    if not isinstance(payload,dict) or payload.get("error"):
        raise publishing.PublishGateError("Provider receipt not confirmed.")
    return payload


def _receipt(payload):
    value=payload.get("post_id") or payload.get("id")
    if not isinstance(value,str) or not re.fullmatch(r"[0-9_]{1,180}",value):
        raise publishing.PublishGateError("Provider receipt not confirmed.")
    return value


def dispatch(row,version,access):
    if not publishing.enabled() or version not in publishing.SUPPORTED or row.status!="CLAIMED" or not row.attempt_id:
        raise publishing.PublishGateError("Publishing not authorized.")
    _asset(row)
    # Recheck persisted claim and revocation/permission immediately before outbound.
    current=FounderPublishEntry.objects.select_related("batch").get(pk=row.pk)
    if (not publishing.enabled() or current.status!="CLAIMED" or current.attempt_id!=row.attempt_id
            or current.batch.status!="APPROVED" or publishing._manifest(current.batch)!=current.batch.manifest_hash):
        raise publishing.PublishGateError("Publishing permission changed.")
    conn=publishing._check(current,timezone.now())
    version,access=publishing._grant(conn,current,timezone.now())
    if row.platform=="facebook":
        return _receipt(_request("POST",row.page_id+"/photos",access,version,data={"url":row.asset_url,"caption":row.caption,"published":"true"}))
    if row.platform!="instagram":
        raise publishing.PublishGateError("Unsupported target.")
    container=_receipt(_request("POST",row.account_id+"/media",access,version,
         data={"image_url":row.asset_url,"caption":row.caption,"is_ai_generated":"true" if row.ai_generated else "false"}))
    # Persist container before second provider write. A crash/timeout thereafter is held.
    if not FounderPublishEntry.objects.filter(pk=row.pk,attempt_id=row.attempt_id,status="CLAIMED").update(container_id=container):
        raise publishing.PublishGateError("Claim no longer current.")
    state=_request("GET",container,access,version,params={"fields":"status_code"})
    if state.get("status_code")!="FINISHED":
        raise publishing.PublishGateError("Container not confirmed ready; review rather than create another.")
    if not publishing.enabled() or not FounderPublishEntry.objects.filter(pk=row.pk,attempt_id=row.attempt_id,status="CLAIMED",batch__status="APPROVED").exists():
        raise publishing.PublishGateError("Publishing permission changed.")
    current=FounderPublishEntry.objects.select_related("batch").get(pk=row.pk)
    conn=publishing._check(current,timezone.now());version,access=publishing._grant(conn,current,timezone.now())
    return _receipt(_request("POST",row.account_id+"/media_publish",access,version,data={"creation_id":container}))
