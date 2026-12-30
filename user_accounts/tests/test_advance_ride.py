from datetime import datetime,time,timezone as utc
from unittest.mock import patch
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import IntegrityError,connection,connections,transaction
from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from rest_framework.test import APITestCase,APIClient
from user_accounts.models import AdvanceRidePolicy,AdvanceRideRequest,Business,BusinessMember,BusinessVerification,FavoriteBusiness,Notification,PersonalIdentity,ServiceCategory,ServiceRequest,Ticket
from user_accounts.models.billing import Invoice
from user_accounts.models.roles import Roles
from user_accounts.services.tickets import marketplace_tickets_for_business

URL='/api/v1/advance-ride/'
NOW=datetime(2026,12,31,21,59,tzinfo=utc.utc)


class Fixture:
    def setUp(self):
        super().setUp();U=get_user_model()
        self.rider=U.objects.create_user(username='ride-rider',email='rider@example.invalid',role=Roles.CUSTOMER)
        self.other=U.objects.create_user(username='ride-other',email='other@example.invalid',role=Roles.CUSTOMER)
        self.owner=U.objects.create_user(username='ride-owner',email='owner@example.invalid',role=Roles.SBO)
        self.foreign=U.objects.create_user(username='ride-foreign',email='foreign@example.invalid',role=Roles.SBO)
        self.worker=U.objects.create_user(username='ride-worker',email='worker@example.invalid',role=U.ROLE_EMPLOYEE)
        root=ServiceCategory.objects.create(name='Synthetic transport root',key='rideshare-delivery-mobility')
        group=ServiceCategory.objects.create(name='Synthetic ride group',key='rideshare-delivery-mobility--ride-share-driver',parent=root)
        self.leaf=ServiceCategory.objects.create(name='Synthetic scheduled ride',key='rideshare-delivery-mobility--ride-share-driver--scheduled-ride',parent=group)
        self.business=Business.objects.create(owner=self.owner,name='Fictional Named Rides',business_email='private@example.invalid',base_zip='40202',accepts_marketplace_tickets=True,service_areas=[{'active':True,'area_type':'ZIP','values':['40202','40018'],'project_scope':'BOTH'}])
        self.business.services_offered.add(self.leaf)
        self.foreign_business=Business.objects.create(owner=self.foreign,name='Other Fictional Provider')
        self.second=Business.objects.create(owner=self.owner,name='Other owned provider')
        BusinessMember.objects.create(business=self.business,user=self.worker,is_active=True,can_manage_schedule=True)
        self.verification=BusinessVerification.objects.create(business=self.business,status=BusinessVerification.Status.VERIFIED,verified_at=timezone.now(),email_verified=True,identity_verified=True,business_details_verified=True,license_verified=True,insurance_verified=True)
        self.policy=AdvanceRidePolicy.objects.create(business=self.business,pilot_approved=True,enabled=True,network_opt_in=True,timezone_name='America/Kentucky/Louisville',preceding_day_cutoff=time(17,0))
        FavoriteBusiness.objects.create(customer=self.rider,business=self.business)

    def client_for(self,user=None,business=None):
        c=APIClient()
        if user:c.force_authenticate(user)
        if business:c.credentials(HTTP_X_BUSINESS_ID=str(business.pk))
        return c

    @property
    def named(self):return URL+f'businesses/{self.policy.public_id}/'

    def candidates(self,user=None,pickup='40202',destination='40018'):
        return self.client_for(user or self.rider).get(URL+'candidates/',{'pickup_zip':pickup,'destination_zip':destination})

    def trip(self,**kw):
        data=dict(business_id=self.business.pk,policy_id=str(self.policy.public_id),policy_revision=self.policy.updated_at.isoformat(),pickup_zip='40202',destination_zip='40018',pickup_address='123 Fictional Street',dropoff_address='456 Example Boulevard',requested_date='2027-01-01',requested_time='08:00');data.update(kw);return data

    def submit(self,data=None,key=None,when=NOW,user=None):
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=when):
            return self.client_for(user or self.rider).post(URL+'requests/',data or self.trip(),format='json',HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))


@override_settings(SYNCWORKS_ADVANCE_RIDE_ENABLED=True)
class AdvanceRideTests(Fixture,APITestCase):
    def test_candidate_requires_auth_and_exact_verification_old_token_held(self):
        self.assertIn(self.client_for().get(URL+'candidates/',{'pickup_zip':'40202','destination_zip':'40018'}).status_code,(401,403))
        r=self.candidates();self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data['match_type'],'SAVED');candidate=r.data['candidates'][0]
        self.assertEqual(candidate['business_name'],self.business.name);self.assertEqual(candidate['business_id'],self.business.pk)
        self.assertNotIn('private@example.invalid',str(r.data));self.assertNotIn('pickup_address',str(r.data))
        rider=self.client_for(self.rider)
        self.assertEqual(rider.get(self.named).status_code,404)
        self.assertEqual(rider.post(self.named+'requests/',self.trip(),format='json').status_code,404)
        self.verification.license_verified=False;self.verification.save(update_fields=['license_verified'])
        self.assertEqual(self.candidates().data['match_type'],'NONE');self.assertEqual(self.submit().status_code,404)
        self.verification.license_verified=True;self.verification.save(update_fields=['license_verified'])
        self.business.services_offered.clear();self.assertEqual(self.candidates().data['candidates'],[])
        self.assertFalse(AdvanceRideRequest.objects.exists())

    def test_owner_policy_never_self_approves_and_global_gate(self):
        self.policy.enabled=False;self.policy.pilot_approved=False;self.policy.network_opt_in=False;self.policy.save(update_fields=['enabled','pilot_approved','network_opt_in'])
        policy_url=URL+'business/policy/'
        owner=self.client_for(self.owner,self.business);worker=self.client_for(self.worker,self.business)
        self.assertEqual(worker.get(policy_url).status_code,403)
        data={'enabled':True,'timezone':'America/Chicago','preceding_day_cutoff':'17:00'}
        self.assertEqual(owner.patch(policy_url,{**data,'pilot_approved':True},format='json').status_code,400)
        self.assertEqual(owner.patch(policy_url,data,format='json').status_code,409)
        self.policy.refresh_from_db();self.assertFalse(self.policy.pilot_approved)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AdvanceRidePolicy.objects.filter(pk=self.policy.pk).update(enabled=True)
        self.assertEqual(owner.patch(policy_url,{**data,'enabled':False},format='json').status_code,200)
        self.assertEqual(owner.patch(policy_url,{**data,'enabled':False,'timezone':'EST'},format='json').status_code,400)
        self.policy.pilot_approved=True;self.policy.save(update_fields=['pilot_approved'])
        self.assertEqual(owner.patch(policy_url,data,format='json').status_code,200)
        with override_settings(SYNCWORKS_ADVANCE_RIDE_ENABLED=False):
            self.assertEqual(self.candidates().status_code,404)
            self.assertEqual(self.submit().status_code,404)

    def test_preceding_local_day_cutoff_not_twenty_four_hours(self):
        r=self.submit();self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(r.data['requested_start'],'2027-01-01T13:00:00+00:00');self.assertFalse(r.data['booking_confirmed']);self.assertEqual(r.data['source'],'SAVED');self.assertEqual(r.data['business_id'],self.business.pk);self.assertEqual(r.data['pickup_zip'],'40202');self.assertEqual(r.data['destination_zip'],'40018')
        self.assertEqual(self.submit(when=datetime(2026,12,31,22,0,tzinfo=utc.utc)).status_code,400)
        # Same UTC instant is earlier than 17:00 in Central Kentucky.
        self.policy.timezone_name='America/Chicago';self.policy.save(update_fields=['timezone_name'])
        r=self.submit(when=datetime(2026,12,31,22,30,tzinfo=utc.utc));self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(r.data['requested_start'],'2027-01-01T14:00:00+00:00')
        self.assertEqual(self.submit(when=datetime(2026,12,31,23,0,tzinfo=utc.utc)).status_code,400)

    def test_malformed_same_day_past_dst_and_medical_notes_rejected(self):
        bad=[self.trip(requested_date='2026-12-31'),self.trip(requested_date='2026-12-29'),self.trip(requested_date='2027-1-1'),self.trip(requested_time='8:00'),self.trip(requested_time='24:00'),self.trip(pickup_address=''),self.trip(dropoff_address='x'*241),self.trip(dropoff_address='x\nnotes'),self.trip(dropoff_address='123 Fictional Street'),{**self.trip(),'medical_reason':'do not collect'}]
        for data in bad:self.assertEqual(self.submit(data).status_code,400,data)
        for day,clock,when in [('2027-03-14','02:30',datetime(2027,3,12,12,tzinfo=utc.utc)),('2027-11-07','01:30',datetime(2027,11,5,12,tzinfo=utc.utc))]:
            self.assertEqual(self.submit(self.trip(requested_date=day,requested_time=clock),when=when).status_code,400)
        self.assertFalse(AdvanceRideRequest.objects.exists())

    def test_direct_queue_privacy_idempotency_and_explicit_decision(self):
        rider=self.client_for(self.rider);key=uuid4();r=self.submit(key=key);self.assertEqual(r.status_code,201,r.data)
        rid=r.data['request_id'];detail=URL+f'requests/{rid}/';decision=URL+f'business/requests/{rid}/decision/'
        self.assertEqual(r.data['status'],'REQUESTED');self.assertFalse(r.data['business_accepted']);self.assertNotIn(self.rider.email,str(r.data))
        self.assertEqual(self.submit(key=key,when=datetime(2027,1,1,15,tzinfo=utc.utc)).data['request_id'],rid)
        self.assertEqual(self.submit(self.trip(dropoff_address='Different'),key=key).status_code,409)
        self.assertEqual(self.client_for(self.other).get(detail).status_code,404)
        self.assertEqual(self.client_for(self.worker,self.business).get(URL+'business/requests/').status_code,403)
        foreign=self.client_for(self.foreign,self.foreign_business);self.assertEqual(foreign.get(URL+'business/requests/').data['count'],0);self.assertEqual(foreign.post(decision,{'decision':'ACCEPTED'},format='json').status_code,404)
        self.assertEqual(self.client_for(self.owner,self.second).get(URL+'business/requests/').data['count'],0)
        owner=self.client_for(self.owner,self.business);self.assertEqual(owner.get(URL+'business/requests/').data['results'][0]['request_id'],rid)
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=NOW):
            accepted=owner.post(decision,{'decision':'ACCEPTED'},format='json');self.assertEqual(accepted.status_code,200,accepted.data)
            again=owner.post(decision,{'decision':'ACCEPTED'},format='json');self.assertEqual(again.data['decided_at'],accepted.data['decided_at'])
            self.assertEqual(owner.post(decision,{'decision':'DECLINED'},format='json').status_code,409)
        self.assertEqual(rider.get(detail).data['status'],'ACCEPTED');self.assertFalse(rider.get(detail).data['dispatch_confirmed'])
        self.assertEqual(AdvanceRideRequest.objects.count(),1)
        self.assertFalse(Ticket.objects.exists());self.assertFalse(ServiceRequest.objects.exists());self.assertFalse(Notification.objects.exists());self.assertFalse(Invoice.objects.exists())

    def test_optional_luggage_exact_review_scope_and_no_capacity_claim(self):
        key=uuid4()
        missing=self.submit(key=key)
        self.assertEqual(missing.status_code,201,missing.data)
        self.assertIsNone(missing.data['luggage_count'])
        self.assertFalse(missing.data['luggage_capacity_verified'])
        null_replay=self.submit(self.trip(luggage_count=None),key=key)
        self.assertEqual(null_replay.status_code,200)
        self.assertEqual(null_replay.data['request_id'],missing.data['request_id'])
        self.assertEqual(self.submit(self.trip(luggage_count=0),key=key).status_code,409)
        supplied_key=uuid4()
        result=self.submit(self.trip(luggage_count=3),key=supplied_key)
        self.assertEqual(result.status_code,201,result.data)
        rid=result.data['request_id'];detail=URL+f'requests/{rid}/'
        self.assertEqual(result.data['luggage_count'],3)
        self.assertEqual(AdvanceRideRequest.objects.get(public_id=rid).luggage_count,3)
        same=self.submit(self.trip(luggage_count=3),key=supplied_key)
        self.assertEqual(same.status_code,200);self.assertEqual(same.data['request_id'],rid)
        self.assertEqual(self.submit(self.trip(luggage_count=4),key=supplied_key).status_code,409)
        self.assertEqual(self.submit(self.trip(),key=supplied_key).status_code,409)
        self.assertEqual(self.client_for(self.rider).get(detail).data['luggage_count'],3)
        self.assertEqual(self.client_for(self.other).get(detail).status_code,404)
        owner=self.client_for(self.owner,self.business)
        queue={row['request_id']:row for row in owner.get(URL+'business/requests/').data['results']}
        self.assertEqual(queue[rid]['luggage_count'],3)
        self.assertFalse(queue[rid]['luggage_capacity_verified'])
        self.assertEqual(self.client_for(self.foreign,self.foreign_business).get(URL+'business/requests/').data['count'],0)
        self.assertEqual(self.client_for(self.worker,self.business).get(URL+'business/requests/').status_code,403)
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=NOW):
            accepted=owner.post(URL+f'business/requests/{rid}/decision/',{'decision':'ACCEPTED'},format='json')
        self.assertEqual(accepted.status_code,200);self.assertEqual(accepted.data['luggage_count'],3)
        for key_name in ('booking_confirmed','payment_processed','dispatch_confirmed','luggage_capacity_verified'):
            self.assertFalse(accepted.data[key_name])
        self.assertFalse(Ticket.objects.exists());self.assertFalse(ServiceRequest.objects.exists());self.assertFalse(Notification.objects.exists());self.assertFalse(Invoice.objects.exists())

    def test_luggage_range_and_no_arbitrary_notes(self):
        for value in (-1,21,True,False,'3',3.5,[],{},'medical equipment'):
            self.assertEqual(self.submit(self.trip(luggage_count=value)).status_code,400)
        for forbidden in ({'luggage_notes':'example'},{'medical_reason':'do not collect'},{'luggage_capacity_verified':True}):
            self.assertEqual(self.submit(self.trip(**forbidden)).status_code,400)
        self.assertFalse(AdvanceRideRequest.objects.exists())
        zero=self.submit(self.trip(luggage_count=0));self.assertEqual(zero.status_code,201);self.assertEqual(zero.data['luggage_count'],0)
        maximum=self.submit(self.trip(luggage_count=20));self.assertEqual(maximum.status_code,201);self.assertEqual(maximum.data['luggage_count'],20)
        for invalid in (-1,21):
            with self.assertRaises(IntegrityError),transaction.atomic():
                AdvanceRideRequest.objects.filter(public_id=zero.data['request_id']).update(luggage_count=invalid)

    def test_optional_callback_explicit_consent_and_owner_only(self):
        bad=[{'contact_phone':'2025550123'},{'share_consent':True},{'contact_phone':'2025550123','share_consent':False},{'contact_phone':'','share_consent':True},{'contact_phone':'2025550123','share_consent':'true'},{'contact_phone':'123','share_consent':True},{'contact_phone':'+44 2075550123','share_consent':True}]
        for fields in bad:self.assertEqual(self.submit(self.trip(**fields)).status_code,400,fields)
        key=uuid4();r=self.submit(self.trip(contact_phone='(202) 555-0123',share_consent=True),key=key);self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(r.data['contact_phone'],'+12025550123');self.assertFalse(r.data['contact_phone_verified']);self.assertTrue(r.data['share_consent'])
        rider=self.client_for(self.rider);rid=r.data['request_id'];detail=URL+f'requests/{rid}/'
        self.assertEqual(rider.get(detail).data['contact_phone'],'+12025550123');self.assertEqual(self.client_for(self.other).get(detail).status_code,404)
        owner=self.client_for(self.owner,self.business);self.assertEqual(owner.get(URL+'business/requests/').data['results'][0]['contact_phone'],'+12025550123')
        self.assertEqual(self.client_for(self.foreign,self.foreign_business).get(URL+'business/requests/').data['count'],0)
        replay=self.submit(self.trip(contact_phone='+1 202 555 0123',share_consent=True),key=key);self.assertEqual(replay.data['request_id'],rid)
        self.assertEqual(self.submit(self.trip(contact_phone='2025550199',share_consent=True),key=key).status_code,409)
        with self.assertRaises(IntegrityError),transaction.atomic():AdvanceRideRequest.objects.filter(public_id=rid).update(contact_share_consent=False)
        self.assertFalse(Notification.objects.exists())

    def test_owner_only_account_profile_label_not_email_phone_or_raw_id(self):
        self.rider.email_verified=True;self.rider.save(update_fields=['email_verified'])
        PersonalIdentity.objects.update_or_create(user=self.rider,defaults={'display_name':'Fictional Rider One','phone':'5550000000','onboarding_completed':True})
        PersonalIdentity.objects.update_or_create(user=self.other,defaults={'display_name':'Unverified Other','onboarding_completed':True})
        first=self.submit();second=self.submit(user=self.other)
        self.assertEqual(first.status_code,201);self.assertEqual(second.status_code,201)
        self.assertNotIn('rider_display_name',first.data)
        rows=self.client_for(self.owner,self.business).get(URL+'business/requests/').data['results']
        indexed={r['request_id']:r for r in rows}
        self.assertEqual(indexed[first.data['request_id']]['rider_display_name'],'Fictional Rider One')
        self.assertEqual(indexed[first.data['request_id']]['rider_name_source'],'account_profile')
        self.assertEqual(indexed[second.data['request_id']]['rider_display_name'],'Rider name not available')
        for row in rows:
            self.assertNotIn('customer_id',row);self.assertNotIn('5550000000',str(row));self.assertNotIn(self.rider.email,str(row))
        self.assertEqual(self.client_for(self.foreign,self.foreign_business).get(URL+'business/requests/').data['count'],0)

    def test_disable_blocks_new_and_accept_but_preserves_pending_history(self):
        r=self.submit();rid=r.data['request_id'];detail=URL+f'requests/{rid}/';decision=URL+f'business/requests/{rid}/decision/'
        self.policy.enabled=False;self.policy.network_opt_in=False;self.policy.save(update_fields=['enabled','network_opt_in'])
        self.assertEqual(self.submit().status_code,404)
        owner=self.client_for(self.owner,self.business);self.assertEqual(owner.get(URL+'business/requests/').data['count'],1)
        self.assertEqual(self.client_for(self.rider).get(detail).status_code,200)
        self.assertEqual(owner.post(decision,{'decision':'ACCEPTED'},format='json').status_code,409)
        self.assertEqual(owner.post(decision,{'decision':'DECLINED'},format='json').status_code,200)

    def test_saved_first_exact_network_fallback_and_selected_identity(self):
        net=self.foreign_business;net.service_areas=[{'active':True,'area_type':'ZIP','values':['40202','40018'],'project_scope':'BOTH'}];net.save(update_fields=['service_areas']);net.services_offered.add(self.leaf)
        BusinessVerification.objects.create(business=net,status=BusinessVerification.Status.VERIFIED,verified_at=timezone.now(),email_verified=True,identity_verified=True,business_details_verified=True,license_verified=True,insurance_verified=True)
        np=AdvanceRidePolicy.objects.create(business=net,pilot_approved=True,enabled=True,network_opt_in=True,timezone_name='America/Chicago',preceding_day_cutoff=time(17,0))
        # The rider's compatible favorite wins; the other rider has no saved provider.
        saved=self.candidates().data;self.assertEqual(saved['match_type'],'SAVED');self.assertEqual([p['business_id'] for p in saved['candidates']],[self.business.pk])
        network=self.candidates(self.other).data;self.assertEqual(network['match_type'],'NETWORK');self.assertEqual({p['business_id'] for p in network['candidates']},{self.business.pk,net.pk})
        self.policy.network_opt_in=False;self.policy.save(update_fields=['network_opt_in'])
        self.assertEqual([p['business_id'] for p in self.candidates(self.other).data['candidates']],[net.pk])
        selected=self.trip(business_id=net.pk,policy_id=str(np.public_id),policy_revision=np.updated_at.isoformat())
        self.assertEqual(self.submit(selected).status_code,404)  # eligible saved route exists
        r=self.submit(selected,user=self.other);self.assertEqual(r.status_code,201,r.data);self.assertEqual(r.data['source'],'NETWORK');self.assertEqual(r.data['business_id'],net.pk)
        self.assertEqual(self.submit(self.trip(business_id=net.pk)).status_code,404)
        self.assertEqual(self.submit(self.trip(policy_id=str(np.public_id))).status_code,404)
        self.assertEqual(self.submit({**self.trip(),'source':'NETWORK'}).status_code,400)

    def test_both_exact_manual_zips_and_no_inferred_coverage(self):
        self.assertEqual(self.candidates(pickup='40202',destination='40202').data['match_type'],'SAVED')
        self.assertEqual(self.candidates(destination='99999').data['match_type'],'NONE')
        self.assertEqual(self.candidates(pickup='40202-1234').status_code,400)
        self.assertEqual(self.client_for(self.rider).get(URL+'candidates/',{'pickup_zip':'40202','destination_zip':'40018','pickup_address':'private'}).status_code,400)
        self.business.service_areas=[{'active':True,'area_type':'NATIONWIDE','values':[]},{'active':True,'area_type':'STATE','values':['KY']},{'active':True,'area_type':'ZIP','values':['40202','40018'],'project_scope':'COMMERCIAL'},{'active':True,'area_type':'ZIP','values':['40202','40018'],'minimum_project_amount':'10'},{'active':False,'area_type':'ZIP','values':['40202','40018']}];self.business.save(update_fields=['service_areas'])
        self.assertEqual(self.candidates().data['candidates'],[]);self.assertEqual(self.submit().status_code,404)
        self.business.service_areas=[{'active':True,'area_type':'ZIP','values':['40202']}];self.business.save(update_fields=['service_areas'])
        self.assertEqual(self.candidates().data['match_type'],'NONE')  # destination missing; base ZIP cannot fill it
        r=self.submit(self.trip(destination_zip='40202'));self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(r.data['pickup_zip'],r.data['destination_zip']);self.assertFalse(r.data['coverage_availability_verified'])

    def test_policy_revision_and_scope_rechecked_on_submit_and_accept(self):
        snapshot=self.trip();owner=self.client_for(self.owner,self.business)
        result=owner.patch(URL+'business/policy/',{'enabled':True,'timezone':'America/Kentucky/Louisville','preceding_day_cutoff':'18:00','network_opt_in':True},format='json');self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.submit(snapshot).status_code,409)
        self.policy.refresh_from_db();r=self.submit();self.assertEqual(r.status_code,201,r.data);rid=r.data['request_id']
        self.assertEqual(r.data['policy_revision'],self.policy.updated_at.isoformat());self.assertEqual(r.data['policy_id'],str(self.policy.public_id))
        self.business.service_areas=[{'active':True,'area_type':'ZIP','values':['40202']}];self.business.save(update_fields=['service_areas'])
        decision=URL+f'business/requests/{rid}/decision/'
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=NOW):
            self.assertEqual(owner.post(decision,{'decision':'ACCEPTED'},format='json').status_code,409)
            self.assertEqual(owner.post(decision,{'decision':'DECLINED'},format='json').status_code,200)

    def test_exact_delivery_and_courier_routing_remains_unchanged(self):
        rider=self.client_for(self.rider);root=self.leaf.parent.parent
        for group_key,leaf_key in (("package-delivery","scheduled-pickup"),("food-delivery","food-delivery")):
            group=ServiceCategory.objects.create(name=group_key,key=f"rideshare-delivery-mobility--{group_key}",parent=root)
            leaf=ServiceCategory.objects.create(name=leaf_key,key=f"rideshare-delivery-mobility--{group_key}--{leaf_key}",parent=group)
            self.business.services_offered.add(leaf)
            p={"category":leaf.pk,"title":"Synthetic non-passenger delivery","service_zip":"40202","service_address":"Synthetic street","is_marketplace":True}
            r=rider.post('/api/v1/service-requests/',p,format='json');self.assertEqual(r.status_code,201,r.data)
            self.assertTrue(marketplace_tickets_for_business(self.business).filter(pk=r.data['ticket_id']).exists())
            r=rider.post('/api/v1/service-requests/',{**p,"is_marketplace":False,"target_business":self.business.pk},format='json');self.assertEqual(r.status_code,201,r.data)
        self.assertFalse(AdvanceRideRequest.objects.exists())

    def test_generic_passenger_ride_routes_cannot_bypass_prior_day_or_named_business(self):
        rider=self.client_for(self.rider)
        for direct in (False,True):
            payload={'category':self.leaf.pk,'title':'Generic ride','service_zip':'40202','service_address':'Synthetic street','is_marketplace':not direct}
            if direct:payload['target_business']=self.business.pk
            self.assertEqual(rider.post('/api/v1/service-requests/',payload,format='json').status_code,400)
        self.assertEqual(rider.post('/api/v1/tickets/',{'category':self.leaf.pk,'assigned_business':self.business.pk},format='json').status_code,403)
        legacy=Ticket.objects.create(customer=self.rider,category=self.leaf,service_zip='40202',is_marketplace=True)
        self.assertFalse(marketplace_tickets_for_business(self.business).filter(pk=legacy.pk).exists())
        self.assertFalse(ServiceRequest.objects.exists());self.assertFalse(AdvanceRideRequest.objects.exists())


@override_settings(SYNCWORKS_ADVANCE_RIDE_ENABLED=True)
class AdvanceRideConcurrencyTests(Fixture,TransactionTestCase):
    def test_owner_accept_vs_decline_one_atomic_decision(self):
        if connection.vendor!='postgresql':self.skipTest('PostgreSQL row lock required')
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        r=self.submit();self.assertEqual(r.status_code,201,r.data);rid=r.data['request_id'];url=URL+f'business/requests/{rid}/decision/';barrier=Barrier(2)
        def decide(status):
            try:
                client=self.client_for(self.owner,self.business);barrier.wait(timeout=10)
                return client.post(url,{'decision':status},format='json').status_code
            finally:connections.close_all()
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=NOW), ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(decide,'ACCEPTED');b=pool.submit(decide,'DECLINED');results=[a.result(timeout=30),b.result(timeout=30)]
        self.assertEqual(sorted(results),[200,409]);row=AdvanceRideRequest.objects.get(public_id=rid);self.assertIn(row.status,('ACCEPTED','DECLINED'));self.assertIsNotNone(row.decided_at)

    def test_duplicate_customer_submission_one_atomic_receipt(self):
        if connection.vendor!='postgresql':self.skipTest('PostgreSQL row lock required')
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        key=uuid4();barrier=Barrier(2);url=URL+'requests/'
        def submit():
            try:
                client=self.client_for(self.rider);barrier.wait(timeout=10)
                r=client.post(url,self.trip(luggage_count=2),format='json',HTTP_IDEMPOTENCY_KEY=str(key));return r.status_code,r.data.get('request_id'),r.data.get('luggage_count')
            finally:connections.close_all()
        with patch('user_accounts.viewsets.advance_ride.timezone.now',return_value=NOW), ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(submit);b=pool.submit(submit);results=[a.result(timeout=30),b.result(timeout=30)]
        self.assertEqual(sorted(r[0] for r in results),[200,201]);self.assertEqual(results[0][1],results[1][1]);self.assertEqual([r[2] for r in results],[2,2]);self.assertEqual(AdvanceRideRequest.objects.count(),1);self.assertEqual(AdvanceRideRequest.objects.get().luggage_count,2)
