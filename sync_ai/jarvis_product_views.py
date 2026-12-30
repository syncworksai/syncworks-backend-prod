from __future__ import annotations

import os
from datetime import datetime, timezone as dt_timezone

import stripe
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import AuditLog, User, UserBillingProfile
from user_accounts.stripe_webhook_events import claim_stripe_event, mark_stripe_event_failed, mark_stripe_event_processed

from .sydney_bubble_access import has_sydney_bubble_access, record_subscription_evidence
from .jarvis_product import is_test_access, live_access, load_profile, product_payload, save_profile

PRICE_ENV = {
    "PERSONAL": "STRIPE_JARVIS_PERSONAL_PRICE_ID",
    "FAMILY": "STRIPE_JARVIS_FAMILY_PRICE_ID",
    "EXECUTIVE": "STRIPE_JARVIS_EXECUTIVE_PRICE_ID",
}


def _frontend():
    return (os.getenv("FRONTEND_URL") or "https://syncworksapp.com").rstrip("/")


def _stripe_secret():
    return (os.getenv("STRIPE_SECRET_KEY") or "").strip()


class UserSydneyBubbleAccessView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"user_id": request.user.pk, "access": has_sydney_bubble_access(request.user)})


class UserSydneyQuickChatView(APIView):
    """Compact Sydney readiness. Personal provider costs are not yet metered."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .founder_access import founder_authorized
        from .views import ai_enabled
        access=has_sydney_bubble_access(request.user)
        provider_ready=bool(ai_enabled() and (os.getenv("OPENAI_API_KEY") or "").strip())
        from .personal_metered_chat import status_for
        meter=status_for(request,access)
        reason="SYDNEY_ACCESS_REQUIRED" if not access else ("READY" if meter["chat_ready"] else (meter.get("meter_error") or ("PERSONAL_USAGE_LIMIT" if meter["meter_ready"] else "PERSONAL_USAGE_METERING_NOT_READY")))
        return Response({"user_id":request.user.pk,"access":access,"provider_ready":provider_ready if access else False,
            "history_available":bool(access and founder_authorized(request.user)), "quick_tasks_ready":access,"quick_brief_ready":access,"reason":reason,**meter},headers={"Cache-Control":"private, no-store"})

    def post(self, request):
        if not has_sydney_bubble_access(request.user):
            return Response({"detail":"Verified Sydney access is required."},status=403)
        from .sydney_quick_read import quick_task_intent, saved_tasks_today, quick_brief_intent, saved_daily_brief
        if quick_brief_intent(request.data.get("message")):
            try:answer=saved_daily_brief(request.user,request.data.get("time_zone"))
            except ValueError:return Response({"detail":"Choose your current local time zone."},status=400)
            except Exception:return Response({"detail":"Daily brief is temporarily unavailable. No message was sent to an AI provider."},status=503)
            return Response(answer,headers={"Cache-Control":"private, no-store"})
        if quick_task_intent(request.data.get("message")):
            try:answer=saved_tasks_today(request.user,request.data.get("time_zone"))
            except ValueError:return Response({"detail":"Choose your current local time zone."},status=400)
            except Exception:return Response({"detail":"Saved tasks are temporarily unavailable. No message was sent to an AI provider."},status=503)
            return Response(answer,headers={"Cache-Control":"private, no-store"})
        from .personal_metered_chat import metered_chat_response
        return metered_chat_response(request,request.data.get("message"))


class UserJarvisProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(product_payload(request.user))

    def patch(self, request):
        # Plan changes are server-owned; profile editing must not grant paid access.
        if "plan" in request.data:
            return Response({"detail": "Subscription plan is managed by billing."}, status=400)
        save_profile(request.user, request.data)
        AuditLog.objects.create(actor=request.user, action="sync_assistant.profile.updated", metadata={"fields": sorted(request.data.keys())})
        return Response(product_payload(request.user))


class UserJarvisCheckInView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        today = timezone.localdate().isoformat()
        AuditLog.objects.create(actor=request.user, action="sync_assistant.day.checked_in", metadata={"local_date": today})
        return Response({"local_date": today, "checked_in_at": timezone.now(), "product_name": "SYNC Assistant"})


class UserJarvisCheckOutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        today = timezone.localdate().isoformat()
        reason = str(request.data.get("reason") or "MANUAL")[:40]
        AuditLog.objects.create(actor=request.user, action="sync_assistant.day.checked_out", metadata={"local_date": today, "reason": reason})
        return Response({"local_date": today, "checked_out_at": timezone.now(), "reason": reason, "product_name": "SYNC Assistant"})


class UserJarvisCheckoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        # Historical tiers are not current offers. Keep this legacy endpoint
        # fail-closed until the canonical Sydney subscription and settlement
        # contract is independently verified. Do not create Stripe objects.
        plan = str(request.data.get("plan") or "").upper()
        if plan not in {*PRICE_ENV, "SYDNEY_PREMIUM"}:
            return Response({"detail":"Choose a paid assistant plan."}, status=400)
        return Response({"detail":"Sydney Premium checkout is pending verification."}, status=503)


class UserSyncAssistantLiveCheckoutView(APIView):
    """Compatibility endpoint: Live intelligence is no longer a separate purchase."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        _, profile = load_profile(request.user)
        if live_access(request.user, profile):
            save_profile(request.user, {"live": {"enabled": True}})
            return Response({
                "activated": True,
                "included_with_plan": True,
                "test_access": is_test_access(request.user),
                "profile": product_payload(request.user),
            })
        return Response({"detail": "Advanced assistant intelligence requires verified existing access; new Sydney Premium checkout is pending verification."}, status=403)


class UserJarvisPortalView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        billing, _ = UserBillingProfile.objects.get_or_create(user=request.user)
        secret = _stripe_secret()
        if not secret or not billing.stripe_customer_id:
            return Response({"detail": "No billing account is available yet."}, status=400)
        stripe.api_key = secret
        portal = stripe.billing_portal.Session.create(customer=billing.stripe_customer_id, return_url=f"{_frontend()}/upgrade?product=assistant")
        return Response({"url": portal.url})


class UserJarvisWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        secret = (os.getenv("STRIPE_JARVIS_WEBHOOK_SECRET") or "").strip()
        if not secret:
            return Response({"detail": "Webhook is not configured."}, status=503)
        try:
            event = stripe.Webhook.construct_event(request.body, request.headers.get("Stripe-Signature", ""), secret)
        except Exception:
            return Response(status=400)

        try:
            ledger, should_process = claim_stripe_event(event, endpoint="sync_assistant")
        except ValueError:
            return Response({"detail": "Stripe event id is missing."}, status=400)

        if not should_process:
            return Response({"received": True, "duplicate": True})

        try:
            event_type = event["type"]
            obj = event["data"]["object"]
            metadata = obj.get("metadata") or {}
            user_id = metadata.get("user_id") or obj.get("client_reference_id")
            if not user_id:
                mark_stripe_event_processed(ledger, ignored=True)
                return Response({"received": True})
            try:
                user = User.objects.get(id=user_id)
            except User.DoesNotExist:
                mark_stripe_event_processed(ledger, ignored=True)
                return Response({"received": True})

            legacy_live = metadata.get("sync_addon") == "LIVE" or metadata.get("sync_product") == "ASSISTANT_LIVE"
            if legacy_live:
                mark_stripe_event_processed(ledger, ignored=True)
                return Response({"received": True, "legacy_live": True})

            handled = False
            if event_type == "checkout.session.completed":
                billing, _ = UserBillingProfile.objects.get_or_create(user=user)
                billing.stripe_customer_id = obj.get("customer") or billing.stripe_customer_id
                plan = str(metadata.get("jarvis_plan") or "PERSONAL").upper()
                save_profile(user, {"plan": plan, "onboarding_complete": True, "live": {"enabled": True}})
                billing.stripe_subscription_id = obj.get("subscription") or billing.stripe_subscription_id
                billing.subscription_status = "active"
                AuditLog.objects.create(actor=user, action="sync_assistant.subscription.activated", metadata={"plan": plan})
                billing.save()
                handled = True

            if event_type in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
                status = str(obj.get("status") or "inactive")
                billing, _ = UserBillingProfile.objects.get_or_create(user=user)
                billing.subscription_status = status
                billing.stripe_subscription_id = obj.get("id") or billing.stripe_subscription_id
                billing.subscription_cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
                period_end = obj.get("current_period_end")
                if period_end:
                    billing.subscription_current_period_end = datetime.fromtimestamp(period_end, tz=dt_timezone.utc)
                billing.save()
                plan = str(metadata.get("jarvis_plan") or "").upper()
                expected_price = (os.getenv(PRICE_ENV[plan]) or "").strip() if plan in PRICE_ENV else ""
                record_subscription_evidence(event, user, expected_price)
                handled = True

            mark_stripe_event_processed(ledger, ignored=not handled)
            return Response({"received": True})
        except Exception as exc:
            mark_stripe_event_failed(ledger, exc)
            raise
