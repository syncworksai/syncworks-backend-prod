from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db import transaction
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework import status

from user_accounts.serializers.auth import RegisterSerializer, TokenLoginSerializer
from user_accounts.serializers.users import UserMeSerializer
from user_accounts.models.business import Business, BusinessMember
from user_accounts.models import PlatformBillingProfile
from user_accounts.models.promo import PromoCode, PromoRedemption
from user_accounts.models.user_billing import UserBillingProfile

User = get_user_model()


def _is_platform_admin(user) -> bool:
    return bool(getattr(user, "is_platform_admin", False) or getattr(user, "is_superuser", False))


def _business_id_from_request(request) -> int | None:
    raw = (
        request.headers.get("X-Business-Id")
        or request.headers.get("X-Business-ID")
        or request.headers.get("x-business-id")
        or request.query_params.get("business_id")
        or (request.data.get("business_id") if isinstance(request.data, dict) else None)
    )
    if not raw:
        return None
    try:
        return int(str(raw).strip())
    except Exception:
        return None


def _promo_upgrade_enabled() -> bool:
    return str(getattr(settings, "SW_PROMO_UPGRADE_ENABLED", True)).lower() in ("1", "true", "yes", "y", "on")


def _legacy_promo_code() -> str:
    return str(getattr(settings, "SW_PROMO_UPGRADE_CODE", "SWFF26") or "SWFF26").strip()


def _is_billing_exempt_now(business: Business) -> bool:
    if not getattr(business, "billing_exempt", False):
        return False
    until = getattr(business, "billing_exempt_until", None)
    if not until:
        return True
    return until >= timezone.localdate()


def _is_subscriptions_exempt_now(business: Business) -> bool:
    if not getattr(business, "subscriptions_exempt", False):
        return False
    until = getattr(business, "subscriptions_exempt_until", None)
    if not until:
        return True
    return until >= timezone.localdate()


def _subscription_active(profile: PlatformBillingProfile | None) -> bool:
    if not profile:
        return False
    return (profile.subscription_status or "").lower() in ("active", "trialing")


def _ensure_owner_membership_and_upgrade_user(user, business: Business) -> BusinessMember | None:
    membership = BusinessMember.objects.filter(business=business, user=user, is_active=True).first()
    is_owner = business.owner_id == user.id

    if is_owner and not membership:
        membership = BusinessMember.objects.create(
            business=business,
            user=user,
            role=BusinessMember.ROLE_OWNER,
            is_active=True,
        )
        if hasattr(membership, "apply_role_defaults"):
            membership.apply_role_defaults()
            membership.save()

    if is_owner and membership and membership.role != BusinessMember.ROLE_OWNER:
        membership.role = BusinessMember.ROLE_OWNER
        if hasattr(membership, "apply_role_defaults"):
            membership.apply_role_defaults()
        membership.save()

    if getattr(user, "role", "CUSTOMER") != "SBO":
        user.role = "SBO"
        user.save(update_fields=["role"])

    return membership


def _get_or_create_user_billing_profile(user) -> UserBillingProfile:
    prof, _ = UserBillingProfile.objects.get_or_create(user=user)
    return prof


def _grant_user_private_access(
    *,
    user,
    code: str,
    billing_exempt: bool,
    subscriptions_waived: bool,
) -> UserBillingProfile:
    prof = _get_or_create_user_billing_profile(user)
    prof.grant_beta_access(
        code=code,
        billing_exempt=billing_exempt or prof.beta_billing_exempt,
        subscriptions_waived=subscriptions_waived or prof.beta_subscriptions_waived,
    )
    prof.save(
        update_fields=[
            "beta_access_granted",
            "beta_access_granted_at",
            "beta_access_code",
            "beta_billing_exempt",
            "beta_subscriptions_waived",
        ]
    )

    if getattr(user, "role", "CUSTOMER") != "SBO":
        user.role = "SBO"
        user.save(update_fields=["role"])

    return prof


def _apply_private_access_to_business(
    *,
    business: Business,
    user,
    code: str,
    billing_exempt: bool,
    subscriptions_waived: bool,
    promo: PromoCode | None = None,
) -> None:
    changed = []

    if billing_exempt and not getattr(business, "billing_exempt", False):
        business.billing_exempt = True
        business.billing_exempt_reason = "Private access code"
        business.billing_exempt_until = None
        changed.extend(["billing_exempt", "billing_exempt_reason", "billing_exempt_until"])

    if subscriptions_waived and not getattr(business, "subscriptions_exempt", False):
        business.subscriptions_exempt = True
        business.subscriptions_exempt_reason = "Private access code"
        business.subscriptions_exempt_until = None
        changed.extend(["subscriptions_exempt", "subscriptions_exempt_reason", "subscriptions_exempt_until"])

    if changed:
        business.save(update_fields=changed)

    if promo:
        already = PromoRedemption.objects.filter(promo=promo, business=business).exists()
        if not already:
            PromoRedemption.objects.create(promo=promo, user=user, business=business)
            promo.redemption_count = (promo.redemption_count or 0) + 1
            promo.save(update_fields=["redemption_count"])


class RegisterAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = RegisterSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        return Response(
            {"token": result["token"], "user": UserMeSerializer(result["user"]).data},
            status=status.HTTP_201_CREATED,
        )


class TokenLoginAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = TokenLoginSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class MeAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        return Response(UserMeSerializer(request.user).data, status=status.HTTP_200_OK)


class LogoutAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        if request.auth:
            try:
                request.auth.delete()
            except Exception:
                pass
        return Response({"detail": "Logged out"}, status=status.HTTP_200_OK)


class UpgradeToSboAPIView(APIView):
    """
    POST /auth/upgrade-to-sbo/
    Requires:
      - business context header or business_id
      - user has access to business
      - AND either:
          (billing_exempt) OR (subscriptions_exempt) OR (subscription active) OR platform admin
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        business_id = _business_id_from_request(request)
        if not business_id:
            return Response(
                {"detail": "Business context missing. Select a business first (X-Business-Id or business_id)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        business = Business.objects.filter(id=business_id).first()
        if not business:
            return Response({"detail": "Business not found."}, status=status.HTTP_404_NOT_FOUND)

        membership = BusinessMember.objects.filter(business=business, user=request.user, is_active=True).first()
        is_owner = business.owner_id == request.user.id

        if not (_is_platform_admin(request.user) or is_owner or membership):
            return Response({"detail": "You do not have access to this business."}, status=status.HTTP_403_FORBIDDEN)

        if not _is_platform_admin(request.user):
            profile = PlatformBillingProfile.objects.filter(business=business).first()
            if not (_is_billing_exempt_now(business) or _is_subscriptions_exempt_now(business) or _subscription_active(profile)):
                return Response(
                    {"detail": "Subscription required (or promo). Please subscribe first."},
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )

        membership = _ensure_owner_membership_and_upgrade_user(request.user, business)

        return Response(
            {
                "detail": "Upgraded to SBO.",
                "business_id": business.id,
                "role": getattr(membership, "role", None),
                "user": UserMeSerializer(request.user).data,
            },
            status=status.HTTP_200_OK,
        )


class UpgradeToSboPromoAPIView(APIView):
    """Apply private access only after validating an explicit owner/business.

    The historical no-business access flow remains for unlimited codes. A
    capped code requires a business so its redemption has an auditable slot.
    """
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if not request.user.is_active:
            return Response({"detail":"Account is inactive."},status=status.HTTP_403_FORBIDDEN)
        if not _promo_upgrade_enabled():
            return Response({"detail": "Promo upgrade is disabled."}, status=status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        if not isinstance(data, dict):
            return Response({"detail": "Invalid promo request."}, status=status.HTTP_400_BAD_REQUEST)
        raw_code = data.get("code", "")
        code = raw_code.strip() if isinstance(raw_code, str) else ""
        if not code:
            return Response({"detail": "Promo code is required."}, status=status.HTTP_400_BAD_REQUEST)

        # Explicit body selection only; never infer from the client's active
        # business header or treat a malformed ID as a user-only redemption.
        business = None
        if "business_id" in data:
            raw_id = data.get("business_id")
            id_text = str(raw_id)
            if isinstance(raw_id, bool) or not id_text.isascii() or not id_text.isdigit() or len(id_text) > 19 or not (0 < int(id_text) <= 9223372036854775807):
                return Response({"detail": "A valid business ID is required."}, status=status.HTTP_400_BAD_REQUEST)
            business = Business.objects.select_for_update().filter(id=int(id_text)).first()
            if not business:
                return Response({"detail": "Business not found."}, status=status.HTTP_404_NOT_FOUND)
            if business.owner_id != request.user.id:
                return Response({"detail": "Only the business owner may redeem its access code."}, status=status.HTTP_403_FORBIDDEN)

        # Row lock covers eligibility, redemption creation and cap increment.
        # Multiple requests for different businesses using the same final slot
        # cannot both pass this check on PostgreSQL.
        matches = list(PromoCode.objects.select_for_update().filter(code__iexact=code)[:2])
        if len(matches)>1:
            return Response({"detail": "Promo code is unavailable."}, status=status.HTTP_400_BAD_REQUEST)
        promo = matches[0] if matches else None
        billing_exempt = False
        subscriptions_waived = False
        already = None
        if promo:
            if business:
                already = PromoRedemption.objects.filter(promo=promo, business=business).first()
            if not promo.is_active or (promo.expires_at and timezone.now() > promo.expires_at):
                return Response({"detail": "Promo code is expired or inactive."}, status=status.HTTP_400_BAD_REQUEST)
            if already:
                # Idempotent repeat: do not increase the cap or reapply altered
                # promotion terms, and do not transfer another user's grant.
                if already.user_id != request.user.id:
                    return Response({"detail": "This business already redeemed the code."}, status=status.HTTP_400_BAD_REQUEST)
                return Response({
                    "detail": "Private access code already applied.",
                    "business_id": business.id,
                    "billing_exempt": _is_billing_exempt_now(business),
                    "subscriptions_exempt": _is_subscriptions_exempt_now(business),
                    "role": BusinessMember.objects.filter(business=business,user=request.user,is_active=True).values_list("role",flat=True).first(),
                    "user": UserMeSerializer(request.user).data,
                }, status=status.HTTP_200_OK)
            if promo.max_redemptions is not None:
                if business is None:
                    return Response({"detail": "Create and select your business before applying this limited code."}, status=status.HTTP_400_BAD_REQUEST)
                if promo.redemption_count >= promo.max_redemptions:
                    return Response({"detail": "Promo code redemption limit reached."}, status=status.HTTP_400_BAD_REQUEST)
            billing_exempt = bool(promo.billing_exempt)
            subscriptions_waived = bool(promo.waive_subscriptions)
        else:
            if code != _legacy_promo_code():
                return Response({"detail": "Invalid promo code."}, status=status.HTTP_400_BAD_REQUEST)
            subscriptions_waived = True

        # No access or billing state changes occur until all checks pass.
        # Lock/reload this user before modifying role or linked billing profile.
        user = User.objects.select_for_update().get(pk=request.user.pk)
        _grant_user_private_access(user=user, code=code, billing_exempt=billing_exempt, subscriptions_waived=subscriptions_waived)
        if business is None:
            return Response({
                "detail": "Private access code applied. You can now create your business.",
                "needs_business_setup": True,
                "billing_exempt": billing_exempt,
                "subscriptions_exempt": subscriptions_waived,
                "user": UserMeSerializer(user).data,
            }, status=status.HTTP_200_OK)

        _apply_private_access_to_business(business=business, user=user, code=code,
            billing_exempt=billing_exempt, subscriptions_waived=subscriptions_waived, promo=promo)
        membership = _ensure_owner_membership_and_upgrade_user(user, business)
        return Response({
            "detail": "Private access code applied — SBO unlocked.",
            "business_id": business.id,
            "billing_exempt": _is_billing_exempt_now(business),
            "subscriptions_exempt": _is_subscriptions_exempt_now(business),
            "role": getattr(membership, "role", None),
            "user": UserMeSerializer(user).data,
        }, status=status.HTTP_200_OK)
