from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from user_accounts.models import Business, BusinessMember, Invoice, InvoiceAutomationSettings, Ticket


class InvoiceTaxReviewTests(APITestCase):
    def setUp(self):
        U=get_user_model()
        self.owner=U.objects.create_user(username="tax-owner",role="SBO")
        self.customer=U.objects.create_user(username="tax-customer")
        self.tech=U.objects.create_user(username="tax-tech",role="EMPLOYEE")
        self.operator=U.objects.create_user(username="tax-operator",role="EMPLOYEE")
        self.business=Business.objects.create(owner=self.owner,name="Fictional taxi provider")
        BusinessMember.objects.create(business=self.business,user=self.tech,role="TECHNICIAN")
        BusinessMember.objects.create(business=self.business,user=self.operator,role="ACCOUNTING",can_manage_invoices=True)
        self.ticket=Ticket.objects.create(customer=self.customer,assigned_business=self.business,
            assigned_member=self.tech,status=Ticket.Status.COMPLETED,total_amount_cents=10000)
        self.invoice=Invoice.objects.create(ticket=self.ticket,title="Fictional taxi fare",subtotal=Decimal("100"),total=Decimal("100"))
        self.auth(self.owner)

    def auth(self,user):
        self.client.force_authenticate(user)
        self.client.credentials(HTTP_X_BUSINESS_ID=str(self.business.pk))

    def action(self,action,data=None,invoice=None):
        return self.client.post(f"/api/v1/sync-ai/business/invoices/{(invoice or self.invoice).pk}/{action}/",data or {},format="json")

    @patch("user_accounts.viewsets.invoice_experience._notify_customer")
    def test_explicit_tax_review_required_and_changing_draft_reopens_review(self, notify):
        self.assertEqual(self.action("send").status_code,409)
        self.assertFalse(notify.called)
        unconfirmed={"treatment":"NON_TAXABLE","tax":"0.00","reference":"merchant fixture"}
        self.assertEqual(self.action("review-tax",unconfirmed).status_code,400)
        result=self.action("review-tax",{"confirmed":True,"treatment":"TAXABLE","tax":"5.00","reference":"Synthetic merchant confirmation"})
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data["tax_review_status"],"BUSINESS_REVIEWED")
        self.assertEqual(result.data["total"],"105.00")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status,Invoice.Status.DRAFT)
        self.assertEqual(self.invoice.amount_paid,Decimal("0.00"))
        self.assertFalse(notify.called)
        self.invoice.title="Modified service scope"
        self.invoice.save()
        self.assertEqual(self.action("send").status_code,409)
        self.assertEqual(self.action("review-tax",{"confirmed":True,"treatment":"TAXABLE","tax":"5.00","reference":"Reconfirmed synthetic basis"}).status_code,200)
        self.assertEqual(self.action("send").status_code,200)
        self.assertEqual(notify.call_count,1)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status,Invoice.Status.SENT)
        self.assertEqual(self.invoice.amount_paid,Decimal("0.00"))

    @patch("user_accounts.viewsets.invoice_experience._notify_customer")
    def test_legacy_auto_send_setting_cannot_skip_tax_review(self,notify):
        self.invoice.delete()
        InvoiceAutomationSettings.objects.update_or_create(business=self.business,defaults={"auto_send_invoices":True})
        result=self.client.post(f"/api/v1/sync-ai/business/invoices/from-ticket/{self.ticket.pk}/",{},format="json")
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(result.data["status"],Invoice.Status.DRAFT)
        self.assertEqual(result.data["tax_review_status"],"REVIEW_REQUIRED")
        self.assertFalse(notify.called)

    def test_technician_cannot_review_or_use_generic_send(self):
        self.auth(self.tech)
        self.assertEqual(self.action("review-tax",{"confirmed":True,"treatment":"NON_TAXABLE","tax":"0","reference":"fictional"}).status_code,403)
        response=self.client.post(f"/api/v1/tickets/{self.ticket.pk}/send_invoice/",{"invoice_id":self.invoice.pk},format="json")
        self.assertIn(response.status_code,(403,404))
        self.auth(self.operator)
        review=self.action("review-tax",{"confirmed":True,"treatment":"NON_TAXABLE","tax":"0","reference":"fictional verified tax reason"})
        self.assertEqual(review.status_code,200)
        self.assertEqual(review.data["tax_review_status"],"BUSINESS_REVIEWED")
