"""Validated task planning metadata. Explicit user preferences, not execution authority."""
from datetime import timezone
from django.utils.dateparse import parse_datetime

KEYS = {"area", "minutes", "deadline", "priority", "mode", "flexible", "dependencies_complete"}


def validate_task_plan(data, weights):
    if not isinstance(data, dict) or set(data) != KEYS:
        raise ValueError("Provide all task planning fields")
    area, minutes = data["area"], data["minutes"]
    if not isinstance(area, str) or area not in weights:
        raise ValueError("Choose an existing responsibility category")
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise ValueError("Duration must be 1 to 1440 minutes")
    raw = data["deadline"]
    if not isinstance(raw, str) or len(raw) > 64:
        raise ValueError("Deadline must include a timezone")
    try:
        deadline = parse_datetime(raw)
    except (ValueError, TypeError, OverflowError):
        deadline = None
    if deadline is None or deadline.utcoffset() is None:
        raise ValueError("Deadline must include a timezone")
    if data["priority"] not in ("LOW", "NORMAL", "HIGH", "URGENT"):
        raise ValueError("Invalid priority")
    if data["mode"] not in ("focus", "intermittent", "mixed"):
        raise ValueError("Invalid work mode")
    if type(data["flexible"]) is not bool or type(data["dependencies_complete"]) is not bool:
        raise ValueError("Flexibility and dependency confirmation must be boolean")
    return {"planning_area": area, "planning_minutes": minutes,
            "planning_deadline": deadline.astimezone(timezone.utc).isoformat(),
            "task_priority": data["priority"], "planning_mode": data["mode"],
            "planning_flexible": data["flexible"],
            "planning_dependencies_complete": data["dependencies_complete"]}
