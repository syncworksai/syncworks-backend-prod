"""Default-off, consented intake. Public endpoint only accepts submissions."""
import hashlib
import hmac

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sync_ai.founder_access import founder_authorized, get_verified_founder
from user_accounts.models.platform_pilot_interest import PilotInterest, PilotInterestRateBucket


CONSENT_VERSION = "2026-12-29-v1"
SOURCES = ("website", "facebook", "instagram", "email", "referral", "other")
STAGES = ["NEW", "CONTACTED", "QUALIFIED", "INVITED", "ONBOARDED"]
MAX_BODY = 4096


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
        # Do not accept metadata, stage, owner IDs or provider receipts supplied by caller.
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError("Unsupported intake fields.")
        if attrs["consent_to_contact"] is not True or attrs["consent_version"] != CONSENT_VERSION:
            raise serializers.ValidationError("Please review and accept the current contact consent.")
        if attrs["intent"] != "BUSINESS":
            attrs["company"] = ""
        return attrs


def _enabled():
    return bool(getattr(settings, "SYNCWORKS_PILOT_INTEREST_ENABLED", False))


def _consume_rate_limit(request):
    """Durable UTC-hour per-proxy/client and global quota. No raw IP retained."""
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    # Trust only the server peer; no caller-provided X-Forwarded-For. Confirm
    # production proxy topology before activation. Shared peers fail conservatively.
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
        # Same generic reply on duplicate: no contact enumeration, no overwrite.
        PilotInterest.objects.get_or_create(email=email, intent=intent, defaults=data)
        return Response({"received": True}, status=202)


class PilotInterestReviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not founder_authorized(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        try:
            page = max(1, min(10000, int(request.query_params.get("page", "1"))))
        except (ValueError, TypeError):
            return Response({"detail": "Invalid page."}, status=400)
        rows = PilotInterest.objects.all()
        metrics = {"stage": list(rows.values("stage").annotate(count=Count("id"))), "source": list(rows.values("source").annotate(count=Count("id"))), "intent": list(rows.values("intent").annotate(count=Count("id"))), "follow_up_due": rows.filter(next_follow_up_at__lte=timezone.now()).exclude(stage="CLOSED").count()}
        stage = request.query_params.get("stage")
        if stage:
            if stage not in PilotInterest.Stage.values:
                return Response({"detail": "Invalid stage."}, status=400)
            rows = rows.filter(stage=stage)
        fields = ("id", "email", "intent", "name", "company", "locality", "source", "campaign", "consent_version", "consented_at", "marketing_opt_in", "next_follow_up_at", "stage", "updated_at")
        result = list(rows.values(*fields)[(page - 1) * 25:page * 25 + 1])
        return Response({"rows": result[:25], "has_next": len(result) > 25, "page": page, "metrics": metrics}, headers={"Cache-Control": "private, no-store"})

    def patch(self, request):
        if not founder_authorized(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        if not isinstance(request.data, dict) or not {"id", "stage", "confirmed_manual"} <= set(request.data) or set(request.data) - {"id", "stage", "confirmed_manual", "next_follow_up_at", "revoke_marketing"}:
            return Response({"detail": "Explicit stage confirmation required."}, status=400)
        desired = request.data.get("stage")
        pk = request.data.get("id")
        if type(pk) is not int or desired not in PilotInterest.Stage.values or request.data.get("confirmed_manual") is not True:
            return Response({"detail": "Invalid manual stage confirmation."}, status=400)
        followup = None
        if "next_follow_up_at" in request.data:
            followup = serializers.DateTimeField(allow_null=True).run_validation(request.data["next_follow_up_at"])
        if "revoke_marketing" in request.data and request.data["revoke_marketing"] is not True:
            return Response({"detail": "Only withdrawal of previous marketing consent is permitted."}, status=400)
        with transaction.atomic():
            row = PilotInterest.objects.select_for_update().filter(pk=pk).first()
            if not row:
                return Response({"detail": "Not found."}, status=404)
            if row.stage != desired and (row.stage == "CLOSED" or (desired != "CLOSED" and (row.stage not in STAGES or STAGES.index(desired) != STAGES.index(row.stage) + 1))):
                return Response({"detail": "Only the next stage may be confirmed."}, status=409)
            row.stage = desired
            changes = ["stage", "updated_at"]
            if "next_follow_up_at" in request.data:
                row.next_follow_up_at = followup
                changes.append("next_follow_up_at")
            if request.data.get("revoke_marketing") is True:
                row.marketing_opt_in = False
                changes.append("marketing_opt_in")
            row.save(update_fields=changes)
        return Response({"id": row.pk, "stage": row.stage}, headers={"Cache-Control": "private, no-store"})
