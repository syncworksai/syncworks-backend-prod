from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from user_accounts.models import Business, PlatformBillingProfile
from user_accounts.models.platform_billing import MonthlyPlatformBill
from user_accounts.viewsets.platform_billing import _maybe_send_card_expiry_alerts


@override_settings(STRIPE_SECRET_KEY="sk_fixture_only", STRIPE_WEBHOOK_SECRET="whsec_fixture_only")
class LegacyBusinessBillingHoldTests(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.owner = U.objects.create_user(username="monthly-owner")
        self.business = Business.objects.create(name="Private billing synthetic",owner=self.owner)
        self.profile,_ = PlatformBillingProfile.objects.get_or_create(business=self.business)
        today=timezone.localdate()
        self.bill=MonthlyPlatformBill.objects.create(business=self.business,profile=self.profile,period_start=today,
            period_end=today,stripe_invoice_id="in_fixture",total_due_cents=4000)
        self.client.force_authenticate(self.owner)
        self.client.credentials(HTTP_X_BUSINESS_ID=str(self.business.pk))

    @patch("stripe.Customer.create",side_effect=AssertionError("No Stripe call"))
    @patch("stripe.checkout.Session.create",side_effect=AssertionError("No Stripe call"))
    @patch("stripe.Invoice.create",side_effect=AssertionError("No Stripe call"))
    def test_old_business_setup_and_monthly_create_are_held(self, invoice, checkout, customer):
        self.assertEqual(self.client.post("/api/v1/billing/setup-card/",{},format="json").status_code,409)
        self.assertEqual(self.client.post("/api/v1/billing/monthly/create/",{},format="json").status_code,409)
        self.assertFalse(invoice.called)
        self.assertFalse(checkout.called)
        self.assertFalse(customer.called)
        self.assertEqual(MonthlyPlatformBill.objects.count(),1)

    @patch("stripe.SetupIntent.retrieve",side_effect=AssertionError("No Stripe call"))
    @patch("user_accounts.viewsets.platform_billing.stripe.Webhook.construct_event")
    def test_old_webhooks_do_not_bind_card_mark_paid_or_lock(self, event, setup):
        def deliver(kind,obj):
            event.return_value={"type":kind,"data":{"object":obj}}
            return self.client.post("/api/v1/billing/webhook/",data=b"{}",content_type="application/json",HTTP_STRIPE_SIGNATURE="fixture")
        self.assertEqual(deliver("checkout.session.completed",{
            "mode":"setup","customer":"cus_fixture","setup_intent":"seti_fixture","metadata":{"business_id":str(self.business.id)}
        }).status_code,409)
        for kind in ("invoice.paid","invoice.payment_failed"):
            self.assertEqual(deliver(kind,{"id":"in_fixture"}).status_code,409)
        self.bill.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.bill.status,MonthlyPlatformBill.STATUS_DRAFT)
        self.assertFalse(self.profile.is_locked)
        self.assertFalse(self.profile.stripe_setup_complete)
        self.assertFalse(setup.called)

    @patch("user_accounts.viewsets.platform_billing._notify_user_ids")
    @patch("user_accounts.viewsets.platform_billing._create_platform_inbox_item")
    def test_expired_optional_card_notice_never_auto_locks(self, support, notify):
        self.profile.card_exp_month=1
        self.profile.card_exp_year=2020
        self.profile.save()
        _maybe_send_card_expiry_alerts(business=self.business,profile=self.profile,actor_user=self.owner)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_locked)
        self.assertTrue(self.profile.warned_expired)
