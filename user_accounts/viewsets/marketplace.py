from __future__ import annotations

import hashlib
import json
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import Business, ServiceCategory
from user_accounts.models.service_requests import ServiceRequestSubmission
from user_accounts.serializers import (
    ServiceCategorySerializer,
    ServiceRequestCreateSerializer,
    ServiceRequestSerializer,
)
from user_accounts.services.tickets import create_request_and_ticket, concierge_direct_business_eligible, valid_marketplace_zip, assign_ticket_to_business
from user_accounts.services import customer_request_lifecycle as lifecycle


def _coerce_bool(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    s = str(v).strip().lower()
    return s in ("1", "true", "t", "yes", "y", "on")


class ServiceCategoryViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ServiceCategorySerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = ServiceCategory.objects.filter(is_active=True).order_by("sort_order", "name")

        parent_id = self.request.query_params.get("parent")
        search = (self.request.query_params.get("search") or self.request.query_params.get("q") or "").strip()
        only_leaves = self.request.query_params.get("leaves")

        if parent_id not in (None, "", "null"):
            try:
                qs = qs.filter(parent_id=int(parent_id))
            except Exception:
                qs = qs.none()

        if search:
            qs = qs.filter(name__icontains=search)

        if _coerce_bool(only_leaves):
            qs = [c for c in qs if not c.children.filter(is_active=True).exists()]

        return qs


class ServiceRequestViewSet(viewsets.ModelViewSet):
    serializer_class = ServiceRequestSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return self.request.user.service_requests.all().order_by("-created_at")

    def perform_destroy(self, instance):
        if getattr(instance, "ticket", None):
            raise PermissionDenied("Use the explicit request cancellation action; request history is retained.")
        return super().perform_destroy(instance)

    def perform_update(self, serializer):
        if getattr(serializer.instance, "ticket", None) and serializer.validated_data:
            raise PermissionDenied("Request details are retained; use the explicit request actions.")
        return super().perform_update(serializer)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        receipt = None
        raw_key = request.headers.get("Idempotency-Key")
        if raw_key is not None:
            try:
                key = UUID(raw_key)
                if key.version != 4:
                    raise ValueError("Expected UUIDv4")
            except (ValueError, AttributeError, TypeError):
                raise serializers.ValidationError({"idempotency_key": "Use a UUIDv4 submission key."})
            if request.content_type.split(";")[0].strip().lower() != "application/json" or not isinstance(request.data, dict):
                raise serializers.ValidationError({"idempotency_key": "Keyed submissions require a JSON object."})
            try:
                canonical = json.dumps(request.data, sort_keys=True, separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError):
                raise serializers.ValidationError({"idempotency_key": "Invalid JSON submission."})
            fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            # Serialize keyed submissions for this account; the database
            # uniqueness constraint is an additional invariant.
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            receipt = ServiceRequestSubmission.objects.filter(customer=request.user, key=key).first()
            if receipt is not None:
                if receipt.fingerprint != fingerprint:
                    return Response({"detail": "Submission key already used for different content."}, status=409)
                sr = receipt.request
                if sr is None or sr.customer_id != request.user.pk or not hasattr(sr, "ticket"):
                    return Response({"detail": "Original submission is no longer available. Review your requests before submitting again."}, status=409)
                return Response(ServiceRequestSerializer(sr).data, status=200)
            receipt = ServiceRequestSubmission.objects.create(
                customer=request.user, key=key, fingerprint=fingerprint,
            )

        ser = ServiceRequestCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        category_id = ser.validated_data["category"]
        category = ServiceCategory.objects.filter(id=category_id, is_active=True).first()
        if category is None:
            raise serializers.ValidationError({"category": "Selected service is unavailable."})

        # Normalize location fields: accept either service_* or address/zip_code
        raw_zip = (
            ser.validated_data.get("service_zip", None)
            or request.data.get("service_zip", None)
            or request.data.get("zip_code", None)
            or ""
        )
        raw_addr = (
            ser.validated_data.get("service_address", None)
            or request.data.get("service_address", None)
            or request.data.get("address", None)
            or ""
        )

        raw_radius = (
            ser.validated_data.get("service_radius_miles", None)
            if "service_radius_miles" in ser.validated_data
            else request.data.get("service_radius_miles", None)
        )
        try:
            raw_radius = int(raw_radius) if raw_radius not in (None, "", "null") else None
        except Exception:
            raw_radius = None

        raw_is_marketplace = ser.validated_data.get("is_marketplace", None)
        if raw_is_marketplace is None:
            raw_is_marketplace = request.data.get("is_marketplace", False)
        raw_is_marketplace = _coerce_bool(raw_is_marketplace)

        # Direct routing: accept business_id or target_business from validated data
        target_business_id = ser.validated_data.get("target_business", None)
        if target_business_id is None:
            target_business_id = request.data.get("target_business", None) or request.data.get("business_id", None)
        try:
            target_business_id = int(target_business_id) if target_business_id not in (None, "", "null") else None
        except Exception:
            target_business_id = None

        target_business = None
        if target_business_id:
            target_business = Business.objects.select_for_update().filter(id=target_business_id, is_active=True).first()
            if target_business is None:
                raise serializers.ValidationError({"target_business": "Selected business is unavailable."})

        verified_leaf = ser.validated_data.get("_concierge_verified_leaf")
        if verified_leaf:
            if verified_leaf != category.key or category.key == "syncworks-demo-hvac" or category.children.filter(is_active=True).exists():
                raise serializers.ValidationError({"category": "The verified Concierge service no longer matches an active leaf."})
            if not valid_marketplace_zip(raw_zip) or not str(raw_addr or "").strip():
                raise serializers.ValidationError({"service_address": "Confirm the service address and ZIP."})
            if not target_business and not raw_is_marketplace:
                raise serializers.ValidationError({"target_business": "Choose a compatible saved company or Marketplace."})
            if target_business and not concierge_direct_business_eligible(
                request.user, category, target_business, str(raw_zip).strip(),
                ser.validated_data.get("_concierge_fulfillment_preference", ""),
            ):
                raise serializers.ValidationError({"target_business": "Saved company is no longer eligible for this service, preference or area."})

        # Create base SR + Ticket
        sr = create_request_and_ticket(
            customer=request.user,
            category=category,
            title=ser.validated_data["title"],
            description=ser.validated_data.get("description", ""),
            preferred_sbo_user=ser.validated_data.get("preferred_sbo_user", None),
            service_zip=str(raw_zip or "").strip(),
            service_radius_miles=raw_radius,
            service_address=str(raw_addr or "").strip(),
            is_marketplace=bool(raw_is_marketplace),
        )

        # Apply direct routing after creation
        if target_business:
            sr.target_business = target_business
            sr.save(update_fields=["target_business"])

            t = sr.ticket
            if verified_leaf:
                assign_ticket_to_business(t, target_business)
            else:
                t.assigned_business = target_business
                t.is_marketplace = False
                if hasattr(t, "assigned_at") and getattr(t, "assigned_at", None) is None:
                    from django.utils import timezone
                    t.assigned_at = timezone.now()
                t.save()
                lifecycle.append_event(t, "direct_assigned", request.user, previous_status="NEW", business=target_business)

        if receipt is not None:
            receipt.request = sr
            receipt.save(update_fields=["request"])

        return Response(ServiceRequestSerializer(sr).data, status=201)