"""Explicit, free, read-only Sydney answers. Never invokes a model."""
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from personal_calendar.models import PersonalCalendarEvent

TASK_PROMPTS=frozenset(("what's today's tasks","what are today's tasks","what are my tasks today","what's on my task list today","what tasks do i have today","show today's tasks","show my tasks today","today's tasks","tasks today","what do i need to do today","what do i have to do today"))

def quick_task_intent(value):
    if not isinstance(value,str) or len(value)>180:return False
    return " ".join(value.strip().lower().replace("’","'").rstrip("?!.").split()) in TASK_PROMPTS

def _local_day(value, zone):
    if not isinstance(value,str) or not value:return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}",value):return date.fromisoformat(value)
        stamp=parse_datetime(value)
        if stamp is None:return None
        if timezone.is_naive(stamp):stamp=stamp.replace(tzinfo=zone)
        return stamp.astimezone(zone).date()
    except (TypeError, ValueError, OverflowError):return None

def _task_day(row, zone):
    meta=row["metadata"] if isinstance(row.get("metadata"),dict) else {}
    for key in ("task_deadline","due_date"):
        day=_local_day(meta.get(key),zone)
        if day:return day
    if meta.get("task_unscheduled") is False or (meta.get("fixed") is True and meta.get("task_unscheduled") is not True):
        stamp=row.get("start_at")
        if isinstance(stamp,datetime) and timezone.is_aware(stamp):return stamp.astimezone(zone).date()
    return None

def saved_tasks_today(user, time_zone):
    if not isinstance(time_zone,str) or not time_zone or len(time_zone)>64:raise ValueError("Valid local time zone required.")
    try:zone=ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError,ValueError):raise ValueError("Valid local time zone required.")
    today=timezone.now().astimezone(zone).date()
    base=PersonalCalendarEvent.objects.filter(owner=user,status=PersonalCalendarEvent.Status.ACTIVE,metadata__entity_type__iexact="TASK")
    rows=list(base.filter(Q(metadata__task_status__isnull=True)|(~Q(metadata__task_status__iexact="DONE")&~Q(metadata__task_status__iexact="ARCHIVED"))).order_by("id").values("title","start_at","metadata")[:1001])
    complete=len(rows)<=1000
    items=[]
    for row in rows[:1000]:
        meta=row["metadata"] if isinstance(row.get("metadata"),dict) else {}
        if str(meta.get("task_status","OPEN")).upper() in ("DONE","ARCHIVED"):continue
        day=_task_day(row,zone)
        if day and day<=today:items.append((day,row["title"]))
    items.sort(key=lambda item:item[0])
    count=len(items); overdue=sum(day<today for day,_ in items)
    if complete:
        message=f"You have {count} saved task{'s' if count!=1 else ''} to do today"
        if overdue:message+=f", including {overdue} overdue"
        message+="."
    elif count:message=f"I found at least {count} saved tasks to do today. The list is incomplete."
    else:message="I couldn't verify your full task list. Open Tasks to check."
    if items:
        message+="\n\n"+"\n".join("• "+title+(" (overdue)" if day<today else "") for day,title in items[:12])
    if count>12 or not complete:message+="\n\nOpen Tasks for the full list."
    message+="\n\nThis checks account-saved tasks only."
    return {"reply_kind":"QUICK_TASKS","message":message,"complete":complete,"user_id":user.pk}
