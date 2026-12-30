from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection, close_old_connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate
from user_accounts.models import AuditLog, Business, BusinessMember, ServiceCategory, ServiceRequest, Ticket, User
from user_accounts.models.roles import Roles
from user_accounts.viewsets.customer_satisfaction import (
    ACTION, LIFECYCLE_ACTION, TicketCustomerSatisfactionAPIView, BusinessSatisfactionAPIView,
)


class SatisfactionFixture:
    def setup_records(self):
        self.customer=User.objects.create_user(username="csat-customer",role=Roles.CUSTOMER)
        self.other=User.objects.create_user(username="csat-other",role=Roles.CUSTOMER)
        self.owner=User.objects.create_user(username="csat-owner",role=Roles.SBO)
        self.employee=User.objects.create_user(username="csat-employee",role=User.ROLE_EMPLOYEE)
        self.business=Business.objects.create(owner=self.owner,name="Fictional CSAT company")
        BusinessMember.objects.create(business=self.business,user=self.employee,is_active=True)
        self.category=ServiceCategory.objects.create(name="Synthetic service",key="csat-synthetic")
        self.factory=APIRequestFactory()
        self.view=TicketCustomerSatisfactionAPIView.as_view()
        self.aggregate=BusinessSatisfactionAPIView.as_view()

    def ticket(self, *, status=Ticket.Status.COMPLETED, event=True, business=None, visible=True, service_match=True):
        b=business or self.business
        sr=ServiceRequest.objects.create(customer=self.customer,category=self.category,title="Synthetic completed service")
        ticket=Ticket.objects.create(customer=self.customer,service_request=sr,assigned_business=b,
            category=self.category,status=status,completed_at=timezone.now() if status==Ticket.Status.COMPLETED else None,
            customer_visible=visible)
        if event:
            AuditLog.objects.create(actor=self.owner,action=LIFECYCLE_ACTION,metadata={
                "ticket_id":ticket.pk,"event":"completed","business_id":b.pk,
                "service_id":self.category.pk if service_match else self.category.pk+1000,
                "service_request_id":sr.pk,"new_status":Ticket.Status.COMPLETED,
            })
        return ticket

    def request(self, method, actor, ticket, data=None):
        req=getattr(self.factory,method)(f"/tickets/{ticket.pk}/satisfaction/",data or {},format="json")
        force_authenticate(req,user=actor)
        return self.view(req,ticket_id=ticket.pk)

    def report(self, actor):
        req=self.factory.get("/business-kpis/satisfaction/",HTTP_X_BUSINESS_ID=str(self.business.pk))
        force_authenticate(req,user=actor)
        return self.aggregate(req)


class CustomerSatisfactionTests(SatisfactionFixture, TestCase):
    def setUp(self):
        self.setup_records()

    def test_owner_visible_completed_exact_service_and_idempotency(self):
        ticket=self.ticket()
        for actor in (self.other,self.owner,self.employee):
            self.assertEqual(self.request("get",actor,ticket).status_code,404)
            self.assertEqual(self.request("post",actor,ticket,{"rating":5}).status_code,404)
        initial=self.request("get",self.customer,ticket)
        self.assertEqual(initial.data,{"ticket_id":ticket.id,"eligible":True,"submitted":False,"rating":None})
        for invalid in ({"rating":True},{"rating":"5"},{"rating":0},{"rating":6},{"rating":4,"business_id":self.business.id},{"rating":4,"comment":"private"}):
            self.assertEqual(self.request("post",self.customer,ticket,invalid).status_code,400)
        r=self.request("post",self.customer,ticket,{"rating":4})
        self.assertEqual(r.status_code,201)
        self.assertEqual(r.data,{"ticket_id":ticket.id,"eligible":False,"submitted":True,"rating":4})
        self.assertEqual(self.request("post",self.customer,ticket,{"rating":4}).status_code,200)
        self.assertEqual(self.request("post",self.customer,ticket,{"rating":5}).status_code,409)
        self.assertEqual(AuditLog.objects.filter(action=ACTION,metadata__ticket_id=ticket.id).count(),1)
        self.assertEqual(ticket.messages.count(),0)
        self.assertEqual(Ticket.objects.get(pk=ticket.pk).status,Ticket.Status.COMPLETED)

    def test_no_history_or_wrong_service_or_active_or_hidden_denied(self):
        for ticket in (
            self.ticket(event=False),self.ticket(service_match=False),
            self.ticket(status=Ticket.Status.IN_PROGRESS),
        ):
            self.assertFalse(self.request("get",self.customer,ticket).data["eligible"])
            self.assertEqual(self.request("post",self.customer,ticket,{"rating":4}).status_code,409)
        wrong_provider=self.ticket()
        wrong=Business.objects.create(owner=self.owner,name="Fictional different provider")
        wrong_provider.assigned_business=wrong; wrong_provider.save(update_fields=["assigned_business"])
        self.assertFalse(self.request("get",self.customer,wrong_provider).data["eligible"])
        self.assertEqual(self.request("post",self.customer,wrong_provider,{"rating":4}).status_code,409)
        hidden=self.ticket(visible=False)
        self.assertEqual(self.request("post",self.customer,hidden,{"rating":4}).status_code,404)
        self.assertFalse(AuditLog.objects.filter(action=ACTION).exists())

    def test_owner_aggregate_small_sample_suppression_no_identity(self):
        for rating in (5,4):
            self.assertEqual(self.request("post",self.customer,self.ticket(),{"rating":rating}).status_code,201)
        denied=[self.report(x).status_code for x in (self.customer,self.employee,self.other)]
        self.assertEqual(denied,[403,403,403])
        small=self.report(self.owner).data
        self.assertEqual(small["response_count"],2); self.assertIsNone(small["average_rating"])
        self.assertEqual(self.request("post",self.customer,self.ticket(),{"rating":3}).status_code,201)
        summary=self.report(self.owner).data
        self.assertEqual(summary["response_count"],3)
        self.assertEqual(summary["average_rating"],4.0)
        self.assertNotIn("customer_id",summary)
        self.assertNotIn("ticket_id",summary)
        self.assertNotIn("rating",summary)
        # A duplicate/corrupt internal receipt is not included as a second response.
        row=AuditLog.objects.filter(action=ACTION).first()
        AuditLog.objects.create(actor=self.customer,action=ACTION,metadata=row.metadata)
        excluded=self.report(self.owner).data
        self.assertEqual(excluded["response_count"],2); self.assertIsNone(excluded["average_rating"])


@skipUnless(connection.vendor=="postgresql", "PostgreSQL row lock concurrency test")
class CustomerSatisfactionConcurrencyTests(SatisfactionFixture, TransactionTestCase):
    def setUp(self):
        self.setup_records()

    def test_two_concurrent_submissions_first_wins(self):
        ticket=self.ticket()
        barrier=Barrier(2)
        def submit(rating):
            close_old_connections()
            try:
                actor=User.objects.get(pk=self.customer.pk)
                local=Ticket.objects.get(pk=ticket.pk)
                barrier.wait(timeout=10)
                return self.request("post",actor,local,{"rating":rating}).status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,(3,5)))
        self.assertEqual(sorted(results),[201,409])
        self.assertEqual(AuditLog.objects.filter(action=ACTION,metadata__ticket_id=ticket.id).count(),1)
