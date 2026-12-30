"""Draft-only direct advance ride request queue; no dispatch, payment or notifications."""
from datetime import date,time
import hashlib,json,re
from uuid import UUID
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AdvanceRidePolicy, AdvanceRideRequest, Business
from user_accounts.services import advance_ride as rules
from user_accounts.services.tickets import business_routing_unlocked


def reply(data,status=200):return Response(data,status=status,headers={"Cache-Control":"private, no-store"})


class HeldRideView(APIView):
    permission_classes=[IsAuthenticated]
    def initial(self,request,*args,**kwargs):
        super().initial(request,*args,**kwargs)
        if not rules.enabled():raise NotFound("Advance ride pilot is unavailable.")


def owner_business(request,lock=False):
    raw=request.headers.get("X-Business-Id") or ""
    try:pk=int(raw)
    except (ValueError,TypeError):raise PermissionDenied("Select your business workspace.")
    qs=Business.objects.filter(pk=pk,owner=request.user,is_active=True,is_demo=False)
    if lock:qs=qs.select_for_update()
    business=qs.first()
    if not business or not business_routing_unlocked(business):raise PermissionDenied("Selected business unavailable.")
    return business


def body(request,fields,optional=()):
    if (request.content_type or "").split(";")[0].strip().lower()!="application/json" or not isinstance(request.data,dict) or not set(fields)<=set(request.data)<=set(fields)|set(optional):
        raise ValidationError("Provide only the exact documented JSON fields.")
    return request.data


def clock_value(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}",raw):raise ValidationError("Use HH:MM local time.")
    try:return time.fromisoformat(raw)
    except ValueError:raise ValidationError("Choose a valid local time.")


def date_value(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",raw):raise ValidationError("Use YYYY-MM-DD date.")
    try:return date.fromisoformat(raw)
    except ValueError:raise ValidationError("Choose a valid date.")


def address_value(raw):
    if not isinstance(raw,str) or not raw.strip() or len(raw.strip())>240 or any(ord(c)<32 or ord(c)==127 for c in raw):raise ValidationError("Enter a single pickup/drop-off address, no extra notes (240 characters maximum).")
    return raw.strip()


def callback_value(data):
    phone_present="contact_phone" in data;consent_present="share_consent" in data
    if phone_present != consent_present:raise ValidationError("Optional callback requires both contact_phone and share_consent.")
    if not phone_present:return "",False
    phone=data["contact_phone"];consent=data["share_consent"]
    if not isinstance(phone,str) or type(consent) is not bool:raise ValidationError("Use a phone number string and explicit boolean sharing consent.")
    phone=phone.strip()
    if not phone:
        if consent:raise ValidationError("Contact sharing requires a number.")
        return "",False
    if not consent:raise ValidationError("Explicit consent is required to share the callback number with this business.")
    if len(phone)>32 or not re.fullmatch(r"\+?[0-9() .-]+",phone):raise ValidationError("Enter a valid US callback number.")
    digits=re.sub(r"[^0-9]","",phone)
    if len(digits)==11 and digits.startswith("1"):digits=digits[1:]
    if len(digits)!=10 or digits[0] in "01" or digits[3] in "01" or (phone.startswith("+") and not re.sub(r"[^0-9]","",phone).startswith("1")):
        raise ValidationError("Enter a US 10-digit callback number, optionally with +1.")
    return "+1"+digits,True


def policy_payload(policy,owner=False):
    result={"business_name":policy.business.name,"timezone":policy.timezone_name,"preceding_day_cutoff":policy.preceding_day_cutoff.strftime("%H:%M") if policy.preceding_day_cutoff else None,"advance_only":True,"request_only":True,"booking_confirmed":False,"coverage_availability_verified":False,"privacy_notice":"Submitting shares the pickup and destination addresses, requested time, available account display name, and optional callback number only with this named business. Share a number only with explicit consent. No reason for travel is needed.","journey_notice":"Request only; the business must review it. No fare, reserved vehicle, dispatch, or guaranteed pickup is confirmed."}
    if owner:result.update(public_id=str(policy.public_id),enabled=policy.enabled,pilot_approved=policy.pilot_approved,ready=rules.policy_ready(policy))
    return result


def rider_label(row):
    user=row.customer
    profile=getattr(user,"personal_identity",None)
    value=(getattr(profile,"display_name","") or "").strip()
    # Account-profile label, not independent proof of legal identity. Never
    # turn the user's email, phone, username or raw account ID into a name.
    if user.email_verified and getattr(profile,"onboarding_completed",False) and value and len(value)<=120 and all(c.isalpha() or c in " '-’.," for c in value):
        return value,"account_profile"
    return "Rider name not available","unavailable"


def ride_payload(row,owner=False):
    result={"request_id":str(row.public_id),"business_name":row.policy.business.name,"pickup_address":row.pickup_address,"dropoff_address":row.dropoff_address,"requested_date":row.requested_date.isoformat(),"requested_time":row.requested_time.strftime("%H:%M"),"requested_start":row.requested_start.isoformat(),"timezone":row.timezone_name,"preceding_day_cutoff":row.preceding_day_cutoff.strftime("%H:%M"),"status":row.status,"created_at":row.created_at.isoformat(),"decided_at":row.decided_at.isoformat() if row.decided_at else None,"booking_confirmed":False,"business_accepted":row.status==AdvanceRideRequest.Status.ACCEPTED,"payment_processed":False,"dispatch_confirmed":False,"coverage_availability_verified":False,"contact_phone":row.contact_phone,"share_consent":row.contact_share_consent,"contact_phone_verified":False}
    if owner:
        result["rider_display_name"],result["rider_name_source"]=rider_label(row)
    return result


class AdvanceRidePolicyView(HeldRideView):
    def get(self,request):
        business=owner_business(request)
        policy=AdvanceRidePolicy.objects.filter(business=business).first()
        if not policy:return reply({"business_name":business.name,"public_id":None,"enabled":False,"pilot_approved":False,"ready":False,"timezone":None,"preceding_day_cutoff":None,"advance_only":True,"request_only":True,"booking_confirmed":False})
        return reply(policy_payload(policy,owner=True))

    @transaction.atomic
    def patch(self,request):
        business=owner_business(request,lock=True)
        data=body(request,["enabled","timezone","preceding_day_cutoff"])
        if type(data["enabled"]) is not bool:raise ValidationError("enabled must be a boolean.")
        try:rules.zone_for(data["timezone"])
        except ValueError as exc:raise ValidationError(str(exc))
        cutoff=clock_value(data["preceding_day_cutoff"])
        policy=AdvanceRidePolicy.objects.select_for_update().filter(business=business).first() or AdvanceRidePolicy(business=business)
        if data["enabled"] and not (policy.pilot_approved and rules.business_eligible(business)):
            return reply({"detail":"Ride pilot approval and verified business eligibility are required."},409)
        policy.enabled=data["enabled"];policy.timezone_name=data["timezone"];policy.preceding_day_cutoff=cutoff;policy.save()
        return reply(policy_payload(policy,owner=True))


class AdvanceRideNamedBusinessView(HeldRideView):
    def get(self,request,public_id):
        policy=AdvanceRidePolicy.objects.select_related("business").filter(public_id=public_id).first()
        if not rules.policy_ready(policy):raise NotFound("Named advance ride request unavailable.")
        return reply(policy_payload(policy))


class AdvanceRideSubmitView(HeldRideView):
    @transaction.atomic
    def post(self,request,public_id):
        data=body(request,["pickup_address","dropoff_address","requested_date","requested_time"],optional=["contact_phone","share_consent"])
        pickup=address_value(data["pickup_address"]);dropoff=address_value(data["dropoff_address"])
        if pickup.casefold()==dropoff.casefold():raise ValidationError("Pickup and destination must be different.")
        day=date_value(data["requested_date"]);clock=clock_value(data["requested_time"]);contact,consent=callback_value(data)
        try:
            key=UUID(str(request.headers.get("Idempotency-Key") or ""))
            if key.version!=4:raise ValueError()
        except (ValueError,TypeError,AttributeError):raise ValidationError("Use a UUIDv4 Idempotency-Key.")
        fingerprint=hashlib.sha256(json.dumps([str(public_id),pickup,dropoff,day.isoformat(),clock.isoformat(),contact,consent],ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        # Serialize submissions by authenticated rider. Existing receipt remains readable
        # after policy closes or cutoff expires; no new request is created.
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        existing=AdvanceRideRequest.objects.select_related("policy__business").filter(customer=request.user,submission_key=key).first()
        if existing:
            if existing.fingerprint!=fingerprint:return reply({"detail":"Submission key already used for different details."},409)
            return reply(ride_payload(existing))
        policy=AdvanceRidePolicy.objects.select_for_update().filter(public_id=public_id).first()
        if not rules.policy_ready(policy):raise NotFound("Named advance ride request unavailable.")
        try:start=rules.requested_instant(policy,day,clock,timezone.now())
        except ValueError as exc:raise ValidationError(str(exc))
        row=AdvanceRideRequest.objects.create(policy=policy,customer=request.user,submission_key=key,fingerprint=fingerprint,pickup_address=pickup,dropoff_address=dropoff,contact_phone=contact,contact_share_consent=consent,requested_date=day,requested_time=clock,requested_start=start,timezone_name=policy.timezone_name,preceding_day_cutoff=policy.preceding_day_cutoff)
        return reply(ride_payload(row),201)


def paged(request,qs,owner=False):
    try:limit=int(request.query_params.get("limit",50));offset=int(request.query_params.get("offset",0))
    except (ValueError,TypeError):raise ValidationError("Use valid limit and offset.")
    if not 1<=limit<=100 or offset<0:raise ValidationError("Use limit 1–100 and nonnegative offset.")
    state=request.query_params.get("status")
    if state:
        if state not in AdvanceRideRequest.Status.values:raise ValidationError("Use a supported request status.")
        qs=qs.filter(status=state)
    return reply({"count":qs.count(),"results":[ride_payload(r,owner=owner) for r in qs[offset:offset+limit]]})


class AdvanceRideCustomerHistoryView(HeldRideView):
    def get(self,request):return paged(request,AdvanceRideRequest.objects.filter(customer=request.user).select_related("policy__business").order_by("-created_at","-pk"))


class AdvanceRideCustomerDetailView(HeldRideView):
    def get(self,request,request_id):
        row=AdvanceRideRequest.objects.select_related("policy__business").filter(public_id=request_id,customer=request.user).first()
        if not row:raise NotFound("Request unavailable.")
        return reply(ride_payload(row))


class AdvanceRideBusinessQueueView(HeldRideView):
    def get(self,request):
        business=owner_business(request)
        return paged(request,AdvanceRideRequest.objects.filter(policy__business=business).select_related("policy__business","customer__personal_identity").order_by("requested_start","pk"),owner=True)


class AdvanceRideBusinessDecisionView(HeldRideView):
    @transaction.atomic
    def post(self,request,request_id):
        business=owner_business(request,lock=True)
        data=body(request,["decision"]);decision=data["decision"]
        if decision not in ("ACCEPTED","DECLINED"):raise ValidationError("Choose ACCEPTED or DECLINED.")
        # Lock policy first to serialize disable with decisions, then the request.
        policy=AdvanceRidePolicy.objects.select_for_update().filter(business=business).first()
        if not policy:raise NotFound("Request unavailable.")
        row=AdvanceRideRequest.objects.select_for_update().filter(policy=policy,public_id=request_id).first()
        if not row:raise NotFound("Request unavailable.")
        if row.status!=AdvanceRideRequest.Status.REQUESTED:
            if row.status==decision:return reply(ride_payload(row,owner=True))
            return reply({"detail":"Request already decided."},409)
        if decision=="ACCEPTED" and (not rules.policy_ready(policy) or row.requested_start<=timezone.now()):
            return reply({"detail":"Ride requests are unavailable or the requested time passed; do not accept."},409)
        row.status=decision;row.decided_by=request.user;row.decided_at=timezone.now();row.save(update_fields=["status","decided_by","decided_at"])
        return reply(ride_payload(row,owner=True))
