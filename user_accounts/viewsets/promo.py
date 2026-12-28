from __future__ import annotations

from django.conf import settings
from django.db import transaction
from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated

from user_accounts.models import PromoCode, PromoRedemption
from user_accounts.serializers.promo import PromoCodeSerializer, PromoRedemptionSerializer


class IsPlatformPromoAdmin(BasePermission):
    """Promo secrets and write authority are platform-admin only (not business staff)."""
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and getattr(user,"is_active",False) and (
            getattr(user, "is_platform_admin", False) or getattr(user, "is_superuser", False)
        ))


class PromoCodeViewSet(viewsets.ModelViewSet):
    serializer_class = PromoCodeSerializer
    permission_classes = [IsAuthenticated, IsPlatformPromoAdmin]

    def get_queryset(self):
        if not IsPlatformPromoAdmin().has_permission(self.request,self):
            return PromoCode.objects.none()
        return PromoCode.objects.all().order_by("-created_at")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        # Serialize changes to eligibility/cap against the redemption transaction.
        self._locked = True
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        self._locked = True
        return super().destroy(request, *args, **kwargs)


    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        return queryset.select_for_update() if getattr(self, "_locked", False) else queryset

    def perform_destroy(self, instance):
        legacy = str(getattr(settings,"SW_PROMO_UPGRADE_CODE","SWFF26") or "SWFF26").strip()
        if instance.code.casefold() == legacy.casefold():
            raise ValidationError({"detail":"Disable the configured legacy code rather than deleting its database record."})
        if instance.redemption_count or instance.redemptions.exists():
            raise ValidationError({"detail": "Disable a redeemed code instead of deleting its history."})
        instance.delete()


class PromoRedemptionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PromoRedemptionSerializer
    permission_classes = [IsAuthenticated, IsPlatformPromoAdmin]

    def get_queryset(self):
        if not IsPlatformPromoAdmin().has_permission(self.request,self):
            return PromoRedemption.objects.none()
        return PromoRedemption.objects.select_related("promo", "user", "business").all().order_by("-redeemed_at")
