"""Privacy-minimized Concierge demand events using the existing audit store."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import AuditLog, ServiceCategory, ServiceRequest, User
from user_accounts.services.god_mode import is_god_mode

ACTION = "concierge.service_demand.v1"

class DemandInput(serializers.Serializer):
    event_id = serializers.UUIDField()
    category_id = serializers.IntegerField(min_value=1)
    zip_code = serializers.RegexField(r"^[0-9]{5}$", required=False, allow_blank=True)
    request_id = serializers.IntegerField(min_value=1, required=False)

def category_chain(category):
    result, seen = [], set()
    while category and category.pk not in seen and len(result) < 12:
        seen.add(category.pk)
        result.append({"id": category.pk, "key": category.key, "name": category.name})
        category = category.parent
    return result

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def record_demand(request):
    data = DemandInput(data=request.data)
    data.is_valid(raise_exception=True)
    value = data.validated_data
    category = ServiceCategory.objects.filter(pk=value["category_id"], is_active=True).first()
    if not category:
        return Response({"detail": "Unknown active service category."}, status=400)
    event_id = str(value["event_id"])
    with transaction.atomic():
        # Serialize retries for this account, including simultaneous requests.
        User.objects.select_for_update().get(pk=request.user.pk)
        existing = AuditLog.objects.filter(actor=request.user, action=ACTION, metadata__event_id=event_id).first()
        if existing:
            metadata = dict(existing.metadata)
            if not metadata.get("category_chain") or metadata["category_chain"][0]["id"] != category.pk:
                return Response({"detail": "Event category cannot change."}, status=409)
            if "request_id" in value:
                sr = ServiceRequest.objects.filter(pk=value["request_id"], customer=request.user, category=category).first()
                if not sr:
                    return Response({"detail": "Matching customer request not found."}, status=400)
                if metadata.get("request_id") not in (None, sr.pk):
                    return Response({"detail": "Event already linked to a request."}, status=409)
                if AuditLog.objects.filter(actor=request.user, action=ACTION, metadata__request_id=sr.pk).exclude(pk=existing.pk).exists():
                    return Response({"detail": "Request already linked to another event."}, status=409)
                metadata["request_id"] = sr.pk
                if len(sr.zip_code or "") == 5 and (sr.zip_code or "").isascii() and sr.zip_code.isdigit():
                    metadata["zip_code"] = sr.zip_code
            elif "zip_code" in value and not metadata.get("request_id"):
                metadata["zip_code"] = value["zip_code"]
            if metadata != existing.metadata:
                existing.metadata = metadata
                existing.save(update_fields=["metadata"])
            return Response({"recorded": True, "duplicate": True, "request_linked": bool(metadata.get("request_id"))})
        if "request_id" in value:
            return Response({"detail": "Record the demand event before linking a request."}, status=409)
        if AuditLog.objects.filter(actor=request.user, action=ACTION, created_at__gte=timezone.now()-timedelta(hours=1)).count() >= 60:
            return Response({"detail": "Demand collection rate limit reached."}, status=429)
        AuditLog.objects.create(actor=request.user, action=ACTION, metadata={
            "event_id": event_id, "category_chain": category_chain(category),
            "zip_code": value.get("zip_code", ""), "source": "concierge",
        })
    return Response({"recorded": True, "duplicate": False}, status=201)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def demand_summary(request):
    if not is_god_mode(request.user):
        return Response({"detail": "Forbidden."}, status=403)
    if request.query_params.get("report") == "business_activity":
        from django.db.models import Count
        from django.db.models.fields.json import KeyTextTransform
        from user_accounts.models import Business
        now = timezone.localtime()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = AuditLog.objects.filter(
            action__in=["marketplace.accepted.v1", "marketplace.declined.v1"],
            created_at__gte=month_start, created_at__lte=now,
        ).annotate(business_key=KeyTextTransform("business_id", "metadata")).values(
            "business_key", "action"
        ).annotate(total=Count("pk"))
        groups = {}
        for row in rows:
            key = row["business_key"]
            if not key or not str(key).isdigit():
                continue
            business_id = int(key)
            group = groups.setdefault(business_id, {"business_id": business_id, "accepted": 0, "declined": 0})
            field = "accepted" if row["action"] == "marketplace.accepted.v1" else "declined"
            group[field] += row["total"]
        names = dict(Business.objects.filter(pk__in=list(groups)).values_list("pk", "name"))
        for key, group in groups.items():
            group["business_name"] = names.get(key, "Unavailable business")
        return Response({"month_start": month_start.isoformat(), "as_of": now.isoformat(),
                         "businesses": sorted(groups.values(), key=lambda item: (-item["accepted"], item["business_id"])),
                         "note": "Recorded marketplace acceptance and decline events only; historical events before instrumentation are not backfilled."})
    days = request.query_params.get("days", "7")
    if days not in {"7", "30"}:
        return Response({"detail": "Choose 7 or 30 days."}, status=400)
    start = timezone.now()-timedelta(days=int(days))
    qs = AuditLog.objects.filter(action=ACTION, created_at__gte=start, actor_id__isnull=False)
    groups = {}
    total = 0
    linked_requests = 0
    for row in qs.values_list("metadata", flat=True).iterator(chunk_size=1000):
        total += 1
        linked = bool(row.get("request_id"))
        linked_requests += int(linked)
        seen = set()
        for item in row.get("category_chain", []):
            key = (item["id"], row.get("zip_code", ""))
            if key in seen:
                continue
            seen.add(key)
            bucket = groups.setdefault(key, {"category_id": item["id"], "category_key": item["key"], "category_name": item["name"], "zip_code": key[1], "searches": 0, "linked_requests": 0})
            bucket["searches"] += 1
            bucket["linked_requests"] += int(linked)
    return Response({"days": int(days), "searches": total, "linked_requests": linked_requests, "unique_customers": qs.values("actor_id").distinct().count(), "categories": sorted(groups.values(), key=lambda row: (-row["searches"], row["category_key"], row["zip_code"])), "note": "Confirmed service selections and verified linked request creations, not delivered leads. Ancestor counts overlap; do not sum category rows."})
