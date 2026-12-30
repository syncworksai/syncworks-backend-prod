"""Pure policy helpers for a future secondary access gate.

Not an endpoint or authorization boundary. A database transaction must serialize
attempts and grants; callers must bind a grant to the authenticated account and
current login, revoke on exit, and apply the check to every protected operation.
Never log credentials, presented grants, or request bodies.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
import re

from django.contrib.auth.hashers import check_password, make_password

IDLE_TIMEOUT = timedelta(minutes=2)
ATTEMPT_LIMIT = 5
LOCKOUT_DURATION = timedelta(minutes=15)


def valid_pin(pin):
    return isinstance(pin, str) and re.fullmatch(r"[0-9]{6}", pin) is not None


def _pin_material(pin, pepper):
    if not valid_pin(pin):
        raise ValueError("Invalid credential format")
    if not isinstance(pepper, str) or len(pepper) < 32:
        raise ValueError("Credential protection is not configured")
    # A dedicated server secret is required; never use a client-provided value.
    return pepper + ":" + pin


def encode_pin(pin, pepper):
    return make_password(_pin_material(pin, pepper))


def verify_pin(pin, encoded, pepper):
    try:
        material = _pin_material(pin, pepper)
    except ValueError:
        return False
    return isinstance(encoded, str) and bool(encoded) and check_password(material, encoded)


@dataclass(frozen=True)
class Attempts:
    failures: int = 0
    blocked_until: datetime | None = None

    def blocked(self, now):
        return self.blocked_until is not None and now < self.blocked_until

    def failed(self, now):
        if self.blocked(now):
            return self
        failures = 1 if self.blocked_until is not None else self.failures + 1
        if failures >= ATTEMPT_LIMIT:
            return Attempts(failures, now + LOCKOUT_DURATION)
        return Attempts(failures)


def digest_secret(value):
    if not isinstance(value, str) or not value:
        raise ValueError("Missing secret")
    return sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AccessGrant:
    account_id: str
    login_digest: str
    grant_digest: str
    idle_until: datetime

    def permits(self, *, account_id, login_secret, presented_grant, now):
        if now >= self.idle_until or str(account_id) != self.account_id:
            return False
        try:
            login_digest = digest_secret(login_secret)
            grant_digest = digest_secret(presented_grant)
        except ValueError:
            return False
        return (compare_digest(self.login_digest, login_digest)
                and compare_digest(self.grant_digest, grant_digest))

    def refreshed(self, *, account_id, login_secret, presented_grant, now):
        if not self.permits(account_id=account_id, login_secret=login_secret,
                            presented_grant=presented_grant, now=now):
            return None
        return AccessGrant(self.account_id, self.login_digest,
                           self.grant_digest, now + IDLE_TIMEOUT)


def issue_grant(*, account_id, login_secret, now):
    """Call only after verified secondary authentication in a transaction."""
    if account_id is None or not str(account_id):
        raise ValueError("Missing account")
    secret = token_urlsafe(32)
    return secret, AccessGrant(str(account_id), digest_secret(login_secret),
                               digest_secret(secret), now + IDLE_TIMEOUT)
