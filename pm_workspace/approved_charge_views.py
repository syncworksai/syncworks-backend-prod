"""Owner-only, explicit additional tenant charge from reviewed evidence.

No scheduled billing, payment, third-party calls or repair-to-debt automation.
"""
from datetime import date
from decimal import Decimal
import hashlib
import re

from django.db import transaction
from django.db.models import Q
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .billing_views import _workspace, _tenant_for_workspace, _active_lease
from .models import PMTenant, PMLedgerEntry
from .workorder_models import PMWorkOrder


class ApprovedCharge(serializers.Serializer):
    month = serializers.RegexField(r"^\d{4}-(0[1-9]|1[0-2])$")
    entry_date = serializers.DateField()
    category = serializers.ChoiceField(choices=("UTILITY", "REPAIR", "OTHER"))
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    evidence_reference = serializers.CharField(min_length=3, max_length=120, trim_whitespace=True)
    basis = serializers.CharField(min_length=10, max_length=1000, trim_whitespace=True)
    confirmed = serializers.BooleanField()
    work_order_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)

    def validate(self, data):
        if data["entry_date"].strftime("%Y-%m") != data["month"]:
            raise serializers.ValidationError("Charge date must belong to the selected month.")
        if data["confirmed"] is not True:
            raise serializers.ValidationError("Explicit approval of tenant responsibility is required.")
        if data.get("work_order_id") and data["category"] != "REPAIR":
            raise serializers.ValidationError("Only a repair charge can link to a work order.")
        return data


def scoped_work_orders(tenant, month):
    lease = _active_lease(tenant)
    # Require a verified relationship rather than matching a mutable property name.
    if not lease or not lease.unit_id or lease.unit.property.workspace_id != tenant.workspace_id:
        return PMWorkOrder.objects.none()
    y, m = map(int, month.split("-"))
    return PMWorkOrder.objects.filter(
        workspace_id=tenant.workspace_id, tenant_id=tenant.id,
        property_id=lease.unit.property_id,
    ).filter(
        Q(unit__isnull=True) | Q(unit_id=lease.unit_id)
    ).filter(
        Q(created_at__year=y, created_at__month=m) |
        Q(scheduled_for__year=y, scheduled_for__month=m) |
        Q(completed_at__year=y, completed_at__month=m)
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def approved_tenant_charge(request, tenant_id):
    workspace = _workspace(request)
    tenant = _tenant_for_workspace(workspace, tenant_id)
    if not tenant:
        return Response({"detail": "Tenant not found."}, status=404)
    if request.method == "GET":
        month = str(request.query_params.get("month") or "")
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) or month.startswith("0000"):
            return Response({"detail": "Select a valid month."}, status=400)
        orders = scoped_work_orders(tenant, month).order_by("-created_at")[:100]
        return Response({"work_orders": [{"id": row.id, "title": row.title, "status": row.status}
                                           for row in orders]}, headers={"Cache-Control": "private, no-store"})
    form = ApprovedCharge(data=request.data)
    form.is_valid(raise_exception=True)
    data = form.validated_data
    work_order_id = data.get("work_order_id")
    evidence = data["evidence_reference"]
    digest = hashlib.sha256(" ".join(evidence.split()).casefold().encode()).hexdigest()
    prefix = "APPROVED-CHARGE-" + digest
    ref = prefix + (f"-WO-{work_order_id}" if work_order_id else "")
    with transaction.atomic():
        tenant = PMTenant.objects.select_for_update().get(pk=tenant.pk, workspace=workspace)
        # One charge per reviewed evidence reference, including retry/reversal history.
        # No amount/category/date change or different work-order link creates another charge.
        prior = list(PMLedgerEntry.objects.filter(workspace=workspace, tenant=tenant,
            entry_type=PMLedgerEntry.EntryType.CHARGE).filter(
                Q(reference__startswith=prefix) | Q(reference__iexact=evidence)
            ).order_by("id")[:2])
        if prior:
            if len(prior) == 1 and prior[0].reference == ref and prior[0].entry_date == data["entry_date"] and prior[0].amount == data["amount"] and prior[0].category == data["category"] and prior[0].memo == f"Reviewed evidence: {evidence}\nTenant responsibility: {data['basis']}":
                return Response({"entry_id": prior[0].id, "duplicate": True}, status=200)
            return Response({"detail": "Evidence reference already recorded; review the original entry before making a correction."}, status=409)
        if work_order_id and not scoped_work_orders(tenant, data["month"]).filter(pk=work_order_id).exists():
            return Response({"detail": "Work order is not linked to this tenant, property and month."}, status=400)
        row = PMLedgerEntry.objects.create(
            workspace=workspace, tenant=tenant, entry_date=data["entry_date"],
            entry_type=PMLedgerEntry.EntryType.CHARGE, category=data["category"],
            amount=data["amount"], payment_method="", reference=ref,
            memo=f"Reviewed evidence: {evidence}\nTenant responsibility: {data['basis']}",
            created_by=request.user,
        )
        return Response({"entry_id": row.id, "duplicate": False}, status=status.HTTP_201_CREATED)
