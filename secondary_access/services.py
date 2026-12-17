"""Database-backed gate service. No routes or feature activation in this draft."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.authtoken.models import Token

from user_accounts.step_up_policy import (
    AccessGrant, Attempts, encode_pin, issue_grant, valid_pin, verify_pin,
)
from .models import AccessState


def _supports_locking():
    return connection.features.has_select_for_update


def _eligible(user):
    owner_id = str(getattr(settings, "SECONDARY_ACCESS_OWNER_ID", "") or "")
    pepper = getattr(settings, "SECONDARY_ACCESS_PEPPER", "")
    return (bool(getattr(settings, "SECONDARY_ACCESS_ENABLED", False))
            and bool(owner_id) and str(user.pk) == owner_id
            and user.is_active and user.email_verified
            and isinstance(pepper, str) and len(pepper) >= 32
            and _supports_locking())


def _locked_account(account_id, login_secret):
    if not isinstance(login_secret, str) or not login_secret:
        return None
    user = get_user_model().objects.select_for_update().filter(pk=account_id).first()
    if not user or not _eligible(user):
        return None
    if not Token.objects.filter(user_id=user.pk, key=login_secret).exists():
        return None
    return user


def _clear_grant(state):
    state.login_digest = ""
    state.grant_digest = ""
    state.idle_until = None


def _record_failure(state, now):
    attempts = Attempts(state.failures, state.blocked_until).failed(now)
    state.failures = attempts.failures
    state.blocked_until = attempts.blocked_until
    state.save(update_fields=["failures", "blocked_until"])


@transaction.atomic
def enroll(account_id, login_secret, password, pin):
    """First-time enrollment only, requires current password. No reset path yet."""
    user = _locked_account(account_id, login_secret)
    if user is None:
        return False
    state, _ = AccessState.objects.select_for_update().get_or_create(account=user)
    now = timezone.now()
    if state.pin_hash or Attempts(state.failures, state.blocked_until).blocked(now):
        return False
    if not valid_pin(pin) or not isinstance(password, str) or not user.check_password(password):
        _record_failure(state, now)
        return False
    state.pin_hash = encode_pin(pin, settings.SECONDARY_ACCESS_PEPPER)
    state.failures = 0
    state.blocked_until = None
    _clear_grant(state)
    state.save()
    return True


@transaction.atomic
def unlock(account_id, login_secret, pin):
    user = _locked_account(account_id, login_secret)
    if user is None:
        return None
    state = AccessState.objects.select_for_update().filter(account=user).first()
    now = timezone.now()
    if not state or not state.pin_hash or Attempts(state.failures, state.blocked_until).blocked(now):
        return None
    if not verify_pin(pin, state.pin_hash, settings.SECONDARY_ACCESS_PEPPER):
        _record_failure(state, now)
        return None
    secret, grant = issue_grant(account_id=user.pk, login_secret=login_secret, now=now)
    state.failures = 0
    state.blocked_until = None
    state.login_digest = grant.login_digest
    state.grant_digest = grant.grant_digest
    state.idle_until = grant.idle_until
    state.save()
    return secret


@transaction.atomic
def authorize(account_id, login_secret, presented_grant, *, refresh=False):
    """Refresh only after explicit approved interaction, never polling."""
    user = _locked_account(account_id, login_secret)
    if user is None:
        return False
    state = AccessState.objects.select_for_update().filter(account=user).first()
    if not state or not state.idle_until:
        return False
    grant = AccessGrant(str(user.pk), state.login_digest, state.grant_digest, state.idle_until)
    now = timezone.now()
    args = dict(account_id=user.pk, login_secret=login_secret,
                presented_grant=presented_grant, now=now)
    if not grant.permits(**args):
        return False
    if refresh:
        state.idle_until = grant.refreshed(**args).idle_until
        state.save(update_fields=["idle_until"])
    return True


@transaction.atomic
def revoke(account_id, login_secret):
    user = _locked_account(account_id, login_secret)
    if user is None:
        return False
    state = AccessState.objects.select_for_update().filter(account=user).first()
    if state:
        _clear_grant(state)
        state.save(update_fields=["login_digest", "grant_digest", "idle_until"])
    return True
