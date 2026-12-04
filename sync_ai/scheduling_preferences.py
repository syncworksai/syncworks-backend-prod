"""Strict, versioned scheduling preference validation. No billing or automation authority."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .availability_template import DAYS, validate_template


def default_preferences():
    return {"timezone": "America/Chicago", "weights": {"personal": 50, "work": 50},
            "availability": {day: [] for day in DAYS}, "horizon": "weekly",
            "auto_adjust_requested": False}


def validate_preferences(data):
    if not isinstance(data, dict) or set(data) != set(default_preferences()):
        raise ValueError("Provide the complete scheduling preferences object")
    zone = data["timezone"]
    if not isinstance(zone, str) or not 1 <= len(zone) <= 64:
        raise ValueError("Invalid timezone")
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Invalid timezone") from exc
    weights = data["weights"]
    if not isinstance(weights, dict) or not 1 <= len(weights) <= 20 or any(
        not isinstance(k, str) or not 1 <= len(k.strip()) <= 64 or k != k.strip()
        or type(v) is not int or not 0 <= v <= 100 for k, v in weights.items()
    ) or sum(weights.values()) != 100:
        raise ValueError("Allocation percentages must total 100")
    if data["horizon"] not in ("daily", "weekly", "monthly"):
        raise ValueError("Invalid balancing horizon")
    if type(data["auto_adjust_requested"]) is not bool:
        raise ValueError("Auto-adjust preference must be boolean")
    days = validate_template(data["availability"])
    return {"timezone": zone, "weights": dict(weights),
            "availability": {day: [{"start": a, "end": b, "mode": m}
                                   for a, b, m in rows] for day, rows in days.items()},
            "horizon": data["horizon"], "auto_adjust_requested": data["auto_adjust_requested"]}
