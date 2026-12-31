"""Atomic reservations for included SYNCFIT usage.

Only trusted server code may supply billing boundaries and priced reservations.
An uncertain provider outcome must remain reserved until reconciled.
"""
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import CustomerHealthProfile, HealthUsagePeriod, HealthUsageReservation

INCLUDED_MICROS = 2_000_000
CHANNELS = {"ai": "ai_micros", "speech": "speech_micros"}


class UsageDenied(Exception):
    pass


def _amount(value, *, allow_zero=False):
    if type(value) is not int or value < (0 if allow_zero else 1):
        raise UsageDenied("A valid server-priced amount is required.")
    return value


@transaction.atomic
def reserve_usage(*, user, period_start, period_end, request_id, channel, maximum_micros):
    """Return (reservation, created). Never execute provider twice on replay."""
    maximum_micros = _amount(maximum_micros)
    if channel not in CHANNELS or not isinstance(request_id, UUID):
        raise UsageDenied("Invalid usage request.")
    now = timezone.now()
    if not (period_start and period_end and timezone.is_aware(period_start)
            and timezone.is_aware(period_end) and period_start <= now < period_end):
        raise UsageDenied("Verified billing period required.")
    # A stable per-user lock serializes even creation of a new period.
    profile, _ = CustomerHealthProfile.objects.get_or_create(user=user)
    CustomerHealthProfile.objects.select_for_update().get(pk=profile.pk)
    existing = HealthUsageReservation.objects.filter(request_id=request_id).select_related("period").first()
    if existing:
        if (existing.period.user_id != user.pk or existing.channel != channel
                or existing.reserved_micros != maximum_micros
                or existing.period.period_start != period_start or existing.period.period_end != period_end):
            raise UsageDenied("Conflicting request identifier.")
        return existing, False
    if HealthUsagePeriod.objects.filter(user=user, period_start__lt=period_end,
                                        period_end__gt=period_start).exclude(period_start=period_start, period_end=period_end).exists():
        raise UsageDenied("Overlapping billing period.")
    period, _ = HealthUsagePeriod.objects.get_or_create(
        user=user, period_start=period_start, defaults={"period_end": period_end}
    )
    period = HealthUsagePeriod.objects.select_for_update().get(pk=period.pk)
    if period.period_end != period_end:
        raise UsageDenied("Conflicting billing period.")
    if period.ai_micros + period.speech_micros + maximum_micros > INCLUDED_MICROS:
        raise UsageDenied("Included usage exhausted. Manual logging remains free.")
    field = CHANNELS[channel]
    setattr(period, field, getattr(period, field) + maximum_micros)
    period.save(update_fields=[field])
    return HealthUsageReservation.objects.create(period=period, request_id=request_id,
        channel=channel, reserved_micros=maximum_micros), True


@transaction.atomic
def settle_usage(*, user, request_id, actual_micros):
    """Release only verified unused reservation; no refund for unknown costs."""
    actual_micros = _amount(actual_micros, allow_zero=True)
    reservation = HealthUsageReservation.objects.select_for_update().get(
        request_id=request_id, period__user=user)
    if reservation.settled_micros is not None:
        if reservation.settled_micros != actual_micros:
            raise UsageDenied("Conflicting settlement.")
        return reservation
    if actual_micros > reservation.reserved_micros:
        raise UsageDenied("Provider exceeded reservation; reconciliation required.")
    period = HealthUsagePeriod.objects.select_for_update().get(pk=reservation.period_id)
    field = CHANNELS[reservation.channel]
    setattr(period, field, getattr(period, field) - reservation.reserved_micros + actual_micros)
    period.save(update_fields=[field])
    reservation.settled_micros = actual_micros
    reservation.save(update_fields=["settled_micros"])
    return reservation


def usage_status(user):
    """Read the current ledger without granting access or inventing a renewal."""
    now = timezone.now()
    period = HealthUsagePeriod.objects.filter(
        user=user, period_start__lte=now, period_end__gt=now
    ).first()
    if period is None:
        return {
            "status": "period_unverified", "enforcement_active": False,
            "included_micros": INCLUDED_MICROS,
            "ai_micros": None, "speech_micros": None,
            "remaining_micros": None, "usage_percent": None,
            "warning_threshold": None, "period_end": None,
        }
    used = period.ai_micros + period.speech_micros
    percent = min(100, (used * 100) // INCLUDED_MICROS)
    return {
        "status": "ledger_available",
        "enforcement_active": getattr(settings, "HEALTH_PROVIDER_BUDGET_ENFORCEMENT", False) is True,
        "included_micros": INCLUDED_MICROS,
        "ai_micros": period.ai_micros, "speech_micros": period.speech_micros,
        "remaining_micros": max(0, INCLUDED_MICROS - used),
        "usage_percent": percent,
        "warning_threshold": 100 if percent >= 100 else 90 if percent >= 90 else 80 if percent >= 80 else None,
        "period_end": period.period_end.isoformat(),
    }
