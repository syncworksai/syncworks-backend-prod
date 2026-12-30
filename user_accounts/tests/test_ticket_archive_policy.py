from decimal import Decimal
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase, APIClient
from user_accounts.models import Business, BusinessAccessControl, BusinessMember, InvoiceEvent, ServiceCategory, ServiceRequest, Ticket, TicketOperationalProfile
from user_accounts.models.billing import Invoice
from user_accounts.models.roles import Roles
from user_accounts.services.customer_request_lifecycle import events_for


class TicketArchivePolicyTests(APITestCase):
    def setUp(self):
        U=get_user_model()
        self.customer=U.objects.create_user(username='archive-customer',email='customer@example.invalid',role=Roles.CUSTOMER)
        self.owner=U.objects.create_user(username='archive-owner',email='owner@example.invalid',role=Roles.SBO)
        self.other=U.objects.create_user(username='archive-other',email='other@example.invalid',role=Roles.SBO)
        self.member=U.objects.create_user(username='archive-member',email='member@example.invalid',role=U.ROLE_EMPLOYEE)
        self.field=U.objects.create_user(username='archive-field',email='field@example.invalid',role=U.ROLE_EMPLOYEE)
        self.business=Business.objects.create(owner=self.owner,name='Synthetic archived business')
        self.foreign=Business.objects.create(owner=self.other,name='Foreign')
        BusinessMember.objects.create(business=self.business,user=self.member,is_active=True,can_close_tickets=True)
        BusinessMember.objects.create(business=self.business,user=self.field,is_active=True)
        self.cat=ServiceCategory.objects.create(name='Synthetic service',key='archive-service')

    def client_for(self,user,business=None):
        c=APIClient();c.force_authenticate(user)
        if business:c.credentials(HTTP_X_BUSINESS_ID=str(business.pk))
        return c

    def make(self,status=Ticket.Status.PAID,**kw):
        sr=ServiceRequest.objects.create(customer=self.customer,category=self.cat,title='Synthetic work')
        attrs=dict(service_request=sr,customer=self.customer,category=self.cat,assigned_business=self.business,status=status)
        attrs.update(kw);t=Ticket.objects.create(**attrs);return t,f'/api/v1/tickets/{t.pk}/'

    def invoice(self,t,status=Invoice.Status.PAID,**kw):
        d=dict(ticket=t,status=status,total=Decimal('10.00'),amount_paid=Decimal('10.00') if status==Invoice.Status.PAID else Decimal('0.00'),paid_at=timezone.now() if status==Invoice.Status.PAID else None,payment_method=Invoice.PaymentMethod.CARD,platform_fee_amount=Decimal('0.10'),platform_fee_collected=True,platform_fee_collected_at=timezone.now(),stripe_payment_intent_id='pi_synthetic_archive_test')
        d.update(kw);inv=Invoice.objects.create(**d)
        return inv

    def confirm(self,invoice):
        InvoiceEvent.objects.create(invoice=invoice,event_type=InvoiceEvent.EventType.PAID,payment_source='SYNC_CARD',external_reference=invoice.stripe_payment_intent_id,amount=invoice.total)

    def test_paid_archives_only_authorized_and_history_remains_visible(self):
        t,url=self.make();inv=self.invoice(t);self.confirm(inv)
        owner=self.client_for(self.owner,self.business);customer=self.client_for(self.customer);member=self.client_for(self.member,self.business)
        self.assertTrue(owner.get(url).data['provider_can_archive']);self.assertFalse(owner.get(url).data['provider_can_unarchive'])
        self.assertEqual(self.client_for(self.owner).post(url+'archive/',{},format='json').status_code,403)
        self.assertEqual(self.client_for(self.field,self.business).post(url+'archive/',{},format='json').status_code,404)
        self.assertEqual(self.client_for(self.other,self.foreign).post(url+'archive/',{},format='json').status_code,404)
        self.assertEqual(customer.post(url+'archive/',{},format='json').status_code,403)
        result=member.post(url+'archive/',{},format='json');self.assertEqual(result.status_code,200,result.data)
        self.assertTrue(result.data['ticket']['provider_can_unarchive']);self.assertFalse(result.data['ticket']['provider_can_archive'])
        t.refresh_from_db();first=t.archived_at;self.assertIsNotNone(first);self.assertEqual(t.status,Ticket.Status.PAID)
        self.assertEqual(member.post(url+'archive/',{},format='json').status_code,200);t.refresh_from_db();self.assertEqual(t.archived_at,first)
        self.assertEqual(events_for(t).filter(metadata__event='archived').count(),1)
        owned=customer.get(url+'?scope=customer&archived=false');self.assertEqual(owned.status_code,200,owned.data);self.assertTrue(owned.data['is_archived']);self.assertNotIn('provider_can_archive',owned.data)
        self.make(Ticket.Status.NEW); completed,_=self.make(Ticket.Status.COMPLETED);unpaid,_=self.make(Ticket.Status.INVOICED)
        result=customer.get('/api/v1/tickets/?scope=customer&history=true&archived=false');self.assertEqual(result.status_code,200,result.data)
        rows=result.data.get('results',result.data);ids={r['id'] for r in rows};self.assertEqual(ids,{t.pk,completed.pk});self.assertNotIn(unpaid.pk,ids)
        self.assertEqual(self.client_for(self.other,self.foreign).get(url+'?scope=customer').status_code,404)
        self.assertEqual(owner.post(url+'unarchive/',{},format='json').status_code,200)
        self.assertEqual(owner.post(url+'unarchive/',{},format='json').status_code,200)
        t.refresh_from_db();self.assertIsNone(t.archived_at);self.assertEqual(t.status,Ticket.Status.PAID);self.assertEqual(events_for(t).filter(metadata__event='restored').count(),1)
        inv.refresh_from_db();self.assertEqual(inv.status,Invoice.Status.PAID);self.assertEqual(inv.amount_paid,Decimal('10.00'))

    def test_open_unpaid_and_reconciliation_are_held(self):
        c=self.client_for(self.owner,self.business)
        for state in [Ticket.Status.NEW,Ticket.Status.ACCEPTED,Ticket.Status.SCHEDULED,Ticket.Status.IN_PROGRESS,Ticket.Status.COMPLETED,Ticket.Status.INVOICED]:
            t,url=self.make(state);self.assertFalse(c.get(url).data['provider_can_archive']);self.assertEqual(c.post(url+'archive/',{},format='json').status_code,409,state)
        for mode in ('NO_RECEIPT','EXTERNAL','PARTIAL','UNPAID_FEE','SECOND_OPEN','CLOCK','CLOSED_WORK_NO_INVOICE','CLOSED_CLOCK_NO_INVOICE','PAID_CANCELLATION'):
            t,url=self.make(Ticket.Status.CLOSED if mode in ('CLOSED_WORK_NO_INVOICE','CLOSED_CLOCK_NO_INVOICE') else Ticket.Status.CANCELLED if mode=='PAID_CANCELLATION' else Ticket.Status.PAID)
            if mode=='CLOSED_WORK_NO_INVOICE':
                t.completed_at=timezone.now();t.save(update_fields=['completed_at'])
            elif mode=='CLOSED_CLOCK_NO_INVOICE':
                ops,_=TicketOperationalProfile.objects.get_or_create(ticket=t);ops.actual_started_at=timezone.now();ops.actual_finished_at=timezone.now();ops.save(update_fields=['actual_started_at','actual_finished_at'])
            else:
                inv=self.invoice(t, payment_method=Invoice.PaymentMethod.CASH if mode=='EXTERNAL' else Invoice.PaymentMethod.CARD,amount_paid=Decimal('5.00') if mode=='PARTIAL' else Decimal('10.00'),platform_fee_collected=mode!='UNPAID_FEE')
                if mode!='NO_RECEIPT':self.confirm(inv)
                if mode=='SECOND_OPEN':self.invoice(t,Invoice.Status.SENT)
                if mode=='CLOCK':
                    ops,_=TicketOperationalProfile.objects.get_or_create(ticket=t);ops.actual_started_at=timezone.now();ops.save(update_fields=['actual_started_at'])
            self.assertFalse(c.get(url).data['provider_can_archive'],mode);self.assertEqual(c.post(url+'archive/',{},format='json').status_code,409,mode)
            t.refresh_from_db();self.assertIsNone(t.archived_at)

    def test_clean_cancelled_or_closed_can_archive_and_locked_cannot(self):
        c=self.client_for(self.owner,self.business)
        for state in (Ticket.Status.CANCELLED,Ticket.Status.CLOSED):
            t,url=self.make(state);self.invoice(t,Invoice.Status.VOID)
            self.assertTrue(c.get(url).data['provider_can_archive']);self.assertEqual(c.post(url+'archive/',{},format='json').status_code,200)
        t,url=self.make(Ticket.Status.CANCELLED)
        BusinessAccessControl.objects.update_or_create(business=self.business,defaults={'is_locked':True})
        self.assertIn(c.post(url+'archive/',{},format='json').status_code,(403,404,423))
