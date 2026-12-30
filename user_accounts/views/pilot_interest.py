"""Default-off consented intake with a private founder-only privacy boundary."""
import hashlib
import hmac

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sync_ai.founder_access import founder_authorized, get_verified_founder
from user_accounts.models.platform_pilot_interest import PilotInterest, PilotInterestRateBucket
from user_accounts.services.pilot_interest_privacy import (
    PILOT_TTL, MARKETING_TTL, PrivacyUnavailable, retention_ready, locked_founder,
    suppressed_scopes, contact_state, end_pilot, apply_verified_privacy_request, purge_old_buckets, email_key,
)

from user_accounts.services.pilot_privacy_request import request_channel_ready

CONSENT_VERSION = "2026-12-29-v3"
SOURCES = ("website", "facebook", "instagram", "email", "referral", "other")
STAGES = ["NEW", "CONTACTED", "QUALIFIED", "INVITED", "ONBOARDED"]
MAX_BODY = 4096
NO_STORE = {"Cache-Control": "private, no-store"}


class InterestInput(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    intent = serializers.ChoiceField(choices=PilotInterest.Intent.values)
    name = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    company = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    locality = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    source = serializers.ChoiceField(choices=SOURCES, required=False, default="website")
    campaign = serializers.RegexField(regex=r"^[A-Za-z0-9_-]{0,64}$", max_length=64, required=False, allow_blank=True, default="")
    consent_to_contact = serializers.BooleanField()
    marketing_opt_in = serializers.BooleanField(required=False, default=False)
    consent_version = serializers.CharField(max_length=24)

    def validate_email(self, value):
        return value.strip().lower()

    def validate(self, attrs):
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError("Unsupported intake fields.")
        if attrs["consent_to_contact"] is not True or attrs["consent_version"] != CONSENT_VERSION:
            raise serializers.ValidationError("Please review and accept the current contact consent.")
        if attrs["intent"] != "BUSINESS":
            attrs["company"] = ""
        return attrs


def _enabled():
    return bool(getattr(settings, "SYNCWORKS_PILOT_INTEREST_ENABLED", False)) and retention_ready() and request_channel_ready()


def _consume_rate_limit(request):
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    # Trust only server peer, no caller-controlled forwarding header. Verify
    # production proxy topology before activation.
    peer = str(request.META.get("REMOTE_ADDR") or "unknown")[:64]
    secret = str(settings.SECRET_KEY).encode()
    def key(value):
        return hmac.new(secret, f"pilot-interest:{hour.isoformat()}:{value}".encode(), hashlib.sha256).hexdigest()
    with transaction.atomic():
        for identifier, limit in (("global", 200), ("peer:" + peer, 15)):
            bucket, _ = PilotInterestRateBucket.objects.get_or_create(key=key(identifier), defaults={"started_at": hour})
            bucket = PilotInterestRateBucket.objects.select_for_update().get(pk=bucket.pk)
            if bucket.count >= limit:
                return False
            bucket.count += 1
            bucket.save(update_fields=["count"])
        return True


class PilotInterestSubmitView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not _enabled() or not get_verified_founder():
            return Response({"detail": "Pilot interest is not accepting submissions yet."}, status=503)
        if len(request.body) > MAX_BODY:
            return Response({"detail": "Submission too large."}, status=413)
        if not _consume_rate_limit(request):
            return Response({"detail": "Please try again later."}, status=429)
        if not isinstance(request.data, dict) or (request.content_type or "").split(";")[0] != "application/json":
            return Response({"detail": "JSON submission required."}, status=400)
        form = InterestInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = dict(form.validated_data)
        data.pop("consent_to_contact")
        email = data.pop("email")
        intent = data.pop("intent")
        now = timezone.now()
        try:
            with transaction.atomic():
                locked_founder()
                pilot_suppressed, marketing_suppressed = suppressed_scopes(email, now)
                if not pilot_suppressed:
                    if marketing_suppressed:
                        data["marketing_opt_in"] = False
                    data["marketing_consented_at"] = now if data["marketing_opt_in"] else None
                    data["email_key"] = email_key(email)
                    # Same generic receipt for duplicates and suppression: no
                    # email enumeration or anonymous reactivation of withdrawal.
                    PilotInterest.objects.get_or_create(email=email, intent=intent, defaults=data)
                purge_old_buckets(now)
        except PrivacyUnavailable:
            return Response({"detail": "Pilot interest is not accepting submissions yet."}, status=503)
        return Response({"received": True}, status=202, headers=NO_STORE)


class PilotInterestReviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not founder_authorized(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        try:
            page = max(1, min(10000, int(request.query_params.get("page", "1"))))
        except (ValueError, TypeError):
            return Response({"detail": "Invalid page."}, status=400)
        now = timezone.now()
        rows = PilotInterest.objects.all()
        pilot_active = Q(pilot_contact_allowed=True, pilot_withdrawn_at__isnull=True, consented_at__gt=now-PILOT_TTL) & ~Q(stage="CLOSED")
        marketing_active = Q(marketing_opt_in=True, marketing_withdrawn_at__isnull=True, marketing_consented_at__gt=now-MARKETING_TTL)
        # Expired or closed-without-marketing contacts never surface raw PII in
        # the routine queue. Verified exact-email privacy requests remain available.
        visible = rows.filter(pilot_active | marketing_active)
        metrics = {
            "stage": list(rows.values("stage").annotate(count=Count("id"))),
            "source": list(rows.values("source").annotate(count=Count("id"))),
            "intent": list(rows.values("intent").annotate(count=Count("id"))),
            "follow_up_due": rows.filter(pilot_active, next_follow_up_at__lte=now).count(),
            "retention_due": rows.exclude(pilot_active | marketing_active).count(),
        }
        stage = request.query_params.get("stage")
        if stage:
            if stage not in PilotInterest.Stage.values:
                return Response({"detail": "Invalid stage."}, status=400)
            visible = visible.filter(stage=stage)
        fields = ("id", "email", "intent", "name", "company", "locality", "source", "campaign", "consent_version", "consented_at",
                  "marketing_opt_in", "marketing_consented_at", "marketing_withdrawn_at", "pilot_contact_allowed", "pilot_withdrawn_at", "next_follow_up_at", "stage", "updated_at")
        page_rows = list(visible[(page-1)*25:page*25+1])
        result = []
        for row in page_rows[:25]:
            data = {field: getattr(row, field) for field in fields}
            data.update(contact_state(row, now))
            if not data["pilot_contact_active"]:
                for field in ("name", "company", "locality", "campaign"):
                    data[field] = ""
                data["next_follow_up_at"] = None
            result.append(data)
        return Response({"rows": result, "has_next": len(page_rows)>25, "page":page, "metrics":metrics, "privacy_ready":retention_ready() and request_channel_ready()}, headers=NO_STORE)

    def patch(self, request):
        if not founder_authorized(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        if not isinstance(request.data, dict) or not {"id", "stage", "confirmed_manual"} <= set(request.data) or set(request.data)-{"id","stage","confirmed_manual","next_follow_up_at"}:
            return Response({"detail":"Explicit stage confirmation required; use verified privacy action for consent withdrawals."}, status=400)
        desired, pk = request.data.get("stage"), request.data.get("id")
        if type(pk) is not int or desired not in PilotInterest.Stage.values or request.data.get("confirmed_manual") is not True:
            return Response({"detail":"Invalid manual stage confirmation."}, status=400)
        followup = None
        if "next_follow_up_at" in request.data:
            followup = serializers.DateTimeField(allow_null=True).run_validation(request.data["next_follow_up_at"])
        now = timezone.now()
        try:
            with transaction.atomic():
                founder = locked_founder()
                if founder.pk != request.user.pk:
                    return Response({"detail":"Not allowed."}, status=403)
                row = PilotInterest.objects.select_for_update().filter(pk=pk).first()
                if not row:
                    return Response({"detail":"Not found."}, status=404)
                if row.stage != desired and (row.stage=="CLOSED" or (desired!="CLOSED" and (row.stage not in STAGES or STAGES.index(desired)!=STAGES.index(row.stage)+1))):
                    return Response({"detail":"Only the next stage may be confirmed."}, status=409)
                state = contact_state(row, now)
                if desired != "CLOSED" and not state["pilot_contact_active"]:
                    return Response({"detail":"Pilot contact scope withdrawn, expired or closed."}, status=409)
                if desired=="CLOSED":
                    if followup is not None:
                        return Response({"detail":"Closed interest cannot have a follow-up."}, status=409)
                    end_pilot(row, now, withdrawal=False)
                else:
                    if followup is not None and followup >= state["pilot_expires_at"]:
                        return Response({"detail":"Follow-up must fall within pilot consent period."}, status=409)
                    row.stage=desired
                    if "next_follow_up_at" in request.data:
                        row.next_follow_up_at=followup
                row.save()
        except PrivacyUnavailable:
            return Response({"detail":"Verified founder unavailable."}, status=503)
        return Response({"id":row.pk,"stage":row.stage}, headers=NO_STORE)


class PrivacyInput(serializers.Serializer):
    id = serializers.IntegerField(min_value=1, required=False)
    confirmed_email = serializers.EmailField(max_length=254)
    action = serializers.ChoiceField(choices=("WITHDRAW_PILOT","WITHDRAW_MARKETING","ERASE"))
    identity_verified = serializers.BooleanField()
    confirm_scope = serializers.BooleanField()

    def validate(self, attrs):
        if set(self.initial_data)-set(self.fields) or self.initial_data.get("identity_verified") is not True or self.initial_data.get("confirm_scope") is not True:
            raise serializers.ValidationError("Verify requester identity and confirm scope before acting.")
        attrs["confirmed_email"]=attrs["confirmed_email"].strip().lower()
        return attrs


class PilotInterestPrivacyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not founder_authorized(request.user):
            return Response({"detail":"Not allowed."}, status=403)
        if not isinstance(request.data, dict):
            return Response({"detail":"JSON object required."}, status=400)
        form=PrivacyInput(data=request.data)
        form.is_valid(raise_exception=True)
        data=form.validated_data
        try:
            receipt=apply_verified_privacy_request(data.get("id"),data["confirmed_email"],data["action"],request.user)
        except PrivacyUnavailable:
            return Response({"detail":"Privacy action unavailable; no change made."}, status=503)
        if receipt is None:
            return Response({"detail":"No matching interest record; no change made."}, status=404)
        return Response(receipt, headers=NO_STORE)
