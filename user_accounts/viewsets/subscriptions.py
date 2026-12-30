# backend/user_accounts/viewsets/subscriptions.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from typing import Any
from urllib.parse import urlencode

import os
import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models.business import Business, BusinessMember
from user_accounts.models.platform_billing import PlatformBillingProfile
from user_accounts.models.user_billing import UserBillingProfile


# ----------------------------
# Helpers
# ----------------------------
def _is_platform_admin(user) -> bool:
    return bool(getattr(user, "is_platform_admin", False) or getattr(user, "is_superuser", False))


def _get_business_id_from_request(request) -> int | None:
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


def _get_membership(user, business_id: int) -> BusinessMember | None:
    return BusinessMember.objects.filter(business_id=business_id, user=user, is_active=True).first()


def _maybe_get_business_and_access(request):
    """
    Optional business resolver.
    Returns:
      (business, membership, err_response)
    If no business_id is supplied, this returns (None, None, None).
    """
    business_id = _get_business_id_from_request(request)
    if not business_id:
        return None, None, None

    business = Business.objects.filter(id=business_id).first()
    if not business:
        return None, None, Response({"detail": "Business not found."}, status=404)

    if _is_platform_admin(request.user) or business.owner_id == request.user.id:
        membership = _get_membership(request.user, business_id)
        return business, membership, None

    membership = _get_membership(request.user, business_id)
    if not membership:
        return None, None, Response({"detail": "You are not a member of this business."}, status=403)

    return business, membership, None


def _require_business_and_access(request):
    business, membership, err = _maybe_get_business_and_access(request)
    if err:
        return None, None, err
    if not business:
        return None, None, Response({"detail": "Business context missing (X-Business-Id)."}, status=400)
    return business, membership, None


def _sub_active(profile) -> bool:
    return (getattr(profile, "subscription_status", "") or "").lower() in ("active", "trialing")


# ----------------------------
# Stripe module config
# ----------------------------
@dataclass(frozen=True)
class ModuleDef:
    key: str
    label: str
    env_product: str
    env_price: str
    cents: int


MODULES: dict[str, ModuleDef] = {
    "SBO": ModuleDef("SBO", "SBO", "STRIPE_PRODUCT_ID_SBO", "STRIPE_PRICE_ID_SBO", 1999),
    "PM": ModuleDef("PM", "PM", "STRIPE_PRODUCT_ID_PM", "STRIPE_PRICE_ID_PM", 4999),
    "SALESOS": ModuleDef("SALESOS", "Sales OS", "STRIPE_PRODUCT_ID_SALESOS", "STRIPE_PRICE_ID_SALESOS", 999),
    "FINANCE": ModuleDef("FINANCE", "Finance", "STRIPE_PRODUCT_ID_FINANCE", "STRIPE_PRICE_ID_FINANCE", 999),
    "FITNESS": ModuleDef("FITNESS", "Fitness", "STRIPE_PRODUCT_ID_FITNESS", "STRIPE_PRICE_ID_FITNESS", 999),
}


def _norm_module_key(raw: str) -> str:
    s = (raw or "").strip().upper()
    if s in ("SALES", "SALES_OS", "SALES-OS", "SALES OS"):
        return "SALESOS"
    return s


# The new three business tiers are review-only and business-specific. Do not
# route legacy $19.99 SBO or new tier aliases through user-scoped checkout.
BUSINESS_REVIEW_ONLY_MODULES = {
    "SBO", "LEADS", "SBO_FLAT", "LEADS_ONLY",
    "CRM_LEADS_METERED", "FULL_BUSINESS_FLAT",
}


def _resolve_price_id_for_module(module_key: str) -> str:
    """No arbitrary first-price fallback; verify explicit product and price."""
    if module_key in BUSINESS_REVIEW_ONLY_MODULES:
        raise ValueError("Business plan checkout is held pending verified business-tier billing.")
    md = MODULES.get(module_key)
    if not md:
        raise ValueError("Module checkout unavailable.")
    price_id = str(getattr(settings, md.env_price, "") or os.getenv(md.env_price, "")).strip()
    product_id = str(getattr(settings, md.env_product, "") or os.getenv(md.env_product, "")).strip()
    if not price_id.startswith("price_") or not product_id.startswith("prod_"):
        raise ValueError("Price mapping unavailable.")
    price = stripe.Price.retrieve(price_id, expand=["product"])
    product = price.get("product") or {}
    recurring = price.get("recurring") or {}
    mode = getattr(settings, "STRIPE_IS_LIVE_MODE", False)
    if not (price.get("id") == price_id and price.get("active") is True and
            price.get("livemode") is mode and isinstance(product, dict) and
            product.get("id") == product_id and product.get("active") is True and product.get("livemode") is mode and
            price.get("currency") == "usd" and price.get("unit_amount") == md.cents and
            recurring.get("interval") == "month" and recurring.get("interval_count") == 1 and
            price.get("billing_scheme") == "per_unit" and recurring.get("usage_type") == "licensed"):
        raise ValueError("Configured price does not match approved terms.")
    return price_id


def _setup_path_for_modules(modules: list[str]) -> str:
    """
    Decide where the frontend should send the user after successful checkout.
    """
    normalized = {_norm_module_key(m) for m in (modules or [])}

    if "SBO" in normalized:
        return "/upgrade/sbo"
    if "PM" in normalized:
        return "/upgrade/pm"
    if "SALESOS" in normalized:
        return "/upgrade/sales"
    return "/upgrade"


# ----------------------------
# APIs
# ----------------------------
def _strict_subscription_business_id(value):
    text=str(value)
    if isinstance(value,bool) or not text.isascii() or not text.isdigit() or len(text)>19:
        return None
    key=int(text)
    return key if 0<key<=9223372036854775807 else None


def _subscription_target(request, *, require_explicit=False):
    source=request.data if require_explicit else request.query_params
    if require_explicit and not isinstance(source,dict):
        return None,None,Response({"detail":"Choose an explicit subscription scope."},status=400)
    scope=source.get("scope")
    raw_body=source.get("business_id")
    raw_header=request.headers.get("X-Business-Id")
    if scope not in (None,"","user","business"):
        return None,None,Response({"detail":"Invalid subscription scope."},status=400)
    if require_explicit and scope not in ("user","business"):
        return None,None,Response({"detail":"Choose user or business subscription explicitly."},status=400)
    if scope=="user":
        # Explicit personal scope never resolves through the shared API
        # client's automatically attached workspace header.
        if raw_body not in (None,""):
            return None,None,Response({"detail":"Personal scope cannot include a business."},status=400)
        return None,None,None
    if scope=="business" and raw_body in (None,""):
        return None,None,Response({"detail":"Select the business explicitly."},status=400)
    raw=raw_body if raw_body not in (None,"") else raw_header
    if raw in (None,""):
        return None,None,None
    business_id=_strict_subscription_business_id(raw)
    if business_id is None or (raw_header not in (None,"") and _strict_subscription_business_id(raw_header)!=business_id):
        return None,None,Response({"detail":"Business context invalid or changed. Reselect your business."},status=400)
    businesses=Business.objects.select_for_update() if require_explicit else Business.objects
    business=businesses.filter(id=business_id).first()
    if not business:
        return None,None,Response({"detail":"Business not found."},status=404)
    membership=_get_membership(request.user,business_id)
    owner=business.owner_id==request.user.id
    if require_explicit and not owner:
        # No dedicated cancellation/billing-management delegation exists in
        # the current membership schema. Invoice access is not subscription authority.
        return None,None,Response({"detail":"Only the business owner may cancel this subscription."},status=403)
    if not require_explicit and not (owner or _is_platform_admin(request.user) or (membership and membership.can_view_financials)):
        return None,None,Response({"detail":"Billing status is not available to this account."},status=403)
    return business,membership,None


class SubscriptionStatusAPIView(APIView):
    """Read the existing local subscription snapshot without provisioning anything."""
    permission_classes=[IsAuthenticated]

    def get(self,request):
        business,membership,err=_subscription_target(request)
        if err:
            return err
        profile=(PlatformBillingProfile.objects.filter(business=business).first() if business else UserBillingProfile.objects.filter(user=request.user).first())
        identifier={"scope":"business","business_id":business.id} if business else {"scope":"user","user_id":request.user.id}
        status_value=getattr(profile,"subscription_status","") or "unverified"
        return Response({
            **identifier,
            "subscription_active":_sub_active(profile) if profile and status_value!="unverified" else None,
            "subscription_status":status_value,
            "cancel_at_period_end":getattr(profile,"subscription_cancel_at_period_end",None),
            "current_period_end":getattr(profile,"subscription_current_period_end",None),
            "subscription_id":getattr(profile,"stripe_subscription_id","") or "",
            "status_source":"local_snapshot" if profile else "unavailable",
            "provider_verified":False,
            "next_invoice_verified":False,
            "supports_module_cancellation":False,
            "can_manage_subscription":bool(not business or business.owner_id==request.user.id),
        })


class CreateSubscriptionCheckoutSessionAPIView(APIView):
    """
    POST /billing/subscription/subscribe/

    CUSTOMER-FIRST FLOW:
    - No Business ID required.
    - Customer chooses modules.
    - Stripe checkout opens.
    - On success, return user to /upgrade with query params telling UI where setup should continue.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        # Commercial subscriptions are held until account mapping, trial eligibility,
        # entitlement settlement and checkout acceptance are independently verified.
        # No preflight request creates a Stripe customer or checkout.
        if getattr(settings, "STRIPE_MODULE_CHECKOUT_ENABLED", False) is not True:
            return Response({"detail":"Commercial module checkout is not available yet."}, status=503)
        if not getattr(settings, "STRIPE_SECRET_KEY", ""):
            return Response({"detail": "Stripe not configured (STRIPE_SECRET_KEY)."}, status=500)
        if not getattr(settings, "PLATFORM_BASE_URL", ""):
            return Response({"detail": "PLATFORM_BASE_URL not configured."}, status=500)

        stripe.api_key = settings.STRIPE_SECRET_KEY

        body: dict[str, Any] = request.data if isinstance(request.data, dict) else {}
        modules_in = body.get("modules") or []
        if isinstance(modules_in, str):
            modules_in = [modules_in]
        if not isinstance(modules_in, list):
            modules_in = []

        single = body.get("module")
        if single and not modules_in:
            modules_in = [single]

        if not modules_in:
            return Response({"detail":"Choose an available module."}, status=400)

        seen = set()
        modules: list[str] = []
        for m in modules_in:
            mk = _norm_module_key(str(m))
            if mk and mk not in seen:
                seen.add(mk)
                modules.append(mk)

        if any(mk in BUSINESS_REVIEW_ONLY_MODULES for mk in modules):
            return Response({"detail": "Business plan pricing is available for review only. Business-tier checkout and replacement are not verified."}, status=503)

        try:
            line_items = []
            for mk in modules:
                price_id = _resolve_price_id_for_module(mk)
                line_items.append({"price": price_id, "quantity": 1})
        except Exception:
            return Response({"detail": "Approved module price could not be verified. No checkout created."}, status=503)

        user_profile, _ = UserBillingProfile.objects.get_or_create(user=request.user)

        if not user_profile.stripe_customer_id:
            customer = stripe.Customer.create(
                email=getattr(request.user, "email", "") or "",
                name=f"User #{request.user.id}",
                metadata={"user_id": str(request.user.id)},
            )
            user_profile.stripe_customer_id = customer["id"]
            user_profile.save(update_fields=["stripe_customer_id"])

        next_setup_path = _setup_path_for_modules(modules)

        success_params = urlencode(
            {
                "sub": "success",
                "modules": ",".join(modules),
                "next": next_setup_path,
            }
        )
        cancel_params = urlencode(
            {
                "sub": "cancel",
                "modules": ",".join(modules),
            }
        )

        success_url = f"{settings.PLATFORM_BASE_URL}/upgrade?{success_params}"
        cancel_url = f"{settings.PLATFORM_BASE_URL}/upgrade?{cancel_params}"

        try:
            session = stripe.checkout.Session.create(
                mode="subscription",
                customer=user_profile.stripe_customer_id,
                line_items=line_items,
                success_url=success_url,
                cancel_url=cancel_url,
                metadata={
                    "user_id": str(request.user.id),
                    "modules": ",".join(modules),
                    "scope": "user",
                },
            )
            return Response(
                {
                    "url": session["url"],
                    "modules": modules,
                    "scope": "user",
                    "next": next_setup_path,
                }
            )
        except stripe.error.StripeError as e:
            return Response({"detail": "Stripe error creating subscription checkout.", "error": str(e)}, status=500)
        except Exception as e:
            return Response({"detail": "Unexpected error creating subscription checkout.", "error": str(e)}, status=500)


class CancelSubscriptionAPIView(APIView):
    """Schedule cancellation of an explicitly confirmed whole subscription.

    Individual module cancellation and undo are not yet supported here.
    No account, workspace, data, or free access is deleted.
    """
    permission_classes=[IsAuthenticated]

    @transaction.atomic
    def post(self,request):
        if not request.user.is_active:
            return Response({"detail":"Account unavailable."},status=403)
        business,membership,err=_subscription_target(request,require_explicit=True)
        if err:
            return err
        data=request.data
        if data.get("confirm_cancel_at_period_end") is not True or data.get("cancel_entire_subscription") is not True:
            return Response({"detail":"Confirm the entire selected subscription will be scheduled to end."},status=400)
        if any(key in data for key in ("module","module_key","modules","subscription_item_id")):
            return Response({"detail":"Individual module cancellation is not supported here."},status=400)
        profile=(PlatformBillingProfile.objects.select_for_update().filter(business=business).first() if business else UserBillingProfile.objects.select_for_update().filter(user=request.user).first())
        subscription_id=getattr(profile,"stripe_subscription_id","") or ""
        customer_id=getattr(profile,"stripe_customer_id","") or ""
        expected=data.get("expected_subscription_id")
        if not subscription_id or not customer_id or not isinstance(expected,str) or expected!=subscription_id:
            return Response({"detail":"Subscription identity could not be verified. Review your current subscription again."},status=409)
        if not getattr(settings,"STRIPE_SECRET_KEY",""):
            return Response({"detail":"Subscription provider is unavailable; no cancellation was requested."},status=503)
        stripe.api_key=settings.STRIPE_SECRET_KEY

        def matching_receipt(sub):
            if not sub or sub.get("id")!=subscription_id:
                return False
            customer=sub.get("customer")
            if isinstance(customer,dict):
                customer=customer.get("id")
            return customer==customer_id

        try:
            remote=stripe.Subscription.retrieve(subscription_id)
            if not matching_receipt(remote):
                return Response({"detail":"Subscription ownership could not be verified; no cancellation requested."},status=409)
            if remote.get("status")=="canceled":
                return Response({"detail":"Provider reports this subscription already ended. No new cancellation requested."},status=409)
            receipt=remote if remote.get("cancel_at_period_end") is True else stripe.Subscription.modify(subscription_id,cancel_at_period_end=True)
            if not matching_receipt(receipt) or receipt.get("cancel_at_period_end") is not True:
                return Response({"detail":"Provider did not return a verified cancellation confirmation. Check status before retrying."},status=502)

            period_end=None
            raw_end=receipt.get("current_period_end")
            if isinstance(raw_end,(int,float)) and not isinstance(raw_end,bool) and raw_end>0:
                try:
                    period_end=datetime.fromtimestamp(raw_end,tz=dt_timezone.utc)
                except (OverflowError,OSError,ValueError):
                    pass
            # Update only the exact existing profile; never create a new
            # billing record or overwrite a concurrently changed subscription.
            snapshot={"subscription_cancel_at_period_end":True,"subscription_status":receipt.get("status") or profile.subscription_status}
            if period_end is not None:
                snapshot["subscription_current_period_end"]=period_end
            changed=type(profile).objects.filter(pk=profile.pk,stripe_subscription_id=subscription_id,stripe_customer_id=customer_id).update(**snapshot)
            if not changed:
                return Response({"detail":"Provider confirmed cancellation; local billing context changed. Refresh before taking any further action.","provider_verified":True,"local_snapshot_updated":False},status=409)
            return Response({
                "scope":"business" if business else "user",
                **({"business_id":business.id} if business else {"user_id":request.user.id}),
                "subscription_id":subscription_id,
                "detail":"Provider confirmed cancellation at period end.",
                "provider_verified":True,
                "cancel_at_period_end":True,
                "current_period_end":period_end,
                "subscription_status":receipt.get("status") or profile.subscription_status,
                "next_invoice_verified":False,
                "supports_module_cancellation":False,
            })
        except Exception:
            return Response({"detail":"Cancellation status could not be verified. Check your subscription before retrying."},status=502)
