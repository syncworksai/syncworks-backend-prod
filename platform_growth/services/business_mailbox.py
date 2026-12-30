"""Dedicated, default-off founder Microsoft business mailbox. No write methods.

No connection to personal/PM inbox, calendar, generic Growth tokens or CRM import.
"""
import base64
import hashlib
import json
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.core import signing
from django.db import transaction
from django.utils import timezone
from platform_growth.models import FounderBusinessMailbox
from sync_ai.founder_access import founder_authorized, get_verified_founder

MAILBOX = "jlord@syncworksapp.com"
CALLBACK = "https://api.syncworksapp.com/api/v1/platform-growth/business-inbox/oauth/callback/"
RETURN = "https://syncworksapp.com/platform?tab=growth_os&business_mail="
GRAPH = "https://graph.microsoft.com/v1.0"
SALT = "founder-business-mailbox-v1"
SCOPES = "offline_access User.Read Mail.Read"
REQUIRED = {"user.read", "mail.read"}
ALLOWED = REQUIRED | {"offline_access", "openid", "profile", "email"}
TTL = timedelta(minutes=10)


class MailboxError(Exception):
    pass


class IdentityMismatch(MailboxError):
    pass


@dataclass(frozen=True, repr=False)
class Config:
    client: str
    secret: str
    tenant: str
    object_id: str
    cipher: Fernet

    @property
    def authority(self):
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0"


def _uuid(value):
    return str(uuid.UUID(value.strip()))


def configured():
    if os.getenv("SYNCWORKS_BUSINESS_MS_ENABLED", "").strip().lower() != "true":
        return None
    try:
        client = _uuid(os.environ["SYNCWORKS_BUSINESS_MS_CLIENT_ID"])
        tenant = _uuid(os.environ["SYNCWORKS_BUSINESS_MS_TENANT_ID"])
        object_id = _uuid(os.environ["SYNCWORKS_BUSINESS_MS_OBJECT_ID"])
        secret = os.environ["SYNCWORKS_BUSINESS_MS_CLIENT_SECRET"].strip()
        key = os.environ["SYNCWORKS_BUSINESS_MS_TOKEN_KEY"].strip()
        if not secret or client in {
            os.getenv("SYNC_ASSIST_MS_CLIENT_ID","").strip().lower(),
            os.getenv("MICROSOFT_CALENDAR_CLIENT_ID","").strip().lower(),
        } or key in {
            os.getenv("SYNC_ASSIST_MS_TOKEN_KEY","").strip(),
            os.getenv("CALENDAR_TOKEN_ENCRYPTION_KEY","").strip(),
        }:
            return None
        return Config(client,secret,tenant,object_id,Fernet(key.encode("ascii")))
    except (KeyError,ValueError,TypeError,UnicodeError):
        return None


def _encrypt(cfg, payload):
    return cfg.cipher.encrypt(json.dumps(payload).encode()).decode("ascii")


def _decrypt(cfg, value):
    try:
        return json.loads(cfg.cipher.decrypt(value.encode("ascii")).decode())
    except (InvalidToken,ValueError,TypeError,UnicodeError,AttributeError):
        raise MailboxError("Saved authorization unavailable. Reconnect.")


def _locked(owner):
    # The immutable founder pin is independently checked on every route.
    # Lock founder first to serialize read/start/callback/disconnect, including initial create.
    founder=get_verified_founder()
    if not founder or founder.pk!=owner.pk or not founder_authorized(owner):
        raise MailboxError("Founder access unavailable.")
    from django.contrib.auth import get_user_model
    pinned=get_user_model().objects.select_for_update().get(pk=owner.pk)
    if not founder_authorized(pinned):
        raise MailboxError("Founder access unavailable.")
    return FounderBusinessMailbox.objects.select_for_update().get_or_create(owner=owner)[0]


def _clear_pending(row):
    row.pending_verifier=""
    row.pending_until=None


def _clear(row):
    _clear_pending(row)
    row.revision=uuid.uuid4()
    row.encrypted_credentials=""
    row.verified_at=None
    row.save(update_fields=["revision","pending_verifier","pending_until","encrypted_credentials","verified_at","updated_at"])


def start(owner,cfg):
    nonce=secrets.token_urlsafe(48)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(nonce.encode("ascii")).digest()).rstrip(b"=").decode()
    with transaction.atomic():
        row=_locked(owner)
        row.revision=uuid.uuid4()
        row.pending_verifier=_encrypt(cfg,{"verifier":nonce})
        row.pending_until=timezone.now()+TTL
        row.save(update_fields=["revision","pending_verifier","pending_until","updated_at"])
        state=signing.dumps({"owner":owner.pk,"revision":str(row.revision)},salt=SALT)
    return cfg.authority+"/authorize?"+urlencode({
        "client_id":cfg.client,"response_type":"code","redirect_uri":CALLBACK,
        "response_mode":"form_post","scope":SCOPES,"state":state,
        "code_challenge":challenge,"code_challenge_method":"S256","prompt":"select_account",
        "login_hint":MAILBOX,
    })


def _token_response(cfg, data, old=None):
    try:
        r=requests.post(cfg.authority+"/token",data={
            "client_id":cfg.client,"client_secret":cfg.secret,"scope":SCOPES,**data,
        },timeout=15,allow_redirects=False)
        if r.status_code!=200:
            raise MailboxError("Microsoft authorization unavailable.")
        body=r.json()
        scopes=set(str(body.get("scope","")).lower().split())
        access=body.get("access_token")
        refresh=body.get("refresh_token") or (old or {}).get("refresh")
        expiry=int(body.get("expires_in",0))
        if (not REQUIRED.issubset(scopes) or not scopes.issubset(ALLOWED)
                or str(body.get("token_type","")).lower()!="bearer"
                or not isinstance(access,str) or not access or len(access)>32768
                or not isinstance(refresh,str) or not refresh or len(refresh)>32768
                or not 120<=expiry<=86400):
            raise MailboxError("Expected read-only Microsoft permissions unavailable.")
        return {"access":access,"refresh":refresh,"expires_at":timezone.now().timestamp()+expiry,
                "scopes":sorted(scopes),"tenant":cfg.tenant,"client":cfg.client,"object_id":cfg.object_id,"mailbox":MAILBOX}
    except (requests.RequestException,ValueError,TypeError,AttributeError):
        raise MailboxError("Microsoft authorization unavailable.")


def _get(access,path,params):
    try:
        r=requests.get(GRAPH+path,headers={"Authorization":"Bearer "+access,"Accept":"application/json"},
                      params=params,timeout=15,allow_redirects=False)
        if r.status_code!=200:
            raise MailboxError("Microsoft mailbox read unavailable.")
        body=r.json()
        if not isinstance(body,dict):
            raise MailboxError("Microsoft mailbox response unavailable.")
        return body
    except (requests.RequestException,ValueError,TypeError,AttributeError):
        raise MailboxError("Microsoft mailbox read unavailable.")


def _verify_identity(cfg,value):
    if (value.get("tenant"),value.get("client"),value.get("object_id"),value.get("mailbox"))!=(cfg.tenant,cfg.client,cfg.object_id,MAILBOX):
        raise IdentityMismatch("Business mailbox identity mismatch.")
    profile=_get(value["access"],"/me",{"$select":"id,mail,userPrincipalName"})
    # Require BOTH immutable directory object and exact primary mailbox. No fallback
    # to UPN, alias, display name, sign-in hint, personal account or shared mailbox.
    if str(profile.get("id","")).lower()!=cfg.object_id or str(profile.get("mail","")).strip().lower()!=MAILBOX:
        raise IdentityMismatch("Business mailbox identity mismatch.")


def callback(cfg,state,code,error=False):
    if len(state)>8000 or len(code)>8192:
        return False
    try:
        payload=signing.loads(state,salt=SALT,max_age=TTL.total_seconds())
        owner=get_verified_founder()
        if not owner or str(payload.get("owner"))!=str(owner.pk):
            return False
        revision=str(uuid.UUID(payload["revision"]))
        with transaction.atomic():
            row=_locked(owner)
            if (str(row.revision)!=revision or not row.pending_verifier
                    or not row.pending_until or row.pending_until<=timezone.now()):
                return False
            verifier=_decrypt(cfg,row.pending_verifier)["verifier"]
            _clear_pending(row)
            row.save(update_fields=["pending_verifier","pending_until","updated_at"])
        if error or not code:
            return False
        value=_token_response(cfg,{"grant_type":"authorization_code","code":code,"redirect_uri":CALLBACK,"code_verifier":verifier})
        _verify_identity(cfg,value)
        with transaction.atomic():
            row=_locked(owner)
            # If founder disconnected or started a different flow during exchange,
            # discard the just-received credentials without persisting.
            if str(row.revision)!=revision or row.pending_verifier:
                return False
            row.encrypted_credentials=_encrypt(cfg,value)
            row.verified_at=timezone.now()
            row.save(update_fields=["encrypted_credentials","verified_at","updated_at"])
        return True
    except (signing.BadSignature,MailboxError,KeyError,ValueError,TypeError,AttributeError):
        return False


def status(owner,cfg):
    row=FounderBusinessMailbox.objects.filter(owner=owner).first() if cfg else None
    if not row or not row.encrypted_credentials:
        return {"configured":bool(cfg),"saved_authorization":False,"mailbox":MAILBOX,"read_only":True}
    try:
        value=_decrypt(cfg,row.encrypted_credentials)
        valid=(value.get("tenant"),value.get("client"),value.get("object_id"),value.get("mailbox"))==(cfg.tenant,cfg.client,cfg.object_id,MAILBOX)
        return {"configured":True,"saved_authorization":bool(valid),"verified_at":row.verified_at if valid else None,"mailbox":MAILBOX,"read_only":True}
    except MailboxError:
        return {"configured":True,"saved_authorization":False,"mailbox":MAILBOX,"read_only":True}


def disconnect(owner):
    with transaction.atomic():
        row=_locked(owner)
        _clear(row)


def recent(owner,cfg):
    # Hold the per-founder lock over refresh, identity pin and one bounded GET.
    # Disconnect cannot race a refresh to restore deleted tokens.
    failure=False
    with transaction.atomic():
        row=_locked(owner)
        if not row.encrypted_credentials:
            raise MailboxError("Business mailbox is not connected.")
        try:
            value=_decrypt(cfg,row.encrypted_credentials)
            if (value.get("tenant"),value.get("client"),value.get("object_id"),value.get("mailbox"))!=(cfg.tenant,cfg.client,cfg.object_id,MAILBOX):
                raise IdentityMismatch("Business mailbox identity mismatch.")
            scopes=set(value.get("scopes",[]))
            if not REQUIRED.issubset(scopes) or not scopes.issubset(ALLOWED):
                raise IdentityMismatch("Saved authorization is not read-only.")
            if float(value.get("expires_at",0))<=timezone.now().timestamp()+90:
                value=_token_response(cfg,{"grant_type":"refresh_token","refresh_token":value["refresh"]},old=value)
            _verify_identity(cfg,value)
            body=_get(value["access"],"/me/mailFolders/inbox/messages",{
                "$top":"10","$select":"subject,from,receivedDateTime,isRead","$orderby":"receivedDateTime desc",
            })
            # Never follow arbitrary links, load message bodies or attachments, or cache contents.
            data=[]
            items=body.get("value")
            if not isinstance(items,list):
                raise MailboxError("Business mailbox preview unavailable.")
            for item in items[:10]:
                if not isinstance(item,dict):
                    continue
                sender=item.get("from") or {}
                sender=sender.get("emailAddress") if isinstance(sender,dict) else {}
                sender=sender if isinstance(sender,dict) else {}
                data.append({"subject":str(item.get("subject") or "")[:250],
                             "sender":str(sender.get("address") or "")[:254],
                             "received_at":str(item.get("receivedDateTime") or "")[:40],
                             "is_read":item.get("isRead") is True})
            row.encrypted_credentials=_encrypt(cfg,value)
            row.verified_at=timezone.now()
            row.save(update_fields=["encrypted_credentials","verified_at","updated_at"])
        except IdentityMismatch:
            _clear(row)
            failure=True
        except (ValueError,TypeError,KeyError,AttributeError):
            raise MailboxError("Business mailbox preview unavailable.")
    if failure:
        raise MailboxError("Business mailbox identity mismatch. Local authorization cleared.")
    return data
