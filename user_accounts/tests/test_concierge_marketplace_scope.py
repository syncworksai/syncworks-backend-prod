import json
from unittest.mock import patch
from uuid import uuid4
from rest_framework.test import APITestCase
from user_accounts.models import User, Business, BusinessMember, BusinessAccessControl, PlatformBillingProfile, FavoriteBusiness, ServiceCategory, Ticket, Notification
from user_accounts.models.roles import Roles
from user_accounts.services.tickets import marketplace_tickets_for_business, ticket_eligible_businesses


class ConciergeMarketplaceScopeTests(APITestCase):
    def setUp(self):
        self.customer = User.objects.create_user(username='audit-customer', email='audit@example.invalid', role=Roles.CUSTOMER)
        self.owner = User.objects.create_user(username='audit-owner', email='audit-owner@example.invalid', role=Roles.SBO)
        self.other = User.objects.create_user(username='audit-other', email='audit-other@example.invalid', role=Roles.SBO)
        self.worker = User.objects.create_user(username='audit-worker', email='audit-worker@example.invalid', role=User.ROLE_EMPLOYEE)
        self.root = ServiceCategory.objects.create(name='Home', key='audit-home')
        self.hvac = ServiceCategory.objects.create(name='HVAC', key='audit-home-hvac', parent=self.root)
        self.plumbing = ServiceCategory.objects.create(name='Plumbing', key='audit-home-plumbing', parent=self.root)
        self.right = self.business(self.owner, 'Qualified', self.hvac)
        self.wrong = self.business(self.other, 'Wrong service', self.plumbing)
        self.broad = self.business(self.other, 'Broad group', self.root)
        self.remote = self.business(self.other, 'Remote', self.hvac, base_zip='33101')
        self.online = self.business(self.other, 'Online', self.hvac, business_presence_mode=Business.PRESENCE_ONLINE)
        self.unknown = self.business(self.other, 'Unknown presence', self.hvac, business_presence_mode='')
        self.locked = self.business(self.other, 'Locked', self.hvac)
        BusinessAccessControl.objects.update_or_create(business=self.locked, defaults={'is_locked':True})
        self.billing_locked = self.business(self.other, 'Billing locked', self.hvac)
        PlatformBillingProfile.objects.update_or_create(business=self.billing_locked, defaults={'is_locked':True})
        self.no_opt = self.business(self.other, 'No opt-in', self.hvac, accepts_marketplace_tickets=False)
        self.inactive = self.business(self.other, 'Inactive', self.hvac, is_active=False)
        self.geo = patch('user_accounts.services.tickets._zip_within_radius', return_value=False)
        self.geo.start(); self.addCleanup(self.geo.stop)
        self.area = patch('user_accounts.services.tickets._expanded_service_area_match', return_value=False)
        self.area.start(); self.addCleanup(self.area.stop)
        self.client.force_authenticate(self.customer)

    def business(self, owner, name, leaf, **kw):
        attrs = dict(owner=owner, name=name, base_zip='36104', is_active=True, accepts_marketplace_tickets=True, business_presence_mode=Business.PRESENCE_ON_SITE)
        attrs.update(kw)
        b = Business.objects.create(**attrs)
        b.services_offered.add(leaf)
        return b

    def request_payload(self, **kw):
        data = dict(category=self.hvac.id, title='Synthetic HVAC check', service_address='1 Fictional Road', service_zip='36104', is_marketplace=True)
        intake = dict(schema='syncworks_universal_ticket_intake_v1', contact_preference='email', customer_email='audit@example.invalid', best_phone='', concierge_verified_leaf=self.hvac.key, concierge_fulfillment_preference='Mobile visit')
        intake.update(kw.pop('intake', {})); data.update(kw)
        data['description'] = 'Synthetic private details\nSyncWorks Intake: '+json.dumps(intake)
        return data

    def submit(self, data, key=None):
        return self.client.post('/api/v1/service-requests/', data, format='json', HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def test_queue_claim_write_redaction_and_exact_eligibility(self):
        r = self.submit(self.request_payload()); self.assertEqual(r.status_code,201,r.data)
        t = Ticket.objects.get(pk=r.data['ticket_id']); url=f'/api/v1/tickets/{t.pk}/'
        self.assertEqual(set(ticket_eligible_businesses(t).values_list('id',flat=True)),{self.right.pk})
        self.assertEqual(list(marketplace_tickets_for_business(self.right).values_list('id',flat=True)),[t.pk])
        for b in (self.wrong,self.broad,self.remote,self.online,self.unknown,self.locked,self.billing_locked,self.no_opt,self.inactive):
            self.assertFalse(marketplace_tickets_for_business(b).exists(), b.name)
        self.assertEqual(self.client.post(url+'assign-sbo/', {'business_id':self.wrong.pk},format='json').status_code,403)
        self.assertEqual(self.client.patch(url, {'assigned_business':self.wrong.pk},format='json').status_code,403)
        self.client.force_authenticate(self.other)
        for b in (self.wrong,self.broad,self.remote,self.online,self.unknown,self.locked,self.billing_locked,self.no_opt):
            self.assertIn(self.client.get(url, HTTP_X_BUSINESS_ID=str(b.pk)).status_code,(403,404,423),b.name)
        BusinessMember.objects.create(business=self.right,user=self.worker,is_active=True)
        self.client.force_authenticate(self.worker)
        self.assertEqual(self.client.get('/api/v1/tickets/marketplace/',HTTP_X_BUSINESS_ID=str(self.right.pk)).status_code,403)
        self.client.force_authenticate(self.owner)
        hdr={'HTTP_X_BUSINESS_ID':str(self.right.pk)}
        r=self.client.get(url,**hdr); self.assertEqual(r.status_code,200,r.data)
        self.assertNotIn('Fictional Road',json.dumps(r.data)); self.assertNotIn('audit@example.invalid',json.dumps(r.data)); self.assertNotIn('Synthetic private details',json.dumps(r.data))
        self.assertIn(self.client.patch(url, {'status':'ACCEPTED'},format='json',**hdr).status_code,(403,404))
        r=self.client.post(url+'accept/',{},format='json',**hdr); self.assertEqual(r.status_code,200,r.data)
        t.refresh_from_db(); self.assertEqual(t.assigned_business_id,self.right.pk); self.assertEqual(t.status,Ticket.Status.ACCEPTED)
        self.assertEqual(self.client.post(url+'accept/',{},format='json',**hdr).status_code,409)
        self.assertFalse(marketplace_tickets_for_business(self.right).exists())
        notices=Notification.objects.filter(recipient=self.customer,title='Provider accepted')
        self.assertEqual(notices.count(),1)
        n=notices.get(); self.assertEqual(n.data['ticket_id'],t.pk); self.assertEqual(n.data['business_id'],self.right.pk); self.assertIn(self.right.name,n.body)
        self.assertFalse(FavoriteBusiness.objects.filter(customer=self.customer,business=self.right).exists())
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(url+'assign-sbo/', {'business_id':self.wrong.pk},format='json').status_code,409)
        self.assertEqual(self.client.post(url+'send-to-marketplace/',{},format='json').status_code,409)
        from user_accounts.services.tickets import provider_complete
        provider_complete(t,self.owner,None)
        self.assertFalse(FavoriteBusiness.objects.filter(customer=self.customer,business=self.right).exists())

    def test_saved_direct_provider_and_submission_idempotency(self):
        p=self.request_payload(is_marketplace=False,target_business=self.right.pk)
        FavoriteBusiness.objects.create(customer=self.other,business=self.right)
        self.assertEqual(self.submit(p).status_code,400)
        FavoriteBusiness.objects.create(customer=self.customer,business=self.right)
        for b in (self.wrong,self.remote,self.online,self.unknown,self.locked):
            FavoriteBusiness.objects.create(customer=self.customer,business=b)
            self.assertEqual(self.submit(dict(p,target_business=b.pk)).status_code,400,b.name)
        self.assertFalse(Ticket.objects.exists())
        self.right.accepts_marketplace_tickets=False; self.right.save(update_fields=['accepts_marketplace_tickets'])
        key=uuid4(); r=self.submit(p,key); self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(Ticket.objects.get(pk=r.data['ticket_id']).assigned_business_id,self.right.pk)
        self.assertEqual(Ticket.objects.get(pk=r.data['ticket_id']).status,Ticket.Status.ASSIGNED)
        self.assertEqual(Notification.objects.filter(recipient=self.owner,title="New assigned ticket").count(),1)
        replay=self.submit(p,key); self.assertIn(replay.status_code,(200,201)); self.assertEqual(replay.data['ticket_id'],r.data['ticket_id'])
        self.assertEqual(self.submit(dict(p,title='Different content'),key).status_code,409)
        self.assertEqual(Ticket.objects.count(),1)

    def test_invalid_marker_and_location_never_write(self):
        for p in (self.request_payload(service_zip='junk'),self.request_payload(service_address=''),self.request_payload(intake={'concierge_verified_leaf':self.plumbing.key}),self.request_payload(intake={'concierge_fulfillment_preference':'Drop-off'}),self.request_payload(intake={'schema':'unknown'}),self.request_payload(category=self.root.pk,intake={'concierge_verified_leaf':self.root.key}),self.request_payload(is_marketplace=False)):
            r=self.submit(p); self.assertEqual(r.status_code,400,r.data)
        self.assertFalse(Ticket.objects.exists())

    def test_legacy_marketplace_is_exact_leaf_and_unlocked(self):
        t=Ticket.objects.create(customer=self.customer,category=self.hvac,service_zip='36104',is_marketplace=True,status=Ticket.Status.NEW)
        self.assertTrue(marketplace_tickets_for_business(self.right).filter(pk=t.pk).exists())
        self.assertFalse(marketplace_tickets_for_business(self.broad).exists())
        self.assertFalse(marketplace_tickets_for_business(self.wrong).exists())
        self.assertFalse(marketplace_tickets_for_business(self.locked).exists())

    def test_match_explanation_legacy_and_verified_direct(self):
        from user_accounts.services.tickets import build_marketplace_match_explanation
        legacy=Ticket.objects.create(customer=self.customer,category=self.hvac,service_zip='36104',is_marketplace=False)
        self.assertEqual(build_marketplace_match_explanation(legacy,self.right)['match_type'],'PRIMARY_ZIP')
        FavoriteBusiness.objects.create(customer=self.customer,business=self.right)
        r=self.submit(self.request_payload(is_marketplace=False,target_business=self.right.pk,service_zip='36104-1234'))
        self.assertEqual(r.status_code,201,r.data)
        marked=Ticket.objects.get(pk=r.data['ticket_id'])
        self.assertEqual(build_marketplace_match_explanation(marked,self.right)['match_type'],'PRIMARY_ZIP')
        self.assertFalse(build_marketplace_match_explanation(marked,self.wrong)['matched'])
