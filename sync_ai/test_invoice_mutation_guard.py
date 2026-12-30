from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from user_accounts.models import Business, BusinessMember, Invoice, InvoiceEvent, Ticket


class InvoiceMutationGuardTests(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.owner = U.objects.create_user(username="guard-owner", role="SBO")
        self.customer = U.objects.create_user(username="guard-customer")
        self.tech = U.objects.create_user(username="guard-tech", role="EMPLOYEE")
        self.accounting = U.objects.create_user(username="guard-accounting", role="EMPLOYEE")
        self.other = U.objects.create_user(username="guard-other", role="SBO")
        self.business = Business.objects.create(owner=self.owner, name="Guard business")
        self.other_business = Business.objects.create(owner=self.other, name="Unrelated")
        BusinessMember.objects.create(business=self.business, user=self.tech, role="TECHNICIAN")
        self.member = BusinessMember.objects.create(business=self.business, user=self.accounting, role="ACCOUNTING", can_manage_invoices=True)
        self.ticket = Ticket.objects.create(customer=self.customer, assigned_business=self.business, assigned_member=self.tech, status=Ticket.Status.COMPLETED)
        self.invoice = Invoice.objects.create(ticket=self.ticket, title="Original", total=Decimal("150.00"))
        self.route = reverse("invoices-detail", args=[self.invoice.id])

    def auth(self, user, business=None):
        self.client.force_authenticate(user)
        self.client.credentials(**({"HTTP_X_BUSINESS_ID": str(business.pk)} if business else {}))

    def test_customer_tech_unrelated_and_revoked_cannot_edit_invoice(self):
        for user, business in ((self.customer, None), (self.tech, self.business), (self.other, self.other_business)):
            self.auth(user, business)
            self.assertEqual(self.client.patch(self.route, {"title":"tamper"}, format="json").status_code, 403)
        self.member.can_manage_invoices = False
        self.member.save(update_fields=["can_manage_invoices"])
        self.auth(self.accounting, self.business)
        self.assertEqual(self.client.patch(self.route, {"title":"tamper"}, format="json").status_code, 403)

    def test_authorized_draft_metadata_and_payment_rejection(self):
        for user in (self.owner, self.accounting):
            self.auth(user, self.business)
            response = self.client.patch(self.route, {"title":"Edited", "due_date":"2027-01-05", "payment_method":"CASH"}, format="json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["title"], "Edited")
            self.assertEqual(self.client.patch(self.route, {"amount_paid":"150.00", "status":"PAID"}, format="json").status_code, 403)
            self.assertEqual(self.client.patch(self.route, {"stripe_payment_intent_id":"pi_fake"}, format="json").status_code, 403)
            self.assertEqual(self.client.delete(self.route).status_code, 405)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("0.00"))
        self.assertEqual(self.invoice.status, Invoice.Status.DRAFT)
        self.assertFalse(self.invoice.stripe_payment_intent_id)
        self.assertEqual(InvoiceEvent.objects.filter(invoice=self.invoice, event_type="UPDATED").count(), 2)
        self.invoice.status = Invoice.Status.SENT
        self.invoice.save()
        self.assertEqual(self.client.patch(self.route, {"title":"too late"}, format="json").status_code, 409)

    def test_customer_cannot_mark_ticket_payment(self):
        self.auth(self.customer)
        response = self.client.patch(reverse("tickets-detail", args=[self.ticket.pk]), {"status":"PAID", "cash_confirmed_at":"2027-01-01T00:00:00Z"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.cash_confirmed_at)
        self.assertEqual(self.ticket.status, Ticket.Status.COMPLETED)


    def test_manual_status_cannot_fabricate_invoice_issue_or_paid(self):
        self.auth(self.owner,self.business)
        route=f"/api/v1/tickets/{self.ticket.pk}/set-status/"
        for state in ("PAID","INVOICED"):
            self.assertEqual(self.client.post(route,{"status":state},format="json").status_code,403)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status,Ticket.Status.COMPLETED)
        self.assertIsNone(self.ticket.paid_at)
        self.assertIsNone(self.ticket.invoiced_at)
