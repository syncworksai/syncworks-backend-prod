"""Isolated fictional pilot lifecycle. No real email, checkout or settlement."""
import hashlib
import hmac
import json
import re
import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from user_accounts.models import Invoice, InvoiceEvent, Notification, ServiceCategory, Ticket
from user_accounts.services.marketplace_payment_policy import pilot_platform_fee_preview_cents


@override_settings(
    AUTH_VERIFICATION_BYPASS_EMAILS=[],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    STRIPE_SECRET_KEY="sk_test_fictional_pilot_only",
    # Test-only fixture remains compatible with the independent #395 gate.
    STRIPE_INVOICE_TEST_CHECKOUT_ENABLED=True,
    STRIPE_IS_LIVE_MODE=False,
    STRIPE_INVOICE_WEBHOOK_SECRET="whsec_fictional_pilot_only",
    PLATFORM_BASE_URL="https://example.test",
)
class PilotReviewEndToEndTests(APITestCase):
    def _register(self, name):
        client = APIClient()
        email = f"{name}@example.test"
        response = client.post("/api/v1/auth/email/start-verification/",
                               {"email": email, "purpose": "REGISTER"}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(mail.outbox[-1].to, [email])
        match = re.search(r"(?m)^\d{6}$", mail.outbox[-1].body)
        self.assertIsNotNone(match)
        verification = client.post("/api/v1/auth/email/verify-code/",
                                   {"challenge_id": response.data["challenge_id"], "code": match.group(0)}, format="json")
        self.assertEqual(verification.status_code, 200, verification.data)
        self.assertTrue(verification.data["verified"])
        registered = client.post("/api/v1/auth/register/", {
            "email": email, "username": name, "first_name": "Synthetic", "last_name": "Pilot",
            "password": "SyntheticStrongPassword123!", "confirm_password": "SyntheticStrongPassword123!",
            "registration_proof": verification.data["registration_proof"],
        }, format="json")
        self.assertEqual(registered.status_code, 201, registered.data)
        self.assertTrue(registered.data["user"]["email_verified"])
        client.credentials(HTTP_AUTHORIZATION=f"Token {registered.data['token']}")
        return client, registered.data["user"]["id"]

    @patch("user_accounts.viewsets.invoice_checkout.stripe.checkout.Session.retrieve")
    @patch("user_accounts.viewsets.invoice_checkout.stripe.checkout.Session.create")
    def test_registered_marketplace_request_to_simulated_card_receipt(self, create, retrieve):
        customer, customer_id = self._register("fictional-pilot-customer")
        provider, _ = self._register("fictional-pilot-provider")
        outsider, _ = self._register("fictional-pilot-outsider")
        category = ServiceCategory.objects.create(name="Fictional inspection", key="fictional-pilot-inspection", is_active=True)
        business = provider.post("/api/v1/me/businesses/create/", {
            "name": "Fictional Pilot Services", "base_zip": "36117",
            "services_offered": [category.pk], "accepts_marketplace_tickets": True,
        }, format="json")
        self.assertEqual(business.status_code, 201, business.data)
        scope = {"HTTP_X_BUSINESS_ID": str(business.data["business_id"])}
        payload = {
            "category": category.pk, "title": "Fictional inspection project",
            "service_zip": "36117", "is_marketplace": True,
        }
        key = str(uuid4())
        created = customer.post("/api/v1/service-requests/", payload,
                                HTTP_IDEMPOTENCY_KEY=key, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        ticket_id = created.data["ticket_id"]
        retry = customer.post("/api/v1/service-requests/", payload,
                              HTTP_IDEMPOTENCY_KEY=key, format="json")
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.data["ticket_id"], ticket_id)
        self.assertEqual(Ticket.objects.filter(customer_id=customer_id).count(), 1)
        detail = f"/api/v1/tickets/{ticket_id}/"
        self.assertIn(outsider.get(detail).status_code, (403, 404))
        for action, expected in (("accept", "ACCEPTED"), ("start", "IN_PROGRESS"), ("complete", "COMPLETED")):
            response = provider.post(detail + action + "/", {}, format="json", **scope)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["status"], expected)
            self.assertEqual(customer.get(detail).data["status"], expected)
        # Review-only arithmetic tests the newly requested cap at above-cap principal.
        # This is separate from the existing invoice API; its current fee-settlement
        # implementation is NOT validated by this fictional payment test.
        self.assertEqual(pilot_platform_fee_preview_cents(600000), 5000)
        invoice = provider.post(detail + "create_invoice/", {
            "title": "Fictional inspection", "subtotal": "6000.00", "tax": "0.00", "payment_method": "CARD",
        }, format="json", **scope)
        self.assertEqual(invoice.status_code, 201, invoice.data)
        invoice_id = invoice.data["id"]
        review = provider.post(f"/api/v1/sync-ai/business/invoices/{invoice_id}/review-tax/", {"confirmed":True,"treatment":"NON_TAXABLE","tax":"0.00","reference":"Fictional review"}, format="json", **scope)
        self.assertEqual(review.status_code,200,review.data)
        issue = provider.post(f"/api/v1/sync-ai/business/invoices/{invoice_id}/send/", {}, format="json", **scope)
        self.assertEqual(issue.status_code, 200, issue.data)
        self.assertEqual(customer.get(detail).data["status"], "INVOICED")
        self.assertTrue(Notification.objects.filter(recipient_id=customer_id, data__invoice_id=invoice_id).exists())
        checkout_url = f"/api/v1/billing/invoices/{invoice_id}/checkout/"
        self.assertEqual(outsider.post(checkout_url, {}, format="json").status_code, 403)
        create.assert_not_called()
        create.return_value = SimpleNamespace(id="cs_test_fictional_pilot", url="https://example.test/fictional-checkout")
        checkout = customer.post(checkout_url, {}, format="json")
        self.assertEqual(checkout.status_code, 409, checkout.data)
        self.assertEqual(checkout.data["status"], "REVIEW_ONLY")
        historical_invoice = Invoice.objects.get(pk=invoice_id)
        self.assertEqual(historical_invoice.status, Invoice.Status.SENT)
        self.assertFalse(historical_invoice.stripe_checkout_session_id)
        create.assert_not_called()
        retrieve.assert_not_called()
        # Reconcile a synthetic provider session that existed before review-only hold.
        historical_invoice.stripe_checkout_session_id = "cs_test_fictional_pilot"
        historical_invoice.save(update_fields=["stripe_checkout_session_id"])

        # Exercise actual Stripe signature verification with a fictional secret
        # and in-memory webhook event, not the Stripe service. Wrong signature,
        # wrong session, wrong amount and replay must not mark an unpaid invoice.
        webhook = APIClient()
        def deliver(session_id, amount, signature_ok=True):
            event = {"id": "evt_fictional_pilot", "object": "event", "type": "checkout.session.completed", "livemode": False,
                     "data": {"object": {"id": session_id, "object": "checkout.session", "currency": "usd",
                                         "amount_total": amount, "payment_status": "paid",
                                         "payment_intent": "pi_test_fictional_pilot",
                                         "metadata": {"invoice_id": str(invoice_id)}}}}
            body = json.dumps(event).encode()
            timestamp = str(int(time.time()))
            digest = hmac.new(b"whsec_fictional_pilot_only", timestamp.encode() + b"." + body,
                              hashlib.sha256).hexdigest()
            signature = f"t={timestamp},v1={digest if signature_ok else '0' * 64}"
            return webhook.post("/api/v1/billing/invoices/webhook/", body,
                                content_type="application/json", HTTP_STRIPE_SIGNATURE=signature)
        amount_due = int(historical_invoice.total * 100)
        self.assertEqual(deliver("cs_test_fictional_pilot", amount_due, False).status_code, 400)
        self.assertEqual(deliver("cs_test_wrong", amount_due).data.get("ignored"), "session_mismatch")
        self.assertEqual(deliver("cs_test_fictional_pilot", amount_due - 1).data.get("ignored"), "amount_or_currency_mismatch")
        self.assertEqual(Invoice.objects.get(pk=invoice_id).status, Invoice.Status.SENT)
        paid = deliver("cs_test_fictional_pilot", amount_due)
        self.assertEqual(paid.status_code, 200, paid.data)
        self.assertEqual(Invoice.objects.get(pk=invoice_id).status, Invoice.Status.PAID)
        self.assertEqual(customer.get(detail).data["status"], "PAID")
        self.assertEqual(deliver("cs_test_fictional_pilot", amount_due).data.get("ignored"), "invoice_not_payable")
        self.assertEqual(InvoiceEvent.objects.filter(invoice_id=invoice_id, event_type=InvoiceEvent.EventType.PAID).count(), 1)
        create.assert_not_called()
        retrieve.assert_not_called()
