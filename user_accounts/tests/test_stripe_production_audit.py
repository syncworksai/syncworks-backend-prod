from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from user_accounts.models import Business, PlatformBillingProfile, User, UserBillingProfile


@override_settings(STRIPE_SECRET_KEY="sk_test_123", STRIPE_WEBHOOK_SECRET="whsec_test")
class TestStripeWebhookUserSubscriptions(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="stripe-user@test.com",
            email="stripe-user@test.com",
            password="Password123!",
            role="CUSTOMER",
        )

    @patch("user_accounts.viewsets.platform_billing.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.platform_billing.stripe.Webhook.construct_event")
    def test_checkout_session_completed_subscription_updates_user_profile(self, mock_construct, mock_sub_retrieve):
        mock_construct.return_value = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "mode": "subscription",
                    "customer": "cus_user_123",
                    "subscription": "sub_user_123",
                    "metadata": {"user_id": str(self.user.id), "scope": "user"},
                }
            },
        }
        mock_sub_retrieve.return_value = {
            "id": "sub_user_123",
            "status": "active",
            "cancel_at_period_end": False,
            "current_period_end": int(timezone.now().timestamp()) + 3600,
        }

        response = self.client.post(
            "/api/v1/stripe/webhook/",
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        self.assertEqual(response.status_code, 200)
        prof = UserBillingProfile.objects.get(user=self.user)
        self.assertEqual(prof.stripe_customer_id, "cus_user_123")
        self.assertEqual(prof.stripe_subscription_id, "sub_user_123")
        self.assertEqual(prof.subscription_status, "active")

    @patch("user_accounts.viewsets.platform_billing.stripe.Webhook.construct_event")
    def test_customer_subscription_updated_updates_user_profile(self, mock_construct):
        prof = UserBillingProfile.objects.create(
            user=self.user,
            stripe_customer_id="cus_user_abc",
            stripe_subscription_id="sub_old",
            subscription_status="incomplete",
        )
        mock_construct.return_value = {
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_new",
                    "customer": "cus_user_abc",
                    "status": "trialing",
                    "cancel_at_period_end": False,
                    "current_period_end": int(timezone.now().timestamp()) + 7200,
                }
            },
        }

        response = self.client.post(
            "/api/v1/stripe/webhook/",
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        self.assertEqual(response.status_code, 200)
        prof.refresh_from_db()
        self.assertEqual(prof.stripe_subscription_id, "sub_new")
        self.assertEqual(prof.subscription_status, "trialing")


class TestSubscriptionCancelFlow(APITestCase):
    @override_settings(STRIPE_SECRET_KEY="sk_test_123")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_business_cancel_subscription_does_not_crash_on_period_end(self, mock_modify, mock_retrieve):
        owner = User.objects.create_user(
            username="owner@test.com",
            email="owner@test.com",
            password="Password123!",
            role="SBO",
        )
        token = Token.objects.create(user=owner)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

        biz = Business.objects.create(name="Stripe Biz", owner=owner)
        prof, _ = PlatformBillingProfile.objects.get_or_create(business=biz)
        prof.stripe_subscription_id = "sub_biz_123"
        prof.stripe_customer_id="cus_biz_123"
        prof.subscription_status = "active"
        prof.save(update_fields=["stripe_subscription_id","stripe_customer_id", "subscription_status"])
        mock_retrieve.return_value={"id":"sub_biz_123","customer":"cus_biz_123","status":"active","cancel_at_period_end":False}

        mock_modify.return_value = {
            "id":"sub_biz_123","customer":"cus_biz_123",
            "cancel_at_period_end": True,
            "status": "active",
            "current_period_end": int(timezone.now().timestamp()) + 1800,
        }

        response = self.client.post(
            "/api/v1/billing/subscription/cancel/",
            {"scope":"business","business_id":biz.id,"expected_subscription_id":"sub_biz_123","confirm_cancel_at_period_end":True,"cancel_entire_subscription":True},
            format="json",
            HTTP_X_BUSINESS_ID=str(biz.id),
        )

        self.assertEqual(response.status_code, 200)

class TestApprovedSubscriptionPriceMapping(APITestCase):
    @override_settings(STRIPE_PRICE_ID_FINANCE="price_synthetic", STRIPE_PRODUCT_ID_FINANCE="prod_synthetic", STRIPE_IS_LIVE_MODE=False)
    @patch("user_accounts.viewsets.subscriptions.stripe.Price.retrieve")
    def test_exact_price_and_product_required(self, retrieve):
        from user_accounts.viewsets.subscriptions import _resolve_price_id_for_module
        good={"id":"price_synthetic","active":True,"livemode":False,"product":{"id":"prod_synthetic","active":True,"livemode":False},"currency":"usd","unit_amount":999,"billing_scheme":"per_unit","recurring":{"interval":"month","interval_count":1,"usage_type":"licensed"}}
        retrieve.return_value=good
        self.assertEqual(_resolve_price_id_for_module("FINANCE"),"price_synthetic")
        for changed in [{"unit_amount":99},{"currency":"eur"},{"livemode":True},{"active":False},{"product":{"id":"prod_wrong","active":True,"livemode":False}},{"recurring":{"interval":"year","interval_count":1,"usage_type":"licensed"}}]:
            retrieve.return_value={**good,**changed}
            with self.assertRaises(ValueError):
                _resolve_price_id_for_module("FINANCE")

    @override_settings(STRIPE_MODULE_CHECKOUT_ENABLED=False)
    @patch("user_accounts.viewsets.subscriptions.stripe.checkout.Session.create")
    @patch("user_accounts.viewsets.subscriptions.stripe.Customer.create")
    def test_unreleased_checkout_has_no_external_calls(self, create_customer, create_session):
        user=User.objects.create_user(username="synthetic-checkout@test.com",email="synthetic-checkout@test.com",password="Password123!",role="CUSTOMER")
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")
        result=self.client.post("/api/v1/billing/subscription/subscribe/",{"modules":["FINANCE"]},format="json")
        self.assertEqual(result.status_code,503)
        create_customer.assert_not_called()
        create_session.assert_not_called()


    @override_settings(STRIPE_MODULE_CHECKOUT_ENABLED=True, STRIPE_SECRET_KEY="sk_test_synthetic", PLATFORM_BASE_URL="https://example.invalid")
    @patch("user_accounts.viewsets.subscriptions.stripe.Price.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.checkout.Session.create")
    @patch("user_accounts.viewsets.subscriptions.stripe.Customer.create")
    def test_business_plans_held_even_if_generic_checkout_enabled(self, customer, session, retrieve):
        user = User.objects.create_user(username="business-pricing@test.com", email="business-pricing@test.com", password="Password123!", role="CUSTOMER")
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")
        for key in ("SBO", "LEADS", "SBO_FLAT"):
            with self.subTest(key=key):
                result = self.client.post("/api/v1/billing/subscription/subscribe/", {"modules": [key]}, format="json")
                self.assertEqual(result.status_code, 503)
        customer.assert_not_called()
        session.assert_not_called()
        retrieve.assert_not_called()

    def test_business_plan_catalog(self):
        from user_accounts.services.business_plan_catalog import BUSINESS_PLANS, BUSINESS_CHECKOUT_RELEASED
        self.assertFalse(BUSINESS_CHECKOUT_RELEASED)
        self.assertEqual(BUSINESS_PLANS["LEADS"].monthly_cents, 2995)
        self.assertEqual(BUSINESS_PLANS["SBO"].monthly_cents, 4995)
        self.assertEqual(BUSINESS_PLANS["SBO_FLAT"].monthly_cents, 9995)
        for key in ("LEADS", "SBO"):
            self.assertEqual(BUSINESS_PLANS[key].introductory_monthly_cents, 1995)
            self.assertEqual(BUSINESS_PLANS[key].introductory_months, 12)
        self.assertIsNone(BUSINESS_PLANS["SBO_FLAT"].introductory_monthly_cents)
        self.assertEqual(BUSINESS_PLANS["SBO"].fee_basis_points, 100)
        self.assertEqual(BUSINESS_PLANS["SBO"].fee_cap_cents, 5000)
        self.assertEqual(BUSINESS_PLANS["LEADS"].fee_basis_points, 0)
        self.assertEqual(BUSINESS_PLANS["SBO_FLAT"].fee_basis_points, 0)
