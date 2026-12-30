from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from user_accounts.models import Business, BusinessMember, CashFeeInvoice, PlatformBillingProfile
from user_accounts.services.cash_fee_billing import generate_monthly_cash_fee_invoices, mark_overdue_cash_fee_invoices
from user_accounts.services.cash_fee_collection import charge_cash_fee_invoice, collect_open_cash_fee_invoices
from user_accounts.services.cash_fee_locks import enforce_overdue_cash_fee_locks
from user_accounts.services.legacy_cash_fee_hold import LegacyCashFeeHold


class LegacyCashFeeHoldTests(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.owner = U.objects.create_user(username="hold-owner")
        self.accounting = U.objects.create_user(username="hold-finance")
        self.tech = U.objects.create_user(username="hold-tech")
        self.admin = U.objects.create_user(username="hold-admin", is_platform_admin=True)
        self.other = U.objects.create_user(username="hold-other")
        self.business = Business.objects.create(owner=self.owner, name="Synthetic cash fee")
        BusinessMember.objects.create(business=self.business, user=self.accounting, role="ACCOUNTING", can_view_financials=True)
        BusinessMember.objects.create(business=self.business, user=self.tech, role="TECHNICIAN")
        self.profile, _ = PlatformBillingProfile.objects.get_or_create(business=self.business)
        self.invoice = CashFeeInvoice.objects.create(business=self.business, amount_cents=5000,
            due_date=timezone.localdate()-timedelta(days=120), status=CashFeeInvoice.Status.OPEN)
        self.base = "/api/v1/cash-fee-invoices/"

    @patch("stripe.PaymentIntent.create", side_effect=AssertionError("Payment call prohibited"))
    def test_every_legacy_write_is_held_even_for_platform_admin(self, processor):
        self.client.force_authenticate(self.admin)
        for path in ("generate-previous-month/", "collect-open/", f"{self.invoice.id}/collect/",
                     f"{self.invoice.id}/mark-paid/", f"{self.invoice.id}/void/", f"{self.invoice.id}/reopen/"):
            result = self.client.post(self.base+path, {}, format="json")
            self.assertEqual(result.status_code,409)
        self.assertEqual(self.client.patch(self.base+f"{self.invoice.id}/",{"status":"PAID"},format="json").status_code,409)
        for fn in (generate_monthly_cash_fee_invoices, mark_overdue_cash_fee_invoices,
                   collect_open_cash_fee_invoices, enforce_overdue_cash_fee_locks,
                   lambda: charge_cash_fee_invoice(inv=self.invoice)):
            with self.assertRaises(LegacyCashFeeHold):
                fn()
        self.invoice.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.invoice.status,CashFeeInvoice.Status.OPEN)
        self.assertFalse(self.profile.is_locked)
        self.assertFalse(processor.called)

    def test_existing_records_remain_readable_only_for_authorized_finance(self):
        for user in (self.owner,self.accounting,self.admin):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.base+f"{self.invoice.id}/").status_code,200)
        for user in (self.tech,self.other):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.base+f"{self.invoice.id}/").status_code,404)
