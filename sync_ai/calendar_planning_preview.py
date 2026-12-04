"""Read-only weekly preview from owner-scoped calendar records.

Legacy tasks without explicit planning metadata are reported, not guessed.
No calendar writes, external fetches, payments or provider calls.
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from django.utils.dateparse import parse_datetime
from .availability_template import materialize
from .balanced_planner import FlexibleTask, propose
from .scheduling_preferences import validate_preferences
from .recurring_commitments import recurrence_intervals
from zoneinfo import ZoneInfoNotFoundError

MAX_RECORDS = 500
PRIORITIES = {"LOW": 0, "NORMAL": 1, "HIGH": 2, "URGENT": 3}


def build_preview(preferences, records, now):
    p = validate_preferences(preferences)
    if now.utcoffset() is None:
        raise ValueError("Aware time required")
    if p["horizon"] != "weekly":
        return {"status": "unsupported_horizon", "proposed": [], "skipped": []}
    zone = ZoneInfo(p["timezone"])
    local_day = now.astimezone(zone).date()
    monday = local_day - timedelta(days=local_day.weekday())
    end = datetime.combine(monday + timedelta(days=7), time.min, zone).astimezone(timezone.utc)
    now = now.astimezone(timezone.utc)
    rows = list(records)
    if len(rows) > MAX_RECORDS:
        return {"status": "record_limit", "proposed": [], "skipped": []}
    windows = materialize(p["availability"], monday, p["timezone"], mode="focus")
    free = [(max(a, now), min(b, end)) for a,b in windows["windows"] if b > now and a < end]
    busy, tasks, skipped, titles = [], [], [], {}
    for row in rows:
        key = str(row.pk)
        meta = row.metadata if isinstance(row.metadata, dict) else {}
        # Imported, recurring and system-created commitments must not be
        # reclassified as flexible merely by task metadata.
        is_task = (meta.get("entity_type") == "TASK"
                   and row.source == "MANUAL" and not row.created_by_sync
                   and not row.external_event_id and not row.external_calendar_id
                   and not row.recurrence_rule and not row.all_day)
        if is_task and meta.get("task_unscheduled") is True and meta.get("fixed") is False and meta.get("task_status") in ("DONE", "ARCHIVED"):
            continue
        if is_task and meta.get("task_unscheduled") is True and meta.get("fixed") is False:
            # Explicit, conservative contract. Existing generic tasks remain untouched.
            try:
                deadline = parse_datetime(meta.get("planning_deadline", ""))
            except (ValueError, TypeError, OverflowError):
                deadline = None
            area, minutes = meta.get("planning_area"), meta.get("planning_minutes")
            priority = meta.get("task_priority")
            if (meta.get("task_status") != "OPEN" or meta.get("fixed") is not False
                or meta.get("planning_flexible") is not True
                or meta.get("planning_dependencies_complete") is not True
                or meta.get("planning_mode") != "focus"
                or not isinstance(area, str) or area not in p["weights"]
                or type(minutes) is not int or not 1 <= minutes <= 1440
                or not isinstance(priority, str) or priority not in PRIORITIES
                or deadline is None or deadline.utcoffset() is None):
                skipped.append({"id": key, "title": row.title, "reason": "planning_metadata_required"})
                continue
            tasks.append(FlexibleTask(key, area, minutes, deadline, PRIORITIES[priority], True, True))
            titles[key] = row.title
            continue
        # Recurrences require verified expansion; never assume their future instances are free.
        if row.recurrence_rule:
            try:
                busy.extend(recurrence_intervals(row, now, end))
            except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
                return {"status": "recurrence_requires_review", "proposed": [], "skipped": skipped}
            continue
        if row.start_at - timedelta(minutes=row.arrival_buffer_minutes) >= end and not row.all_day:
            continue
        if row.end_at is None:
            return {"status": "commitment_duration_requires_review", "proposed": [], "skipped": skipped}
        if row.end_at <= row.start_at:
            return {"status": "commitment_duration_requires_review", "proposed": [], "skipped": skipped}
        start = row.start_at - timedelta(minutes=row.arrival_buffer_minutes)
        finish = row.end_at
        if row.all_day:
            # Conservatively block each touched local day, including ambiguous end dates.
            first = start.astimezone(zone).date()
            last = finish.astimezone(zone).date()
            start = datetime.combine(first, time.min, zone)
            finish = datetime.combine(last + timedelta(days=1), time.min, zone)
        if finish > now and start < end:
            busy.append((start, finish))
    result = propose(tasks, free, busy, weights=p["weights"])
    proposed = [{**item, "title": titles[item["id"]]} for item in result["proposed"]]
    skipped.extend({"id": key, "title": titles[key], "reason": reason} for key, reason in result["skipped"])
    return {"status": "preview", "proposed": proposed, "skipped": skipped,
            "allocated_minutes": result["allocated_minutes"], "window_warnings": windows["skipped"],
            "scope": "remaining_week_focus_only", "calendar_changed": False,
            "existing_allocation_included": False, "timezone": p["timezone"]}
