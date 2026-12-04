"""Conservative bounded expansion of simple local calendar recurrence rules.

Only DAILY/WEEKLY with optional INTERVAL, COUNT and weekly BYDAY are supported.
Unsupported rules fail closed; no changes to original calendar records.
"""
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAYS = {"MO":0,"TU":1,"WE":2,"TH":3,"FR":4,"SA":5,"SU":6}
MAX_DAYS = 36600


def recurrence_intervals(row, lower, upper):
    if row.all_day or row.end_at is None or row.end_at <= row.start_at:
        raise ValueError("Unsupported recurring duration")
    raw = row.recurrence_rule
    if raw.startswith("RRULE:"):
        raw = raw[6:]
    parts = {}
    for item in raw.split(";"):
        if "=" not in item:
            raise ValueError("Invalid recurrence")
        key, value = item.split("=",1)
        if key in parts or key not in {"FREQ","INTERVAL","COUNT","BYDAY"}:
            raise ValueError("Unsupported recurrence")
        parts[key] = value
    freq = parts.get("FREQ")
    if freq not in ("DAILY","WEEKLY"):
        raise ValueError("Unsupported recurrence")
    interval = int(parts.get("INTERVAL","1"))
    count = int(parts["COUNT"]) if "COUNT" in parts else None
    if not 1 <= interval <= 366 or (count is not None and not 1 <= count <= MAX_DAYS):
        raise ValueError("Invalid recurrence interval or count")
    zone = ZoneInfo(row.timezone)
    start = row.start_at.astimezone(zone)
    duration = row.end_at - row.start_at
    byday = parts.get("BYDAY")
    if byday and (freq != "WEEKLY" or any(day not in WEEKDAYS for day in byday.split(","))):
        raise ValueError("Unsupported weekdays")
    days = {WEEKDAYS[d] for d in byday.split(",")} if byday else {start.weekday()}
    if freq == "WEEKLY" and start.weekday() not in days:
        raise ValueError("Recurrence start does not match weekdays")
    last = (upper.astimezone(zone).date()-start.date()).days + 1
    if last > MAX_DAYS:
        raise ValueError("Recurrence history exceeds limit")
    result = []
    seen = 0
    for offset in range(max(0,last+1)):
        day = start.date()+timedelta(days=offset)
        week = (offset+start.weekday())//7
        matches = offset%interval == 0 if freq=="DAILY" else week%interval==0 and day.weekday() in days
        if not matches:
            continue
        seen += 1
        if count is not None and seen > count:
            break
        wall = start.replace(year=day.year,month=day.month,day=day.day,tzinfo=None)
        candidates = {wall.replace(tzinfo=zone,fold=fold).astimezone(timezone.utc) for fold in (0,1)}
        valid = {v for v in candidates if v.astimezone(zone).replace(tzinfo=None)==wall}
        if len(valid)!=1:
            # Historical DST ambiguity also affects COUNT semantics.
            raise ValueError("Ambiguous recurring local time")
        instant = valid.pop()
        a = instant-timedelta(minutes=row.arrival_buffer_minutes)
        b = instant+duration
        if a < upper and b > lower:
            result.append((a,b))
    return result
