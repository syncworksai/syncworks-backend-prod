"""Single fail-closed policy for founder-only workforce and freelance execution."""
import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

PILOT_EMAIL = "jacoblord7@outlook.com"


def configured_founder_id():
    # Preserve the existing deployed identity pin; never infer from email.
    return str(getattr(settings, "FREELANCE_PILOT_USER_ID", "") or os.getenv("FREELANCE_PILOT_USER_ID", "")).strip()


def founder_authorized(user):
    configured = configured_founder_id()
    return bool(
        configured
        and user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "email_verified", False)
        and str(getattr(user, "pk", "")) == configured
        and (getattr(user, "email", "") or "").strip().lower() == PILOT_EMAIL
    )


def get_verified_founder():
    """Resolve workers/webhooks by immutable ID, not the first matching email."""
    configured = configured_founder_id()
    if not configured:
        return None
    try:
        user = get_user_model().objects.filter(pk=configured).first()
    except (ValueError, TypeError, ValidationError, OverflowError):
        return None
    return user if founder_authorized(user) else None
