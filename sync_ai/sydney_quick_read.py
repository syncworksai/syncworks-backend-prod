"""Explicit, free, read-only Sydney answers. Never invokes a model."""
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.db.models import Q
from django.db import DatabaseError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from personal_calendar.models import PersonalCalendarEvent

TASK_PROMPTS=frozenset(("what's today's tasks","what are today's tasks","what are my tasks today","what's on my task list today","what tasks do i have today","show today's tasks","show my tasks today","today's tasks","tasks today","what do i need to do today","what do i have to do today"))

BRIEF_PROMPTS=frozenset(("daily brief","daily briefing","my daily brief","give me my daily brief","give me my daily briefing","what is my daily brief","what's my daily brief","show my daily brief","sydney, give me my daily brief","sydney give me my daily brief","sydney, daily brief"))

def _normalized_prompt(value):
    if not isinstance(value,str) or len(value)>180:return ""
    return " ".join(value.strip().lower().replace("’","'").rstrip("?!.").split())

def quick_task_intent(value):
    return _normalized_prompt(value) in TASK_PROMPTS

def quick_brief_intent(value):
    return _normalized_prompt(value) in BRIEF_PROMPTS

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

def _local_zone(time_zone):
    if not isinstance(time_zone,str) or not time_zone or len(time_zone)>64:raise ValueError("Valid local time zone required.")
    try:return ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError,ValueError):raise ValueError("Valid local time zone required.")

def _tasks_due_today(user, zone, today):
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
    return items, complete

def saved_tasks_today(user, time_zone):
    zone=_local_zone(time_zone)
    today=timezone.now().astimezone(zone).date()
    items,complete=_tasks_due_today(user,zone,today)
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


def _display_title(value):
    return " ".join(str(value or "Untitled record").split())[:180] or "Untitled record"

def _calendar_starts_today(user,zone,today):
    start=datetime.combine(today,time.min,tzinfo=zone)
    end=datetime.combine(today+timedelta(days=1),time.min,tzinfo=zone)
    rows=list(PersonalCalendarEvent.objects.filter(
        owner=user,status=PersonalCalendarEvent.Status.ACTIVE,start_at__gte=start,start_at__lt=end
    ).order_by("start_at","id").values("title","start_at","all_day","metadata")[:1001])
    result=[]
    for row in rows[:1000]:
        meta=row["metadata"] if isinstance(row.get("metadata"),dict) else {}
        if str(meta.get("entity_type","")).upper() in ("TASK","PROJECT") or meta.get("task_unscheduled") is True:
            continue
        stamp=row["start_at"].astimezone(zone)
        result.append(("All day" if row["all_day"] else stamp.strftime("%I:%M %p").lstrip("0"),_display_title(row["title"])))
    return result, len(rows)<=1000

def saved_daily_brief(user,time_zone):
    """Deterministic owner-scoped daily review. No AI, network, or record writes."""
    zone=_local_zone(time_zone)
    today=timezone.now().astimezone(zone).date()
    result=[f"Your daily brief — {today.strftime('%A, %B')} {today.day} ({time_zone})"]
    complete=True
    result.append("Calendar — recorded event starts today")
    try:
        events,verified=_calendar_starts_today(user,zone,today)
        complete=complete and verified
        if events:
            result.extend(f"• {when}: {title}" for when,title in events[:6])
            if len(events)>6 or not verified:result.append("Open Calendar for the remaining records.")
        elif verified:result.append("No saved event starts today.")
        else:result.append("Calendar list incomplete; open Calendar to check.")
    except DatabaseError:
        complete=False
        result.append("Calendar records unavailable; open Calendar to check.")
    result.append("Tasks — due today or overdue")
    try:
        items,verified=_tasks_due_today(user,zone,today)
        complete=complete and verified
        overdue=sum(day<today for day,_ in items)
        if items:
            prefix="" if verified else "At least "
            result.append(f"{prefix}{len(items)} due or overdue saved tasks; {overdue} overdue shown in this count.")
            result.extend(f"• {_display_title(title)} — {'overdue: ' if day<today else 'due: '}{day.isoformat()}" for day,title in items[:6])
            if len(items)>6 or not verified:result.append("Open Tasks for the remaining records.")
        elif verified:result.append("No saved tasks with a known due date today or earlier.")
        else:result.append("Task list incomplete; open Tasks to check.")
    except DatabaseError:
        complete=False
        result.append("Task records unavailable; open Tasks to check.")
    result.append("Scope: saved personal calendar starts and saved tasks with recorded due dates. Recurring instances not saved separately, undated tasks, linked live calendars, finance, email and external work are not verified by this brief. Nothing was changed.")
    return {"reply_kind":"QUICK_BRIEF","message":"\n\n".join(result),"complete":complete,"user_id":user.pk}
