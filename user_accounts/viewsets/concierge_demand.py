"""Privacy-minimized Concierge demand events using the existing audit store."""
from datetime import timedelta
import re
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import AuditLog, ServiceCategory, User
from user_accounts.services.god_mode import is_god_mode

ACTION = "concierge.service_demand.v1"

class DemandInput(serializers.Serializer):
    event_id = serializers.UUIDField()
    category_id = serializers.IntegerField(min_value=1)
    zip_code = serializers.RegexField(r"^[0-9]{5}$", required=False, allow_blank=True)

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
            return Response({"recorded": True, "duplicate": True})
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
    days = request.query_params.get("days", "7")
    if days not in {"7", "30"}:
        return Response({"detail": "Choose 7 or 30 days."}, status=400)
    start = timezone.now()-timedelta(days=int(days))
    qs = AuditLog.objects.filter(action=ACTION, created_at__gte=start, actor_id__isnull=False)
    groups = {}
    total = 0
    for row in qs.values_list("metadata", flat=True).iterator(chunk_size=1000):
        total += 1
        seen = set()
        for item in row.get("category_chain", []):
            key = (item["id"], row.get("zip_code", ""))
            if key in seen:
                continue
            seen.add(key)
            bucket = groups.setdefault(key, {"category_id": item["id"], "category_key": item["key"], "category_name": item["name"], "zip_code": key[1], "searches": 0})
            bucket["searches"] += 1
    return Response({"days": int(days), "searches": total, "unique_customers": qs.values("actor_id").distinct().count(), "categories": sorted(groups.values(), key=lambda row: (-row["searches"], row["category_key"], row["zip_code"])), "note": "Confirmed service selections, not submitted leads. Ancestor counts overlap; do not sum category rows."})
