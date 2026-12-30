"""Canonical, durable, pre-send address-attempt quota.

Only a separately reviewed, manually provisioned single-scope row and exact
Render runtime can enable the adapter. No auto-create, refund, retry, cleanup
or administrative endpoint exists in this draft.
"""
import hashlib
import hmac
import os
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import connections, transaction

from user_accounts.models.address_search import AddressSearchAttempt, AddressSearchQuotaScope

SCOPE = "geoapify-address-v1"
# Reserve for 25 hours: conservative buffer for bounded dispatch/provider time
# and unknown provider day reset. No automatic refunds or resend.
WINDOW = timedelta(hours=25)
MAX_GLOBAL = 500
MAX_ACCOUNT = 25
MAX_SESSION = 10
MIN_SPACING = timedelta(seconds=3)
MAX_GLOBAL_PER_SECOND = 2
DISPATCH_SECONDS = 5
MAX_APPROVAL = timedelta(days=30)


class LookupUnavailable(Exception):
    pass


class LookupLimit(Exception):
    pass


class LookupReplay(Exception):
    pass


@dataclass(frozen=True, repr=False)
class Runtime:
    service_id: str
    binding: str
    credential: str
    hmac_secret: str


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fingerprint(secret, value):
    return hmac.new(secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def runtime():
    """Secret values never rendered or logged; no request headers are trusted."""
    if (settings.DEBUG or os.getenv("GEOAPIFY_ADDRESS_ACTIVATION") != "approved-v1"
            or os.getenv("RENDER") != "true" or os.getenv("IS_PULL_REQUEST") != "false"
            or os.getenv("RENDER_SERVICE_TYPE") != "web"):
        raise LookupUnavailable()
    actual = os.getenv("RENDER_SERVICE_ID", "")
    approved = os.getenv("GEOAPIFY_CANONICAL_SERVICE_ID", "")
    if not re.fullmatch(r"srv-[a-zA-Z0-9]{8,70}", actual) or actual != approved:
        raise LookupUnavailable()
    binding = os.getenv("GEOAPIFY_DATABASE_BINDING", "")
    credential = os.getenv("GEOAPIFY_API_KEY", "")
    secret = os.getenv("GEOAPIFY_SCOPE_SECRET", "")
    if (not re.fullmatch(r"[a-f0-9]{64}", binding)
            or not re.fullmatch(r"[a-f0-9]{64}", secret)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", credential)
            or binding == secret):
        raise LookupUnavailable()
    if connections["default"].vendor != "postgresql":
        raise LookupUnavailable()
    return Runtime(actual, binding, credential, secret)


def _db_now():
    with connections["default"].cursor() as cur:
        cur.execute("SELECT clock_timestamp()")
        return cur.fetchone()[0]


def _scope(runtime, now, *, locked=False):
    rows = AddressSearchQuotaScope.objects.using("default")
    if locked:
        rows = rows.select_for_update()
    row = rows.filter(pk=SCOPE).first()
    if (not row or not row.enabled or row.canonical_service_id != runtime.service_id
            or not hmac.compare_digest(row.database_binding_hash, _hash(runtime.binding))
            or not hmac.compare_digest(row.credential_hash, _hash(runtime.credential))
            or not hmac.compare_digest(row.scope_secret_hash, _hash(runtime.hmac_secret))
            or row.verified_plan != "FREE" or not row.isolated_account_verified
            or not row.verified_at or not row.approval_expires_at
            or not row.verified_at <= now < row.approval_expires_at <= row.verified_at + MAX_APPROVAL
            or not 1 <= row.max_attempts <= MAX_GLOBAL
            or row.verified_free_daily_credits < 2 * row.max_attempts):
        raise LookupUnavailable()
    return row


def ready():
    try:
        current = runtime()
        _scope(current, _db_now())
        return True
    except Exception:
        # Missing schema, DB, runtime or approval: fail closed, no provider.
        return False


def _auth_digests(request, rt):
    # Existing DRF TokenAuthentication is the only supported authenticated
    # session identity. Never accept a caller-supplied session/user id.
    from rest_framework.authtoken.models import Token
    user = request.user
    token = request.auth
    if (not user.is_authenticated or not user.is_active or not isinstance(token, Token)
            or token.user_id != user.pk or not token.key):
        raise LookupUnavailable()
    account = _fingerprint(rt.hmac_secret, f"account:{user.pk}")
    session = _fingerprint(rt.hmac_secret, f"session:{user.pk}:{token.key}")
    return account, session


@dataclass(frozen=True, repr=False)
class Reservation:
    request_id: UUID
    deadline: float
    runtime: Runtime


def reserve(request, request_id):
    rt = runtime()
    account, session = _auth_digests(request, rt)
    if not isinstance(request_id, UUID):
        raise LookupUnavailable()
    # Durable outermost transaction: commit reservation before any transport.
    # If called inside ATOMIC_REQUESTS or another transaction, fail closed.
    with transaction.atomic(using="default", durable=True):
        # Lock singleton before reading time/counts. A second DB is not
        # authorized by design: binding is checked against preprovisioned row.
        row = AddressSearchQuotaScope.objects.using("default").select_for_update().filter(pk=SCOPE).first()
        if not row:
            raise LookupUnavailable()
        now = _db_now()
        row = _scope(rt, now)
        attempts = AddressSearchAttempt.objects.using("default").filter(scope=row)
        if attempts.filter(request_id=request_id).exists():
            # Never replay even for same account. Generic response avoids
            # disclosing another account's previous request existence/data.
            raise LookupReplay()
        active = attempts.filter(reserved_at__gte=now-WINDOW)
        account_rows = active.filter(account_digest=account)
        session_rows = active.filter(session_digest=session)
        if (active.count() >= row.max_attempts
                or active.filter(reserved_at__gte=now-timedelta(seconds=1)).count() >= MAX_GLOBAL_PER_SECOND
                or account_rows.count() >= MAX_ACCOUNT
                or session_rows.count() >= MAX_SESSION
                or account_rows.filter(reserved_at__gte=now-MIN_SPACING).exists()):
            raise LookupLimit()
        deadline = time.monotonic() + DISPATCH_SECONDS
        AddressSearchAttempt.objects.using("default").create(
            scope=row, request_id=request_id, account_digest=account,
            session_digest=session, reserved_at=now)
    return Reservation(request_id, deadline, rt)
