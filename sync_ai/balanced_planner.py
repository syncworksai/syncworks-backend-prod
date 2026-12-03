"""Pure, read-only scheduling proposals. No provider calls or database writes.

Callers must supply authorized, normalized records and complete busy intervals.
Apply is deliberately outside this module.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class FlexibleTask:
    id: str
    area: str
    minutes: int
    deadline: datetime
    priority: int = 0
    flexible: bool = False
    dependencies_complete: bool = False


def propose(tasks, windows, busy, allocated=None):
    """Balance minutes across areas, respecting priority, deadlines and commitments.

    All times must be aware; calculations use UTC to preserve elapsed duration.
    Windows are caller-approved working intervals, not automatically extended.
    Existing allocation is supplied by the caller, in minutes per area.
    """
    def utc(value):
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError("Aware datetime required")
        return value.astimezone(timezone.utc)

    def intervals(values):
        result = []
        for start, end in values:
            start, end = utc(start), utc(end)
            if end <= start:
                raise ValueError("Invalid interval")
            result.append((start, end))
        return sorted(result)

    free = intervals(windows)
    occupied = intervals(busy)
    totals = dict(allocated or {})
    if any(type(v) is not int or v < 0 for v in totals.values()):
        raise ValueError("Invalid allocation")
    pending = list(tasks)
    if len({t.id for t in pending}) != len(pending):
        raise ValueError("Duplicate task identity")
    proposals, skipped = [], []
    while pending:
        pending.sort(key=lambda t: (-t.priority, totals.get(t.area, 0), utc(t.deadline), t.id))
        task = pending.pop(0)
        if not task.flexible or not task.dependencies_complete:
            skipped.append((task.id, "not_authorized_or_dependencies_pending"))
            continue
        if type(task.minutes) is not int or not 1 <= task.minutes <= 1440:
            skipped.append((task.id, "invalid_duration"))
            continue
        duration = timedelta(minutes=task.minutes)
        deadline = utc(task.deadline)
        selected = None
        for start, end in free:
            end = min(end, deadline)
            candidate = start
            for a, b in occupied:
                if b <= candidate:
                    continue
                if candidate + duration <= a:
                    break
                candidate = max(candidate, b)
            if candidate + duration <= end:
                selected = (candidate, candidate + duration)
                break
        if selected is None:
            skipped.append((task.id, "no_slot_before_deadline"))
            continue
        occupied.append(selected)
        occupied.sort()
        totals[task.area] = totals.get(task.area, 0) + task.minutes
        proposals.append({"id": task.id, "area": task.area, "start": selected[0], "end": selected[1]})
    return {"proposed": proposals, "skipped": skipped, "allocated_minutes": totals}
