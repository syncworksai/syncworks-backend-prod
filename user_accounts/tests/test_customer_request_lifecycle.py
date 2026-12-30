from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APITestCase, APIClient
from user_accounts.models import Business, BusinessMember, FavoriteBusiness, ServiceCategory, Ticket, Notification, TicketOperationalProfile, ServiceRequest
from user_accounts.models.billing import Invoice
from user_accounts.models.roles import Roles
from user_accounts.services import customer_request_lifecycle as lifecycle
from user_accounts.services.tickets import marketplace_tickets_for_business
import json
from uuid import uuid4


class Fixture:
    def setUp(self):
        super().setUp()
        User=get_user_model()
        self.customer=User.objects.create_user(username='lifecycle-customer',email='customer@example.invalid',role=Roles.CUSTOMER)
        self.outsider=User.objects.create_user(username='lifecycle-outsider',email='outside@example.invalid',role=Roles.CUSTOMER)
        self.first=User.objects.create_user(username='lifecycle-first',email='first@example.invalid',role=Roles.SBO)
        self.second=User.objects.create_user(username='lifecycle-second',email='second@example.invalid',role=Roles.SBO)
        self.worker=User.objects.create_user(username='lifecycle-worker',email='worker@example.invalid',role=User.ROLE_EMPLOYEE)
        self.cat=ServiceCategory.objects.create(name='Synthetic electrical',key='lifecycle-electric')
        self.a=Business.objects.create(owner=self.first,name='Synthetic A',base_zip='36104',is_active=True,accepts_marketplace_tickets=True,business_presence_mode=Business.PRESENCE_ON_SITE)
        self.b=Business.objects.create(owner=self.second,name='Synthetic B',base_zip='36104',is_active=True,accepts_marketplace_tickets=True,business_presence_mode=Business.PRESENCE_ON_SITE)
        self.a.services_offered.add(self.cat);self.b.services_offered.add(self.cat)
        BusinessMember.objects.update_or_create(user=self.first,business=self.a,defaults={'is_active':True,'can_manage_schedule':True,'can_assign_tickets':True})
        BusinessMember.objects.create(user=self.worker,business=self.a,is_active=True)
        FavoriteBusiness.objects.create(customer=self.customer,business=self.a)

    def provider(self,user,business):
        c=APIClient();c.force_authenticate(user);c.credentials(HTTP_X_BUSINESS_ID=str(business.pk));return c

    def personal(self,user=None):
        c=APIClient();c.force_authenticate(user or self.customer);return c

    def request(self,marketplace=False):
        payload={'category':self.cat.pk,'title':'Synthetic request','service_zip':'36104','service_address':'Fake test street','is_marketplace':marketplace,'description':'SyncWorks Intake: '+json.dumps({'schema':'syncworks_universal_ticket_intake_v1','concierge_verified_leaf':self.cat.key,'concierge_fulfillment_preference':'','contact_preference':'email','customer_email':'customer@example.invalid','best_phone':''})}
        if not marketplace:payload['target_business']=self.a.pk
        result=self.personal().post('/api/v1/service-requests/',payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(result.status_code,201,result.data)
        t=Ticket.objects.get(pk=result.data['ticket_id']);return t,f'/api/v1/tickets/{t.pk}/'

    def events(self,t,event):
        return lifecycle.events_for(t).filter(metadata__event=event)


class CustomerRequestLifecycleTests(Fixture,APITestCase):
    def test_direct_decline_requires_customer_and_cancel_is_idempotent(self):
        t,url=self.request();p=self.provider(self.first,self.a);customer=self.personal()
        detail=p.get(url);self.assertTrue(detail.data['provider_can_decline_assigned']);self.assertNotIn('customer_request_lifecycle',detail.data)
        self.assertEqual(self.provider(self.worker,self.a).post(url+'decline-assigned/',{'reason':'capacity'},format='json').status_code,403)
        self.assertEqual(self.provider(self.second,self.b).post(url+'decline-assigned/',{'reason':'capacity'},format='json').status_code,404)
        self.assertEqual(p.post(url+'cancel/',{},format='json').status_code,403)
        self.assertEqual(p.post(url+'decline-assigned/',{'reason':'capacity'},format='json').status_code,200)
        self.assertTrue(p.post(url+'decline-assigned/',{'reason':'capacity'},format='json').data['duplicate'])
        t.refresh_from_db();self.assertIsNone(t.assigned_business_id);self.assertFalse(t.is_marketplace);self.assertEqual(t.status,Ticket.Status.NEW)
        result=customer.get(url);life=result.data['customer_request_lifecycle'];self.assertEqual(life['state'],'needs_attention');self.assertEqual(result.data['workflow']['phase'],'NEEDS_ATTENTION');self.assertTrue(life['can_cancel']);self.assertTrue(life['can_reroute'])
        self.assertEqual([e['type'] for e in life['events']],['created','direct_assigned','provider_declined'])
        self.assertNotIn('reason_code',str(life));self.assertEqual(life['events'][-1]['business_name'],self.a.name)
        self.assertEqual(self.personal(self.outsider).post(url+'send-to-marketplace/',{},format='json').status_code,404)
        self.assertIn(p.get(url).status_code,(403,404));self.assertFalse(marketplace_tickets_for_business(self.b).filter(pk=t.pk).exists())
        self.assertEqual(customer.post(url+'assign-sbo/',{'business_id':self.b.pk},format='json').status_code,409)
        self.assertEqual(customer.delete(url).status_code,409)
        self.assertEqual(customer.delete(f'/api/v1/service-requests/{t.service_request_id}/').status_code,403)
        self.assertEqual(customer.post(url+'cancel/',{},format='json').status_code,200)
        self.assertEqual(customer.post(url+'cancel/',{},format='json').status_code,200)
        t.refresh_from_db();self.assertEqual(t.status,Ticket.Status.CANCELLED);self.assertEqual(self.events(t,'customer_cancelled').count(),1)
        self.assertEqual(Notification.objects.filter(recipient=self.customer,title='Request needs attention').count(),1)
        self.assertFalse(Invoice.objects.filter(ticket=t).exists());self.assertTrue(ServiceRequest.objects.filter(pk=t.service_request_id).exists())

    def test_accepted_decline_then_explicit_reroute_preserves_old_acceptance(self):
        t,url=self.request();first=self.provider(self.first,self.a);second=self.provider(self.second,self.b);customer=self.personal()
        self.assertEqual(first.post(url+'accept/',{},format='json').status_code,200)
        t.refresh_from_db();accepted=t.accepted_at
        self.assertEqual(first.post(url+'decline-assigned/',{'reason':'timing'},format='json').status_code,200)
        t.refresh_from_db();self.assertIsNone(t.accepted_at)
        self.assertEqual(self.events(t,'provider_declined').get().metadata['previous_accepted_at'],accepted.isoformat())
        self.assertEqual(customer.post(url+'send-to-marketplace/',{},format='json').status_code,200)
        self.assertEqual(customer.post(url+'send-to-marketplace/',{},format='json').status_code,200)
        self.assertFalse(marketplace_tickets_for_business(self.a).filter(pk=t.pk).exists());self.assertTrue(marketplace_tickets_for_business(self.b).filter(pk=t.pk).exists())
        self.assertEqual(second.post(url+'accept/',{},format='json').status_code,200)
        t.refresh_from_db();self.assertEqual(t.assigned_business_id,self.b.pk);self.assertEqual(self.events(t,'provider_accepted').count(),2)
        self.assertEqual(self.events(t,'customer_rerouted').count(),1)
        self.assertEqual(self.events(t,'provider_accepted').first().metadata['route_origin'],'DIRECT');self.assertEqual(self.events(t,'provider_accepted').last().metadata['route_origin'],'MARKETPLACE')
        self.assertEqual(customer.post(url+'send-to-marketplace/',{},format='json').status_code,409)
        self.assertEqual(customer.get(url).data['customer_request_lifecycle']['state'],'active')

    def test_completion_receipt_binds_business_service_and_request_ids(self):
        t,url=self.request();p=self.provider(self.first,self.a)
        for step in ("accept","start","complete"):
            result=p.post(url+step+"/",{},format="json");self.assertEqual(result.status_code,200,result.data)
        receipt=self.events(t,"completed").get().metadata
        self.assertEqual((receipt["business_id"],receipt["service_id"],receipt["service_request_id"]),(self.a.pk,self.cat.pk,t.service_request_id))
        public=self.personal().get(url).data["customer_request_lifecycle"]
        self.assertNotIn("service_request_id",json.dumps(public))
        self.assertEqual(public["state"],"completed")

    def test_marketplace_pass_idempotent_per_business(self):
        t,url=self.request(True);first=self.provider(self.first,self.a);second=self.provider(self.second,self.b)
        self.assertEqual(first.post(url+'decline_marketplace/',{'reason':'service'},format='json').status_code,200)
        self.assertTrue(first.post(url+'decline_marketplace/',{'reason':'service'},format='json').data['duplicate'])
        self.assertEqual(self.events(t,'marketplace_passed').count(),1)
        self.assertTrue(marketplace_tickets_for_business(self.b).filter(pk=t.pk).exists())
        self.assertFalse(marketplace_tickets_for_business(self.a).filter(pk=t.pk).exists())
        self.assertEqual(second.post(url+'accept/',{},format='json').status_code,200)
        detail=self.personal().get(url).data['customer_request_lifecycle'];passed=[e for e in detail['events'] if e['type']=='marketplace_passed'][0];self.assertNotIn('business_name',passed)

    def test_work_commitments_block_decline_cancel_reroute_manual_reset(self):
        t,url=self.request();p=self.provider(self.first,self.a);c=self.personal()
        self.assertEqual(p.post(url+'accept/',{},format='json').status_code,200)
        self.assertEqual(p.post(url+'schedule/',{},format='json').status_code,200)
        detail=c.get(url).data['customer_request_lifecycle'];self.assertEqual(detail['state'],'active');self.assertTrue(detail['requires_review_for_changes']);self.assertFalse(detail['can_cancel']);self.assertFalse(detail['can_reroute'])
        self.assertFalse(p.get(url).data['provider_can_decline_assigned'])
        self.assertEqual(p.post(url+'decline-assigned/',{'reason':'capacity'},format='json').status_code,409)
        self.assertEqual(c.post(url+'cancel/',{},format='json').status_code,409)
        self.assertEqual(c.post(url+'send-to-marketplace/',{},format='json').status_code,409)
        self.assertEqual(p.post(url+'set-status/',{'status':'NEW'},format='json').status_code,409)
        self.assertEqual(p.patch(url,{'status':'NEW'},format='json').status_code,403)
        t.refresh_from_db();self.assertEqual(t.status,Ticket.Status.SCHEDULED)
        self.assertEqual(self.events(t,'scheduled').count(),1);self.assertEqual(self.events(t,'provider_declined').count(),0)

    def test_dispatch_assignment_blocks_decline(self):
        t,url=self.request();t.assigned_member=self.worker;t.save(update_fields=["assigned_member"])
        p=self.provider(self.first,self.a);self.assertFalse(p.get(url).data["provider_can_decline_assigned"])
        self.assertEqual(p.post(url+"decline-assigned/",{"reason":"capacity"},format="json").status_code,409)

    def test_operational_commitment_before_status_change_blocks_decline(self):
        t,url=self.request();ops,_=TicketOperationalProfile.objects.get_or_create(ticket=t);ops.scheduled_start=timezone.now();ops.save(update_fields=['scheduled_start'])
        p=self.provider(self.first,self.a);self.assertFalse(p.get(url).data['provider_can_decline_assigned'])
        self.assertEqual(p.post(url+'decline-assigned/',{'reason':'capacity'},format='json').status_code,409)


class ConcurrentCustomerRequestLifecycleTests(Fixture,TransactionTestCase):
    def test_decline_and_schedule_one_wins_under_postgresql_lock(self):
        if connection.vendor!='postgresql':self.skipTest('PostgreSQL row locking required')
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        t,url=self.request();barrier=Barrier(2)
        def action(path,body):
            try:
                client=self.provider(self.first,self.a);barrier.wait(timeout=10)
                return client.post(url+path,body,format='json').status_code
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(action,'decline-assigned/',{'reason':'capacity'});b=pool.submit(action,'schedule/',{})
            results=[a.result(timeout=30),b.result(timeout=30)]
        self.assertEqual(results.count(200),1,results)
        t.refresh_from_db();self.assertIn(t.status,(Ticket.Status.SCHEDULED,Ticket.Status.NEW))
        if t.status==Ticket.Status.NEW:self.assertIsNone(t.assigned_business_id)
        self.assertEqual(self.events(t,'scheduled').count()+self.events(t,'provider_declined').count(),1)
