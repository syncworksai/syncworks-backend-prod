from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase, APIClient
from user_accounts.models import AuditLog,Business,BusinessMember,FavoriteBusiness,Invoice,Notification,ServiceCatalogItem,Ticket
from user_accounts.models.roles import Roles
from user_accounts.services.zip_territory import replace_explicit_territory
from .test_onephone_actual_workflow import categories,payload,URL


class ManagedAcceptanceFixture:
    def setUp(self):
        super().setUp()
        self.leaf,_=categories();U=get_user_model()
        self.customer=U.objects.create_user(username="guard-customer-"+uuid4().hex,email="guard@example.invalid",role=Roles.CUSTOMER)
        self.owner=U.objects.create_user(username="guard-owner-"+uuid4().hex,role=Roles.SBO)
        self.business=Business.objects.create(owner=self.owner,name="Fictional Guard Pilot",base_zip="36117",accepts_marketplace_tickets=True,business_presence_mode=Business.PRESENCE_ON_SITE,service_areas=replace_explicit_territory([],["36117"],"ZIP_ONLY"))
        self.business.services_offered.add(self.leaf)
        self.member=BusinessMember.objects.create(user=self.owner,business=self.business,is_active=True,role="OWNER")
        self.catalog=ServiceCatalogItem.objects.create(business=self.business,name="Fictional service",unit_price="50.00",unit_cost="10.00")
        FavoriteBusiness.objects.create(customer=self.customer,business=self.business)
        self.client=APIClient();self.client.force_authenticate(self.customer)
        self.provider=APIClient();self.provider.force_authenticate(self.owner)
        self.scope={"HTTP_X_BUSINESS_ID":str(self.business.pk)}
    def request(self,label="Guard fixture",marketplace=False,managed=True):
        if managed:p=payload(self.leaf,self.customer.email,label)
        else:p={"category":self.leaf.pk,"title":label,"service_zip":"36117","service_address":"Fictional Road"}
        p.update(is_marketplace=marketplace)
        if not marketplace:p["target_business"]=self.business.pk
        result=self.client.post(URL+"service-requests/",p,format="json",HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(result.status_code,201,result.data)
        return result.data["ticket_id"]
    def ticket_url(self,tid):return URL+f"tickets/{tid}/"


class ManagedAcceptanceGuardTests(ManagedAcceptanceFixture,APITestCase):
    def test_direct_assigned_unaccepted_never_invoice_schedule_assign_or_work(self):
        tid=self.request();u=self.ticket_url(tid)
        for action,data in (("create_invoice",{"title":"Draft","subtotal":"50","payment_method":"OTHER"}),
                            ("add-catalog-item",{"catalog_item_id":self.catalog.pk,"quantity":"1"}),
                            ("schedule",{}),("assign_member",{"business_member_id":self.member.pk}),
                            ("start",{}),("complete",{}),("set-status",{"status":"COMPLETED"})):
            r=self.provider.post(u+action+"/",data,format="json",**self.scope)
            self.assertEqual(r.status_code,409,(action,r.data))
        center=self.provider.post(URL+f"sync-ai/business/invoices/from-ticket/{tid}/",{"title":"Center draft"},format="json",**self.scope)
        self.assertEqual(center.status_code,409,center.data)
        for action in ("en-route","on-site"):
            r=self.provider.post(u+action+"/",{},format="json",**self.scope)
            self.assertIn(r.status_code,(400,403,409))
        row=Ticket.objects.get(pk=tid);self.assertEqual(row.status,"ASSIGNED");self.assertIsNone(row.accepted_at);self.assertIsNone(row.assigned_member_id);self.assertFalse(Invoice.objects.filter(ticket=row).exists())

    def test_explicit_acceptance_preserves_draft_and_complete_issue_only(self):
        tid=self.request();u=self.ticket_url(tid)
        self.assertEqual(self.provider.post(u+"accept/",{},format="json",**self.scope).status_code,200)
        draft=self.provider.post(u+"add-catalog-item/",{"catalog_item_id":self.catalog.pk,"quantity":"1"},format="json",**self.scope)
        self.assertEqual(draft.status_code,201,draft.data)
        iid=draft.data["invoice"]["id"]
        self.assertEqual(Invoice.objects.get(pk=iid).status,Invoice.Status.DRAFT)
        self.assertIn(self.provider.post(u+"send_invoice/",{"invoice_id":iid},format="json",**self.scope).status_code,(400,409))
        self.assertEqual(Invoice.objects.get(pk=iid).status,Invoice.Status.DRAFT)
        self.assertEqual(self.provider.post(u+"schedule/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(self.provider.post(u+"start/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(self.provider.post(u+"complete/",{},format="json",**self.scope).status_code,200)
        issued=self.provider.post(u+"send_invoice/",{"invoice_id":iid},format="json",**self.scope);self.assertEqual(issued.status_code,200,issued.data)
        self.assertEqual(Invoice.objects.get(pk=iid).status,Invoice.Status.SENT)
        self.assertIn(self.provider.post(u+"send_invoice/",{"invoice_id":iid},format="json",**self.scope).status_code,(400,409))
        self.assertEqual(self.provider.post(u+"add-catalog-item/",{"catalog_item_id":self.catalog.pk,"quantity":"1"},format="json",**self.scope).status_code,409)
        self.assertEqual(Invoice.objects.filter(ticket_id=tid).count(),1)
        self.assertEqual(self.provider.post(u+"cancel/",{},format="json",**self.scope).status_code,400)
        self.assertEqual(Ticket.objects.get(pk=tid).status,"INVOICED")

    def test_existing_provider_prework_cancel_and_repeat_no_duplicate(self):
        tid=self.request();u=self.ticket_url(tid)
        self.assertEqual(self.provider.post(u+"cancel/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(self.provider.post(u+"cancel/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(Ticket.objects.get(pk=tid).status,"CANCELLED")
        self.assertEqual(Notification.objects.filter(recipient=self.customer,title="Ticket cancelled",data__ticket_id=tid).count(),1)
        self.assertEqual(self.client.post(self.ticket_url(self.request(marketplace=True))+"cancel/",{},format="json").status_code,200)

    def test_after_start_or_travel_or_invoice_no_cancellation(self):
        tid=self.request();u=self.ticket_url(tid)
        self.assertEqual(self.provider.post(u+"accept/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(self.provider.post(u+"start/",{},format="json",**self.scope).status_code,200)
        self.assertEqual(self.provider.post(u+"cancel/",{},format="json",**self.scope).status_code,400)
        self.assertEqual(Ticket.objects.get(pk=tid).status,"IN_PROGRESS")
        self.assertFalse(Notification.objects.filter(recipient=self.customer,title="Ticket cancelled",data__ticket_id=tid).exists())
        # Historical status corruption must not hide actual work timestamp.
        Ticket.objects.filter(pk=tid).update(status="ACCEPTED")
        self.assertEqual(self.provider.post(u+"cancel/",{},format="json",**self.scope).status_code,400)

    def test_unmarked_legacy_assigned_draft_remains_supported(self):
        tid=self.request(managed=False);u=self.ticket_url(tid)
        r=self.provider.post(u+"create_invoice/",{"title":"Legacy fixture","subtotal":"50","payment_method":"OTHER"},format="json",**self.scope)
        self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(Invoice.objects.get(ticket_id=tid).status,Invoice.Status.DRAFT)

    def test_unassigned_marketplace_other_writes_still_not_visible(self):
        tid=self.request(marketplace=True);u=self.ticket_url(tid)
        for action,data in (("create_invoice",{"title":"Draft","subtotal":"50"}),("add-catalog-item",{"catalog_item_id":self.catalog.pk}),("schedule",{}),("assign_member",{"business_member_id":self.member.pk})):
            r=self.provider.post(u+action+"/",data,format="json",**self.scope)
            self.assertIn(r.status_code,(403,404,409))
        self.assertIsNone(Ticket.objects.get(pk=tid).assigned_business_id)
        self.assertFalse(Invoice.objects.filter(ticket_id=tid).exists())


@skipUnlessDBFeature("has_select_for_update")
class ManagedCancellationRaceTests(ManagedAcceptanceFixture,TransactionTestCase):
    def test_customer_cancel_vs_provider_accept_one_state_wins(self):
        tid=self.request(marketplace=True);url=self.ticket_url(tid)
        tokens={who:Token.objects.create(user=user).key for who,user in (("customer",self.customer),("owner",self.owner))}
        barrier=Barrier(2)
        def run(who,action,scope):
            close_old_connections()
            try:
                c=APIClient();c.credentials(HTTP_AUTHORIZATION="Token "+tokens[who]);barrier.wait(10)
                r=c.post(url+action+"/",{},format="json",**scope);return r.status_code
            finally:close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(run,"customer","cancel",{});b=pool.submit(run,"owner","accept",self.scope)
            cancelled,accepted=a.result(timeout=30),b.result(timeout=30)
        self.assertNotEqual(cancelled==200,accepted==200)
        row=Ticket.objects.get(pk=tid)
        self.assertIn(row.status,("CANCELLED","ACCEPTED"))
        if row.status=="CANCELLED":self.assertIsNone(row.assigned_business_id)
        else:self.assertEqual(row.assigned_business_id,self.business.id)
