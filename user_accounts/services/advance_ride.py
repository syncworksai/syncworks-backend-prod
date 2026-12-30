"""Deterministic prior-local-calendar-day rule and held named ride eligibility."""
from datetime import datetime, timedelta, timezone as utc_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.conf import settings
from user_accounts.models import BusinessVerification, ServiceCategory

SCHEDULED_LEAF = "rideshare-delivery-mobility--ride-share-driver--scheduled-ride"
PROTECTED_GROUPS = tuple("rideshare-delivery-mobility--"+x for x in ("ride-share-driver","medical-transport","senior-transport"))


def protected_ride_category(category):
    key = getattr(category,"key","") or ""
    return key == "rideshare-delivery-mobility" or any(key == group or key.startswith(group + "--") for group in PROTECTED_GROUPS)


def enabled():
    return getattr(settings,"SYNCWORKS_ADVANCE_RIDE_ENABLED",False) is True


def business_eligible(business):
    from user_accounts.services.tickets import business_routing_unlocked, exact_business_leaf
    if not business_routing_unlocked(business) or business.is_demo or business.is_online_only or business.business_presence_mode == business.PRESENCE_ONLINE:
        return False
    category=ServiceCategory.objects.filter(key=SCHEDULED_LEAF,is_active=True,parent__key="rideshare-delivery-mobility--ride-share-driver",parent__is_active=True,parent__parent__key="rideshare-delivery-mobility",parent__parent__is_active=True,parent__parent__parent__isnull=True).first()
    if not exact_business_leaf(business,category):
        return False
    # Existing platform verification evidence only; owner self-assertions
    # and medical transport qualifications are not inferred from a label.
    return BusinessVerification.objects.filter(business=business,status=BusinessVerification.Status.VERIFIED,
        verified_at__isnull=False,email_verified=True,identity_verified=True,business_details_verified=True,
        license_verified=True,insurance_verified=True).exists()


def zone_for(name):
    if not isinstance(name,str) or not name or len(name)>80 or "/" not in name:
        raise ValueError("Choose an explicit IANA time zone, such as America/Chicago or America/New_York.")
    try:return ZoneInfo(name)
    except (ZoneInfoNotFoundError,ValueError):raise ValueError("Choose a supported IANA time zone.")


def policy_ready(policy):
    if not policy or not policy.pilot_approved or not policy.enabled or policy.preceding_day_cutoff is None:
        return False
    try:zone_for(policy.timezone_name)
    except ValueError:return False
    return business_eligible(policy.business)


def unique_local_instant(day, clock, zone):
    naive=datetime.combine(day,clock)
    instants=set()
    try:
        for fold in (0,1):
            aware=naive.replace(tzinfo=zone,fold=fold)
            utc=aware.astimezone(utc_timezone.utc)
            if utc.astimezone(zone).replace(tzinfo=None)==naive:instants.add(utc)
    except (OverflowError,ValueError):raise ValueError("Choose a supported calendar date and time.")
    if len(instants)!=1:
        raise ValueError("That local time is ambiguous or nonexistent because of a clock change. Choose a different time.")
    return instants.pop()


def requested_instant(policy, day, clock, now):
    zone=zone_for(policy.timezone_name)
    start=unique_local_instant(day,clock,zone)
    try:previous=day-timedelta(days=1)
    except OverflowError:raise ValueError("Choose a future service date.")
    cutoff=unique_local_instant(previous,policy.preceding_day_cutoff,zone)
    if start<=now or now>=cutoff:
        raise ValueError("Requests must arrive before the business cutoff on the previous local calendar day. No same-day requests.")
    return start
