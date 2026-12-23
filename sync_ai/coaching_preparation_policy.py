"""Pure opt-in preparation suggestion selector.

Caller must fetch only authorized calendar/task records, classify preparation
relevance, and persist delivery claims atomically before any future notification.
No calendar writes, task creation, microphone, scheduling or delivery here.
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CATEGORIES = frozenset({"interview", "presentation", "performance_review", "exam", "important_meeting"})
CADENCES = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
LOOKAHEAD = timedelta(days=3)


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _in_quiet_hours(local, start, end):
    if start == end:
        return True  # Equal endpoints conservatively mean all-day quiet.
    clock = local.time().replace(tzinfo=None)
    if start < end:
        return start <= clock < end
    return clock >= start or clock < end


def select_preparation(*, now, opted_in, timezone_name, quiet_start, quiet_end,
                       cadence, candidates, delivered_keys=(), last_delivered=None):
    """Return at most one preview, only from already-authorized candidates.

    Each candidate must have a stable occurrence key, a supported preparation
    category, start_at (aware datetime), and an active boolean. IDs and titles
    are not inferred from free text. A preview is not a delivery reservation.
    """
    if opted_in is not True:
        return None
    if (not _aware(now) or not isinstance(timezone_name, str)
            or not isinstance(cadence, str) or cadence not in CADENCES
            or not all(isinstance(v, time) and v.tzinfo is None for v in (quiet_start, quiet_end))):
        raise ValueError("Valid time zone, quiet hours and cadence required.")
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("Unknown time zone.") from None
    if _in_quiet_hours(now.astimezone(zone), quiet_start, quiet_end):
        return None
    now = now.astimezone(timezone.utc)
    if last_delivered is not None:
        if not _aware(last_delivered):
            raise ValueError("Invalid delivery history.")
        if now - last_delivered.astimezone(timezone.utc) < CADENCES[cadence]:
            return None
    seen = set(delivered_keys)
    available = []
    for item in candidates:
        if not isinstance(item, dict) or item.get("active") is not True:
            continue
        key, category, starts = item.get("key"), item.get("category"), item.get("start_at")
        if (not isinstance(key, str) or not key.strip() or len(key) > 200
                or not isinstance(category, str) or category not in CATEGORIES or not _aware(starts)):
            continue
        if key in seen:
            continue
        starts = starts.astimezone(timezone.utc)
        if now < starts <= now + LOOKAHEAD:
            available.append((starts, key, category))
    if not available:
        return None
    starts, key, category = min(available)
    return {
        "occurrence_key": key, "category": category,
        "start_at": starts.isoformat(),
        "action": "offer_preparation",
        "requires_user_action": True,
        "calendar_write": False,
        "microphone_activation": False,
    }
