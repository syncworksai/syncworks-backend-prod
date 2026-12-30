from __future__ import annotations

from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from user_accounts.models import Business, BusinessMember, CashFeeInvoice
from user_accounts.serializers.cash_fee_invoice import CashFeeInvoiceSerializer
from user_accounts.services.legacy_cash_fee_hold import HOLD_REASON


def _is_platform_admin(user) -> bool:
    return bool(getattr(user, "is_superuser", False) or getattr(user, "is_platform_admin", False))


def _user_business_ids(user) -> list[int]:
    ids = set(Business.objects.filter(owner=user).values_list("id", flat=True))
    ids.update(BusinessMember.objects.filter(
        user=user, is_active=True, can_view_financials=True,
    ).values_list("business_id", flat=True))
    return sorted(ids)


class IsAuthenticatedAndScoped(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        return _is_platform_admin(request.user) or obj.business_id in _user_business_ids(request.user)


class CashFeeInvoiceViewSet(viewsets.ModelViewSet):
    """Legacy cash fee records are reviewable, but the settlement path is held."""
    serializer_class = CashFeeInvoiceSerializer
    permission_classes = [IsAuthenticatedAndScoped]
    queryset = CashFeeInvoice.objects.select_related("business").all().order_by("-created_at")
    http_method_names = ["get", "head", "options", "patch", "post"]

    def get_queryset(self):
        qs = super().get_queryset()
        if not _is_platform_admin(self.request.user):
            qs = qs.filter(business_id__in=_user_business_ids(self.request.user))
        requested = self.request.query_params.get("business_id")
        if requested:
            try:
                qs = qs.filter(business_id=int(requested))
            except (TypeError, ValueError):
                return qs.none()
        return qs

    def _held(self, request):
        if not _is_platform_admin(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        return Response({"detail": HOLD_REASON, "status": "REVIEW_ONLY"}, status=409)

    def create(self, request, *args, **kwargs):
        return self._held(request)

    def partial_update(self, request, *args, **kwargs):
        return self._held(request)

    @action(detail=True, methods=["post"], url_path="mark-paid")
    def mark_paid(self, request, pk=None):
        return self._held(request)

    @action(detail=True, methods=["post"], url_path="void")
    def void(self, request, pk=None):
        return self._held(request)

    @action(detail=True, methods=["post"], url_path="reopen")
    def reopen(self, request, pk=None):
        return self._held(request)

    @action(detail=False, methods=["post"], url_path="generate-previous-month")
    def generate_previous_month(self, request):
        return self._held(request)

    @action(detail=False, methods=["post"], url_path="collect-open")
    def collect_open(self, request):
        return self._held(request)

    @action(detail=True, methods=["post"], url_path="collect")
    def collect_one(self, request, pk=None):
        return self._held(request)
