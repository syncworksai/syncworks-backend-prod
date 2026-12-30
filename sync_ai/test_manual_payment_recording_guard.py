from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from user_accounts.models import Business, BusinessMember, Invoice, InvoiceEvent, Ticket
from user_accounts.services.marketplace_payment_policy import pilot_platform_fee_preview_cents


class ManualPaymentRecordingGuardTests(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.owner = U.objects.create_user(username="manual-owner", role="SBO")
        self.customer = U.objects.create_user(username="manual-customer")
        self.tech = U.objects.create_user(username="manual-tech", role="EMPLOYEE")
        self.business = Business.objects.create(owner=self.owner, name="Manual payment fixture")
        BusinessMember.objects.create(business=self.business, user=self.tech, role="TECHNICIAN")
        self.invoice = self.make_invoice()
        self.auth(self.owner)

    def make_invoice(self):
        ticket = Ticket.objects.create(customer=self.customer, assigned_business=self.business, status=Ticket.Status.INVOICED)
        return Invoice.objects.create(ticket=ticket, total=Decimal("300.00"), status=Invoice.Status.SENT)

    def auth(self, user):
        self.client.force_authenticate(user)
        self.client.credentials(HTTP_X_BUSINESS_ID=str(self.business.pk))

    def record(self, data, invoice=None):
        invoice = invoice or self.invoice
        return self.client.post(f"/api/v1/sync-ai/business/invoices/{invoice.pk}/record-payment/", data, format="json")

    @patch("stripe.PaymentIntent.create", side_effect=AssertionError("No payment processor should be called"))
    def test_duplicate_partial_reference_does_not_double_record(self, no_stripe):
        data = {"source":"EXTERNAL_POS", "amount":"50.00", "reference":"POS-fixture-1", "idempotency_key":"fixture-retry-1"}
        first = self.record(data)
        self.assertEqual(first.status_code,200)
        self.assertEqual(first.data["payment_record_status"],"BUSINESS_REPORTED_NOT_PROCESSOR_VERIFIED")
        self.assertEqual(first.data["fee_preview_status"],"HELD_ENTITLEMENT_NOT_VERIFIED")
        self.assertIsNone(first.data["fee_preview_if_eligible_cents"])
        again = self.record(data)
        self.assertEqual(again.status_code,200)
        self.assertEqual(again.data["payment_record_status"],"ALREADY_RECORDED")
        self.assertEqual(again.data["recorded_receipt_id"],first.data["recorded_receipt_id"])
        self.assertEqual(self.record({**data,"amount":"60.00"}).status_code,409)
        self.assertEqual(self.record(data,invoice=self.make_invoice()).status_code,409)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid,Decimal("50.00"))
        self.assertEqual(InvoiceEvent.objects.filter(invoice=self.invoice,event_type="PAYMENT_RECORDED").count(),1)
        self.assertFalse(self.invoice.platform_fee_collected)
        self.assertFalse(no_stripe.called)

    def test_cash_receipt_key_and_replay_after_full_payment(self):
        self.assertEqual(self.record({"source":"CASH","amount":"300.00"}).status_code,400)
        data = {"source":"CASH","amount":"300.00","idempotency_key":"cash-fixture-retry"}
        first = self.record(data)
        self.assertEqual(first.status_code, 200, first.data)
        second = self.record(data)
        self.assertEqual(second.status_code,200)
        self.assertEqual(second.data["payment_record_status"],"ALREADY_RECORDED")
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.platform_fee_collected)
        self.assertEqual(self.invoice.amount_paid,Decimal("300.00"))
        self.assertEqual(self.invoice.events.get(event_type="PAID").external_reference,"recorded-receipt:cash-fixture-retry")

    def test_permissions_invalid_amount_and_card_details(self):
        self.auth(self.tech)
        self.assertEqual(self.record({"source":"CASH","amount":"5","reference":"cash-fixture"}).status_code,403)
        self.auth(self.owner)
        for amount in ("NaN","Infinity","-5","0","1.001","301"):
            self.assertEqual(self.record({"source":"EXTERNAL_POS","amount":amount,"reference":"POS-fixture-2"}).status_code,400)
        self.assertEqual(self.record({"source":"EXTERNAL_POS","amount":"5","reference":"1234567890123456"}).status_code,400)

    def test_existing_processor_record_requires_reconciliation(self):
        self.invoice.stripe_checkout_session_id = "cs_fixture_not_processed"
        self.invoice.save()
        denied = self.record({"source":"CASH","amount":"50","reference":"cash-fixture"})
        self.assertEqual(denied.status_code,409)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid,Decimal("0.00"))

    def test_policy_reference_math_is_only_a_hypothetical_preview(self):
        self.assertEqual(pilot_platform_fee_preview_cents(1500),15)
        self.assertEqual(pilot_platform_fee_preview_cents(500001),5000)
        self.assertEqual(pilot_platform_fee_preview_cents(0),0)

    def test_cash_app_receipt_is_recorded_only_with_reference(self):
        self.assertEqual(self.record({"source":"CASH_APP","amount":"15"}).status_code,400)
        result=self.record({"source":"CASH_APP","amount":"15","reference":"fictional-cashapp-1"})
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["payment_record_status"],"BUSINESS_REPORTED_NOT_PROCESSOR_VERIFIED")
        self.assertIsNone(result.data["fee_preview_if_eligible_cents"])


from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection, close_old_connections
from django.test import TransactionTestCase
from rest_framework.test import APIClient


@skipUnless(connection.vendor == "postgresql", "Requires disposable PostgreSQL row locks")
class ManualPaymentPostgresRaceTests(TransactionTestCase):
    def setUp(self):
        U=get_user_model()
        self.owner=U.objects.create_user(username="race-pay-owner",role="SBO")
        self.customer=U.objects.create_user(username="race-pay-customer")
        self.business=Business.objects.create(owner=self.owner,name="Synthetic race provider")
        ticket=Ticket.objects.create(customer=self.customer,assigned_business=self.business,status=Ticket.Status.INVOICED)
        self.invoice=Invoice.objects.create(ticket=ticket,total=Decimal("100.00"),status=Invoice.Status.SENT)

    def race(self, refs):
        barrier=Barrier(2)
        def submit(ref):
            close_old_connections()
            try:
                user=get_user_model().objects.get(pk=self.owner.pk)
                client=APIClient()
                client.force_authenticate(user)
                client.credentials(HTTP_X_BUSINESS_ID=str(self.business.pk))
                barrier.wait(timeout=10)
                result=client.post(f"/api/v1/sync-ai/business/invoices/{self.invoice.pk}/record-payment/",
                    {"source":"EXTERNAL_POS","amount":"60.00","reference":ref},format="json")
                return result.status_code
            finally:
                connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(submit,refs))

    def test_different_receipts_cannot_overcredit_invoice(self):
        self.assertEqual(sorted(self.race(["POS-race-a","POS-race-b"])),[200,400])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid,Decimal("60.00"))
        self.assertEqual(self.invoice.events.filter(event_type="PAYMENT_RECORDED").count(),1)

    def test_simultaneous_identical_receipts_record_once(self):
        self.assertEqual(sorted(self.race(["POS-race-identical","POS-race-identical"])),[200,200])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid,Decimal("60.00"))
        self.assertEqual(self.invoice.events.filter(event_type="PAYMENT_RECORDED").count(),1)
