from __future__ import annotations

from django.conf import settings
from rest_framework import serializers
from user_accounts.models import PromoCode, PromoRedemption


class PromoCodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = PromoCode
        fields = [
            "id",
            "code",
            "is_active",
            "billing_exempt",
            "waive_subscriptions",
            "expires_at",
            "max_redemptions",
            "redemption_count",
            "notes",
            "created_by",
            "created_at",
        ]
        read_only_fields = ["id", "waive_subscriptions", "redemption_count", "created_by", "created_at"]

    def validate_code(self, value):
        value = value.strip().upper()
        if not value:
            raise serializers.ValidationError("Enter a code.")
        existing = PromoCode.objects.filter(code__iexact=value)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
            legacy = str(getattr(settings,"SW_PROMO_UPGRADE_CODE","SWFF26") or "SWFF26").strip()
            if self.instance.code.casefold()==legacy.casefold() and value.casefold()!=legacy.casefold():
                raise serializers.ValidationError("Disable the configured legacy code instead of renaming it.")
            if (self.instance.redemption_count or self.instance.redemptions.exists()) and value != self.instance.code.upper():
                raise serializers.ValidationError("Do not rename a redeemed code; disable it instead.")
        if existing.exists():
            raise serializers.ValidationError("Code already exists.")
        return value

    def validate(self, attrs):
        current = self.instance
        cap = attrs.get("max_redemptions", getattr(current, "max_redemptions", None))
        used = getattr(current, "redemption_count", 0)
        if cap is not None and cap < used:
            raise serializers.ValidationError({"max_redemptions": "Cannot set a cap below existing redemptions."})
        return attrs


class PromoRedemptionSerializer(serializers.ModelSerializer):
    promo_code = serializers.CharField(source="promo.code", read_only=True)

    class Meta:
        model = PromoRedemption
        fields = ["id", "promo", "promo_code", "user", "business", "redeemed_at"]
        read_only_fields = ["id", "redeemed_at", "promo_code"]
