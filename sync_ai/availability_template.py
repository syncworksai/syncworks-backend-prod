"""Validated local weekly availability templates; no persistence or external calls."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

MODES = frozenset({"focus", "intermittent", "mixed", "protected"})
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def validate_template(template):
    if not isinstance(template, dict) or set(template) != set(DAYS):
        raise ValueError("Provide all seven days independently")
    result = {}
    for day in DAYS:
        rows = template[day]
        if not isinstance(rows, list) or len(rows) > 48:
            raise ValueError("Invalid daily windows")
        clean = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"start", "end", "mode"}:
                raise ValueError("Invalid window")
            start, end, mode = row["start"], row["end"], row["mode"]
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= 1440:
                raise ValueError("Use local minutes since midnight; split overnight windows")
            if not isinstance(mode, str) or mode not in MODES:
                raise ValueError("Unknown availability mode")
            clean.append((start, end, mode))
        clean.sort()
        if any(a[1] > b[0] for a, b in zip(clean, clean[1:])):
            raise ValueError("Overlapping daily windows")
        result[day] = tuple(clean)
    return result


def materialize(template, first_day, zone, mode="focus", days=7):
    """Return eligible aware UTC intervals, skipping ambiguous/nonexistent local edges.

    Protected and mixed windows are never treated as uninterrupted focus.
    Caller must still subtract actual calendar commitments and obtain authorization.
    """
    if type(first_day) is not date or type(days) is not int or not 1 <= days <= 7:
        raise ValueError("Invalid date range")
    if mode not in {"focus", "intermittent", "mixed"}:
        raise ValueError("Invalid requested mode")
    tz = ZoneInfo(zone)
    validated = validate_template(template)
    windows, skipped = [], []

    def unique_utc(local):
        candidates = set()
        for fold in (0, 1):
            utc = local.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
            if utc.astimezone(tz).replace(tzinfo=None) == local:
                candidates.add(utc)
        return next(iter(candidates)) if len(candidates) == 1 else None

    for offset in range(days):
        day = first_day + timedelta(days=offset)
        for start, end, kind in validated[DAYS[day.weekday()]]:
            if kind != mode:
                continue
            midnight = datetime.combine(day, time.min)
            a = unique_utc(midnight + timedelta(minutes=start))
            b = unique_utc(midnight + timedelta(minutes=end))
            if a is None or b is None or b - a != timedelta(minutes=end-start):
                skipped.append({"day": day.isoformat(), "start": start, "reason": "timezone_transition"})
                continue
            windows.append((a, b))
    return {"windows": windows, "skipped": skipped}
