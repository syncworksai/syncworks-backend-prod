from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase, APIRequestFactory

from user_accounts.models import Business, BusinessMember, Invoice, InvoiceLineItem, Ticket
from user_accounts.serializers.tickets import InvoiceSerializer, TicketSerializer


class InvoiceCostPrivacyTests(APITestCase):
    fields = {"unit_cost", "line_cost_total", "line_profit_total", "line_margin_pct"}

    def setUp(self):
        U = get_user_model()
        self.owner = U.objects.create_user(username="cost-owner", role="SBO")
        self.customer = U.objects.create_user(username="cost-customer")
        self.accounting = U.objects.create_user(username="cost-accounting", role="EMPLOYEE")
        self.technician = U.objects.create_user(username="cost-technician", role="EMPLOYEE")
        self.stranger = U.objects.create_user(username="cost-other", role="SBO")
        self.business = Business.objects.create(owner=self.owner, name="Private cost test")
        self.other = Business.objects.create(owner=self.stranger, name="Other business")
        BusinessMember.objects.create(business=self.business, user=self.accounting, role="ACCOUNTING", can_view_financials=True, can_manage_invoices=True)
        BusinessMember.objects.create(business=self.business, user=self.technician, role="TECHNICIAN")
        self.ticket = Ticket.objects.create(customer=self.customer, assigned_business=self.business, assigned_member=self.technician, status=Ticket.Status.INVOICED)
        self.invoice = Invoice.objects.create(ticket=self.ticket, subtotal=Decimal("15.00"), total=Decimal("15.00"), status=Invoice.Status.SENT)
        InvoiceLineItem.objects.create(invoice=self.invoice, name="Replacement part", quantity=Decimal("1"), unit_price=Decimal("15.00"), unit_cost=Decimal("8.00"))
        self.factory = APIRequestFactory()

    def auth(self, user, business=None):
        self.client.force_authenticate(user)
        self.client.credentials(**({"HTTP_X_BUSINESS_ID": str(business.pk)} if business else {}))

    def assert_cost_visibility(self, invoice, visible):
        item = invoice["line_items"][0]
        self.assertEqual(Decimal(item["unit_price"]), Decimal("15.00"))
        self.assertEqual(Decimal(item["line_subtotal"]), Decimal("15.00"))
        self.assertEqual(self.fields.intersection(item), self.fields if visible else set())
        if visible:
            self.assertEqual(Decimal(item["unit_cost"]), Decimal("8.00"))
            self.assertEqual(Decimal(item["line_profit_total"]), Decimal("7.00"))

    def test_unscoped_serialization_is_private(self):
        self.assert_cost_visibility(InvoiceSerializer(self.invoice).data, False)

    def test_customer_center_and_standalone_and_nested_are_private(self):
        self.auth(self.customer)
        center = self.client.get("/api/v1/sync-ai/customer/invoices/")
        self.assertEqual(center.status_code, 200)
        self.assert_cost_visibility(center.data["results"][0], False)
        response = self.client.get(reverse("invoices-detail", args=[self.invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.assert_cost_visibility(response.data, False)
        # The nested serializer is the same path used by TicketViewSet.
        request = self.factory.get("/?scope=customer")
        request.user = self.customer
        # TicketSerializer expects DRF query_params.
        from rest_framework.request import Request
        drf_request = Request(request)
        drf_request.user = self.customer
        self.assert_cost_visibility(TicketSerializer(self.ticket, context={"request": drf_request}).data["latest_invoice"], False)

    def test_owner_and_financial_member_have_business_costs(self):
        for user in (self.owner, self.accounting):
            self.auth(user, self.business)
            response = self.client.get(f"/api/v1/sync-ai/business/invoices/{self.invoice.id}/")
            self.assertEqual(response.status_code, 200)
            self.assert_cost_visibility(response.data, True)

    def test_assigned_tech_and_unrelated_business_cannot_get_costs(self):
        self.auth(self.technician, self.business)
        response = self.client.get(reverse("invoices-detail", args=[self.invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.assert_cost_visibility(response.data, False)
        self.auth(self.stranger, self.other)
        response = self.client.get(reverse("invoices-detail", args=[self.invoice.pk]))
        self.assertIn(response.status_code, (403, 404))
        response = self.client.get(f"/api/v1/sync-ai/business/invoices/{self.invoice.id}/")
        self.assertIn(response.status_code, (403, 404))
