"""Preflight for directly metered Health provider calls.

Disabled by default during migration. Enabling requires trusted billing periods
and verified per-model upper-bound prices. Unknown costs fail closed.
"""
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from uuid import uuid4

from django.conf import settings
from django.utils import timezone

from .models import CustomerHealthProfile
from .usage_budget import UsageDenied, reserve_usage


def _config(name):
    value = getattr(settings, name, None)
    if isinstance(value, dict):
        return value
    return {}


def _rate(table, model):
    try:
        value = Decimal(str(table[model]))
        if not value.is_finite() or value <= 0:
            raise ValueError()
        return value
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise UsageDenied("Verified provider pricing is unavailable.")


def openai_ceiling(payload):
    model = payload.get("model")
    # Conservative UTF-8 byte bound with configured overhead for framing/schema.
    # Deployment must validate overhead and model tokenizer before enabling.
    overhead = getattr(settings, "HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS", None)
    output = payload.get("max_output_tokens")
    if type(overhead) is not int or overhead < 0 or type(output) is not int or output <= 0:
        raise UsageDenied("Verified token ceiling is unavailable.")
    size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + overhead
    if size > 100_000:
        raise UsageDenied("Coach context is too large.")
    input_rate = _rate(_config("HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN"), model)
    output_rate = _rate(_config("HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN"), model)
    return int((size * input_rate + output * output_rate).to_integral_value(rounding=ROUND_CEILING))


def speech_ceiling(model, text):
    rate = _rate(_config("HEALTH_SPEECH_MICROS_PER_UTF8_BYTE"), model)
    return int((len(text.encode("utf-8")) * rate).to_integral_value(rounding=ROUND_CEILING))


def verified_period(user):
    profile = CustomerHealthProfile.objects.filter(user=user).first()
    data = profile.profile_json if profile and isinstance(profile.profile_json, dict) else {}
    # Reserved health_ai_ keys cannot be written through the profile API.
    # A dedicated verified billing writer is required before this is usable.
    if data.get("health_ai_period_verified") is not True:
        raise UsageDenied("Verified subscription period required.")
    try:
        start = datetime.fromisoformat(data["health_ai_period_start"])
        end = datetime.fromisoformat(data["health_ai_period_end"])
        if not timezone.is_aware(start) or not timezone.is_aware(end):
            raise ValueError()
        if not start <= timezone.now() < end:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise UsageDenied("Verified subscription period required.")
    return start, end


def preflight(user, channel, *, payload=None, model=None, text=None):
    if getattr(settings, "HEALTH_PROVIDER_BUDGET_ENFORCEMENT", False) is not True:
        return None
    start, end = verified_period(user)
    if channel == "ai":
        amount = openai_ceiling(payload)
    elif channel == "speech":
        amount = speech_ceiling(model, text)
    else:
        raise UsageDenied("Unsupported provider channel.")
    reservation, created = reserve_usage(user=user, period_start=start, period_end=end,
        request_id=uuid4(), channel=channel, maximum_micros=amount)
    if not created:
        raise UsageDenied("Duplicate provider reservation.")
    # Retain the full ceiling until verified provider reconciliation is available.
    return reservation
