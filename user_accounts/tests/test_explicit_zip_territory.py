import json
from unittest.mock import patch
from uuid import uuid4
from pathlib import Path
from tempfile import TemporaryDirectory

from rest_framework.test import APITestCase
from user_accounts.models import AuditLog, User, Business, BusinessMember, BusinessAccessControl, FavoriteBusiness, ServiceCategory, Ticket
from user_accounts.models.roles import Roles
from user_accounts.services.tickets import marketplace_tickets_for_business, is_ticket_eligible_for_business, build_marketplace_match_explanation
from user_accounts.services.zip_territory import explicit_zip_codes, TERRITORY_ID, territory_mode, territory_coverage


class ExplicitZipTerritoryTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='territory-owner',email='owner@example.invalid',role=Roles.SBO)
        self.customer = User.objects.create_user(username='territory-customer',email='customer@example.invalid',role=Roles.CUSTOMER)
        self.other = User.objects.create_user(username='territory-other',email='other@example.invalid',role=Roles.SBO)
        self.employee = User.objects.create_user(username='territory-employee',email='employee@example.invalid',role=User.ROLE_EMPLOYEE)
        self.root = ServiceCategory.objects.create(name='Fixture services',key='territory-fixture')
        self.leaf = ServiceCategory.objects.create(name='Fixture HVAC',key='territory-fixture-hvac',parent=self.root)
        self.wrong = ServiceCategory.objects.create(name='Fixture Plumbing',key='territory-fixture-plumbing',parent=self.root)
        self.legacy = [{'id':'state-rule','area_type':'STATE','values':['AL'],'project_scope':'BOTH','active':True}, {'id':'another-zip','area_type':'ZIP','values':['36104'],'project_scope':'BOTH','active':True}]
        self.business = Business.objects.create(name='Synthetic owner company',owner=self.owner,base_zip='36104',service_radius_miles=25,service_areas=self.legacy,accepts_marketplace_tickets=True,business_presence_mode=Business.PRESENCE_ON_SITE,business_email='private@example.invalid')
        self.business.services_offered.add(self.leaf)
        self.url=f'/api/v1/businesses/{self.business.pk}/territory/'
        self.client.force_authenticate(self.owner)
        self.geo=patch('user_accounts.services.tickets._zip_geo_parts', return_value={'zip':'36104','state':'AL'}); self.geo_mock=self.geo.start();self.addCleanup(self.geo.stop)
        self.radius=patch('user_accounts.services.tickets._zip_within_radius',return_value=True); self.radius_mock=self.radius.start();self.addCleanup(self.radius.stop)

    def config(self,codes,mode="ZIP_ONLY"):
        self.client.force_authenticate(self.owner)
        r=self.client.patch(self.url,{'mode':mode,'zip_codes':codes},format='json');self.assertEqual(r.status_code,200,r.data)
        self.business.refresh_from_db();return r.data

    def ticket(self, zipcode, category=None):
        return Ticket.objects.create(customer=self.customer,category=category or self.leaf,service_zip=zipcode,is_marketplace=True,status=Ticket.Status.NEW)

    def suggestions(self,zipcode='36117',category=None,preference='Mobile visit'):
        return self.client.get('/api/v1/me/favorites/businesses/eligible/',{'category_id':(category or self.leaf).pk,'service_zip':zipcode,'preference':preference})

    def test_owner_only_exact_list_validation_and_legacy_preservation(self):
        self.assertEqual(self.client.get(self.url).data['mode'],'LEGACY')
        for invalid in ('36117',[36117],['1234'],['１２３４５'],['36117-1234'],['36117','36117'],['36117 '] ,['00000']*501):
            r=self.client.patch(self.url,{'mode':'ZIP_ONLY','zip_codes':invalid},format='json');self.assertEqual(r.status_code,400,r.data)
        self.assertEqual(self.client.patch(self.url,{'zip_codes':[],'mode':'LEGACY'},format='json').status_code,400)
        r=self.config(['36117','00301']);self.assertEqual(r['zip_codes'],['00301','36117']);self.assertEqual(r['mode'],'ZIP_ONLY');self.assertFalse(r['coverage_availability_verified']);self.assertTrue(r['can_edit']);self.assertEqual(r['business_id'],self.business.pk)
        self.assertEqual(self.business.service_areas[:2],self.legacy);self.assertEqual((self.business.base_zip,self.business.service_radius_miles),('36104',25))
        self.config(['00301','36117']);self.assertEqual(AuditLog.objects.filter(action='BUSINESS_EXPLICIT_ZIP_TERRITORY_UPDATED').count(),1)
        membership=BusinessMember.objects.create(business=self.business,user=self.employee,is_active=True,can_manage_settings=True)
        self.assertIn(self.client.get(f'/api/v1/business-members/{membership.pk}/territory/').status_code,(404,405))
        for actor in (self.employee,self.customer,self.other):
            self.client.force_authenticate(actor)
            self.assertIn(self.client.get(self.url).status_code,(403,404));self.assertIn(self.client.patch(self.url,{'zip_codes':[]},format='json').status_code,(403,404))
        self.business.refresh_from_db();self.assertEqual(explicit_zip_codes(self.business),['00301','36117'])

    def test_generic_patch_cannot_remove_or_change_reserved_rule(self):
        self.config(['36117'])
        reserved=self.business.service_areas[-1]
        url=f'/api/v1/businesses/{self.business.pk}/'
        r=self.client.patch(url,{'service_areas':[]},format='json');self.assertEqual(r.status_code,200,r.data)
        self.business.refresh_from_db();self.assertEqual(self.business.service_areas,[reserved])
        r=self.client.patch(url,{'service_areas':[reserved]},format='json');self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(self.client.patch(url,{'service_areas':[dict(reserved,values=['33101'])]},format='json').status_code,400)
        self.business.refresh_from_db();self.assertEqual(explicit_zip_codes(self.business),['36117'])
        self.assertEqual(self.client.post('/api/v1/businesses/',{'name':'Not created','service_areas':[reserved]},format='json').status_code,400)

    def test_explicit_mode_overrides_base_radius_broad_and_exact_leaf(self):
        self.config(['36117','36118'])
        yes=[self.ticket('36117'),self.ticket('36118-1234')]
        no=[self.ticket('36104'),self.ticket('33101'),self.ticket('36117',self.wrong),self.ticket('36117',self.root),self.ticket('garbage')]
        self.assertEqual(set(marketplace_tickets_for_business(self.business).values_list('pk',flat=True)),{t.pk for t in yes})
        for ticket in yes:
            self.assertEqual(build_marketplace_match_explanation(ticket,self.business)['match_type'],'EXPLICIT_ZIP')
        for ticket in no:
            self.assertFalse(is_ticket_eligible_for_business(ticket,self.business));self.assertFalse(build_marketplace_match_explanation(ticket,self.business)['matched'])
        self.config([]);self.assertFalse(marketplace_tickets_for_business(self.business).exists());self.geo_mock.assert_not_called();self.radius_mock.assert_not_called()

    def test_malformed_or_duplicate_stored_reserved_rule_holds_all_routing(self):
        self.config(['36117']);rule=self.business.service_areas[-1];t=self.ticket('36117')
        for broken in ([dict(rule,active=False)],[dict(rule,values=[36117])],[rule,rule]):
            self.business.service_areas=self.legacy+broken;self.business.save(update_fields=['service_areas']);self.assertEqual(explicit_zip_codes(self.business),[]);self.assertFalse(is_ticket_eligible_for_business(t,self.business))
        self.config(['36117']);self.assertTrue(is_ticket_eligible_for_business(t,self.business))

    def test_legacy_behavior_not_silently_changed(self):
        t=self.ticket('36104');self.assertTrue(is_ticket_eligible_for_business(t,self.business))
        # Existing legacy broad rules/radius are separate and unchanged; new suggestions only exact.
        self.assertTrue(is_ticket_eligible_for_business(self.ticket('33101'),self.business))
        FavoriteBusiness.objects.create(customer=self.customer,business=self.business)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.suggestions('33101').data['candidates'],[])
        self.assertEqual(self.suggestions('36104').data['candidates'][0]['coverage_mode'],'LEGACY')

    def test_saved_suggestions_exact_account_leaf_zip_presence_and_minimal_projection(self):
        self.config(['36117'])
        FavoriteBusiness.objects.create(customer=self.other,business=self.business)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.suggestions().data['candidates'],[])
        FavoriteBusiness.objects.create(customer=self.customer,business=self.business)
        for name,leaf,presence,zipcode in [('unrelated',self.wrong,Business.PRESENCE_ON_SITE,'36117'),('remote',self.leaf,Business.PRESENCE_ON_SITE,'33101'),('online',self.leaf,Business.PRESENCE_ONLINE,'36117'),('group',self.root,Business.PRESENCE_ON_SITE,'36117')]:
            b=Business.objects.create(name=name,owner=self.other,base_zip=zipcode,business_presence_mode=presence); b.services_offered.add(leaf);FavoriteBusiness.objects.create(customer=self.customer,business=b)
        self.business.accepts_marketplace_tickets=False;self.business.save(update_fields=['accepts_marketplace_tickets'])
        r=self.suggestions();self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data,{'category_id':self.leaf.pk,'service_zip':'36117','preference':'Mobile visit','coverage_availability_verified':False,'unknown_radius_count':0,'candidates':[{'business_id':self.business.pk,'business_name':self.business.name,'coverage_mode':'ZIP_ONLY','coverage_match':'EXPLICIT_ZIP'}]})
        self.assertNotIn('private@example.invalid',json.dumps(r.data))
        self.assertEqual(self.suggestions('36104').data['candidates'],[]);self.assertEqual(self.suggestions(preference='Drop-off').data['candidates'],[]);self.assertEqual(self.suggestions(category=self.root).data['candidates'],[])
        for path in ('?category_id=oops&service_zip=36117','?category_id=1&service_zip=36117-1234','?category_id=1&service_zip=36117&service_zip=36104','?category_id=1&service_zip=36117&business_id=1'):
            self.assertEqual(self.client.get('/api/v1/me/favorites/businesses/eligible/'+path).status_code,400)
        BusinessAccessControl.objects.update_or_create(business=self.business,defaults={'is_locked':True});self.assertEqual(self.suggestions().data['candidates'],[])
        self.assertFalse(Ticket.objects.exists())

    def test_passenger_held_courier_eligible(self):
        self.config(['36117']);FavoriteBusiness.objects.create(customer=self.customer,business=self.business)
        ride=ServiceCategory.objects.create(name='Scheduled ride',key='rideshare-delivery-mobility--ride-share-driver--scheduled-ride')
        courier=ServiceCategory.objects.create(name='Package delivery',key='rideshare-delivery-mobility--package-delivery--same-day-package-delivery')
        self.business.services_offered.add(ride,courier);self.client.force_authenticate(self.customer)
        self.assertEqual(self.suggestions(category=ride).data['candidates'],[]);self.assertEqual(len(self.suggestions(category=courier).data['candidates']),1)

    def test_candidate_change_rechecked_at_direct_submit_and_legacy_target_held(self):
        self.config(['36117']);FavoriteBusiness.objects.create(customer=self.customer,business=self.business)
        self.client.force_authenticate(self.customer);self.assertEqual(len(self.suggestions().data['candidates']),1)
        self.config(['36118']);self.client.force_authenticate(self.customer)
        data={'category':self.leaf.pk,'title':'Fixture request','service_address':'1 Fictional Road','service_zip':'36117','is_marketplace':False,'target_business':self.business.pk}
        marked=dict(data,description='Fixture\nSyncWorks Intake: '+json.dumps({'schema':'syncworks_universal_ticket_intake_v1','concierge_verified_leaf':self.leaf.key,'concierge_fulfillment_preference':'Mobile visit','contact_preference':'email','customer_email':'customer@example.invalid','best_phone':''}))
        for payload in (data,marked,dict(data,service_zip='36118',category=self.wrong.pk)):
            r=self.client.post('/api/v1/service-requests/',payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()));self.assertEqual(r.status_code,400,r.data)
        self.assertFalse(Ticket.objects.exists())
        r=self.client.post('/api/v1/service-requests/',dict(data,service_zip='36118'),format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()));self.assertEqual(r.status_code,201,r.data);self.assertEqual(Ticket.objects.get().assigned_business_id,self.business.pk)
        r=self.client.post('/api/v1/service-requests/',dict(marked,service_zip='36118'),format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()));self.assertEqual(r.status_code,201,r.data);self.assertEqual(Ticket.objects.count(),2)
        self.geo_mock.assert_not_called();self.radius_mock.assert_not_called()

    def test_marketplace_claim_and_assignment_recheck_current_territory(self):
        self.config(['36117']);t=self.ticket('36117');self.assertTrue(marketplace_tickets_for_business(self.business).filter(pk=t.pk).exists())
        self.config(['36118']);url=f'/api/v1/tickets/{t.pk}/'
        self.assertIn(self.client.post(url+'accept/',{},format='json',HTTP_X_BUSINESS_ID=str(self.business.pk)).status_code,(403,404))
        self.client.force_authenticate(self.customer);self.assertEqual(self.client.post(url+'assign-sbo/',{'business_id':self.business.pk},format='json').status_code,403)
        t.refresh_from_db();self.assertIsNone(t.assigned_business_id)
        self.config(['36117']);r=self.client.post(url+'accept/',{},format='json',HTTP_X_BUSINESS_ID=str(self.business.pk));self.assertEqual(r.status_code,200,r.data)
        t.refresh_from_db();self.assertEqual(t.assigned_business_id,self.business.pk)
        # Removing territory does not retroactively cancel or reassign accepted work.
        self.config([]);t.refresh_from_db();self.assertEqual(t.assigned_business_id,self.business.pk);self.assertEqual(t.status,Ticket.Status.ACCEPTED)


    def test_combined_empty_list_preserves_base_and_local_radius_but_not_broad_rules(self):
        with TemporaryDirectory() as directory:
            cache=Path(directory)/'US.txt'
            with patch('user_accounts.services.zip_territory._postal_cache_path',return_value=cache):
                response=self.config([],mode='COMBINED')
                self.assertEqual(response['mode'],'COMBINED');self.assertEqual(response['recommended_mode'],'COMBINED');self.assertEqual(response['radius_evidence'],'UNKNOWN');self.assertEqual(response['radius_basis'],'ZIP_CENTROID_STRAIGHT_LINE')
                base=self.ticket('36104');near=self.ticket('36117');far=self.ticket('33101');unknown=self.ticket('99999')
                self.assertTrue(is_ticket_eligible_for_business(base,self.business));self.assertEqual(territory_coverage(self.business,'36104')['match_type'],'PRIMARY_ZIP')
                self.assertFalse(is_ticket_eligible_for_business(near,self.business));self.assertEqual(territory_coverage(self.business,'36117')['match_type'],'RADIUS_UNKNOWN');self.assertEqual(build_marketplace_match_explanation(near,self.business)['coverage_status'],'RADIUS_UNKNOWN')
                cache.write_text('country_code,postal_code,latitude,longitude\nUS,36104,32.37,-86.30\nUS,36117,32.40,-86.20\nUS,33101,25.77,-80.20\nUS,99999,nan,-86.20\nCA,00001,32.40,-86.20\nUS,00002,32.40,-86.20\nUS,00002,25.77,-80.20\n',encoding='utf-8')
                self.assertEqual(self.client.get(self.url).data['radius_evidence'],'LOCAL_POSTAL_DATA_AVAILABLE')
                self.assertEqual(set(marketplace_tickets_for_business(self.business).values_list('pk',flat=True)),{base.pk,near.pk})
                self.assertEqual(build_marketplace_match_explanation(near,self.business)['match_type'],'LOCAL_RADIUS')
                self.assertEqual(territory_coverage(self.business,'33101')['match_type'],'OUTSIDE_COVERAGE');self.assertFalse(is_ticket_eligible_for_business(far,self.business));self.assertEqual(build_marketplace_match_explanation(far,self.business)['coverage_status'],'OUTSIDE_COVERAGE')
                self.assertEqual(territory_coverage(self.business,'00002')['match_type'],'RADIUS_UNKNOWN');self.assertEqual(territory_coverage(self.business,'99999')['match_type'],'RADIUS_UNKNOWN');self.assertFalse(is_ticket_eligible_for_business(unknown,self.business))
                self.config(['33101'],mode='COMBINED');self.assertTrue(is_ticket_eligible_for_business(far,self.business));self.assertEqual(territory_coverage(self.business,'33101')['match_type'],'EXPLICIT_ZIP')
                self.config([],mode='ZIP_ONLY');self.assertFalse(marketplace_tickets_for_business(self.business).exists())
                self.geo_mock.assert_not_called();self.radius_mock.assert_not_called()

    def test_combined_never_widens_oversized_legacy_radius(self):
        self.business.service_radius_miles=500;self.business.save(update_fields=['service_radius_miles'])
        with TemporaryDirectory() as directory:
            cache=Path(directory)/'US.txt';cache.write_text('country_code,postal_code,latitude,longitude\nUS,36104,32.37,-86.30\nUS,00003,36.70,-86.30\n',encoding='utf-8')
            with patch('user_accounts.services.zip_territory._postal_cache_path',return_value=cache):
                result=self.config([],mode='COMBINED');self.assertEqual(result['service_radius_miles'],500);self.assertEqual(result['effective_service_radius_miles'],200)
                match=territory_coverage(self.business,'00003');self.assertGreater(match['distance_miles'],200);self.assertLess(match['distance_miles'],500);self.assertEqual(match['match_type'],'OUTSIDE_COVERAGE')
                self.assertFalse(is_ticket_eligible_for_business(self.ticket('00003'),self.business))
                self.config(['00003'],mode='COMBINED');self.assertTrue(is_ticket_eligible_for_business(self.ticket('00003'),self.business))
                self.geo_mock.assert_not_called();self.radius_mock.assert_not_called()

    def test_combined_saved_suggestions_and_actual_submission_use_same_evidence(self):
        with TemporaryDirectory() as directory:
            cache=Path(directory)/'US.txt'
            cache.write_text('country_code,postal_code,latitude,longitude\nUS,36104,32.37,-86.30\nUS,36117,32.40,-86.20\nUS,33101,25.77,-80.20\n',encoding='utf-8')
            with patch('user_accounts.services.zip_territory._postal_cache_path',return_value=cache):
                self.config([],mode='COMBINED');FavoriteBusiness.objects.create(customer=self.customer,business=self.business);self.client.force_authenticate(self.customer)
                self.assertEqual(self.suggestions('36104').data['candidates'][0]['coverage_match'],'PRIMARY_ZIP')
                self.assertEqual(self.suggestions('36117').data['candidates'][0]['coverage_match'],'LOCAL_RADIUS')
                self.assertEqual(self.suggestions('33101').data['unknown_radius_count'],0);self.assertEqual(self.suggestions('33101').data['candidates'],[])
                self.assertEqual(self.suggestions('99999').data['unknown_radius_count'],1);self.assertEqual(self.suggestions('99999').data['candidates'],[])
                self.assertEqual(self.suggestions('99999',category=self.wrong).data['unknown_radius_count'],0)
                payload={'category':self.leaf.pk,'title':'Combined synthetic request','service_address':'1 Fictional Road','service_zip':'36117','is_marketplace':False,'target_business':self.business.pk,'description':'Fixture\nSyncWorks Intake: '+json.dumps({'schema':'syncworks_universal_ticket_intake_v1','concierge_verified_leaf':self.leaf.key,'concierge_fulfillment_preference':'Mobile visit','contact_preference':'email','customer_email':'customer@example.invalid','best_phone':''})}
                # Cache disappears between suggestion and submit: fail closed; no downloader.
                cache.unlink();r=self.client.post('/api/v1/service-requests/',payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()));self.assertEqual(r.status_code,400,r.data);self.assertFalse(Ticket.objects.exists())
                self.config(['36117'],mode='COMBINED');self.client.force_authenticate(self.customer);r=self.client.post('/api/v1/service-requests/',payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()));self.assertEqual(r.status_code,201,r.data)
                self.assertEqual(self.suggestions('36117').data['candidates'][0]['coverage_match'],'EXPLICIT_ZIP');self.geo_mock.assert_not_called();self.radius_mock.assert_not_called()

    def test_mode_malformed_or_legacy_reserved_rule_never_expands_to_combined(self):
        self.assertEqual(self.client.patch(self.url,{'zip_codes':['36117']},format='json').status_code,400)
        for invalid in (None,[],{},'STATE','LEGACY'):
            self.assertEqual(self.client.patch(self.url,{'mode':invalid,'zip_codes':[]},format='json').status_code,400)
        self.config(['36117'],mode='COMBINED');rule=self.business.service_areas[-1]
        # Missing mode is old held ZIP_ONLY, not an opt-in to combined.
        old={k:v for k,v in rule.items() if k!='coverage_mode'}
        self.business.service_areas=self.legacy+[old];self.business.save(update_fields=['service_areas']);self.assertEqual(territory_mode(self.business),'ZIP_ONLY');self.assertFalse(is_ticket_eligible_for_business(self.ticket('36104'),self.business))
        for malformed in ([],{},'STATE'):
            self.business.service_areas=self.legacy+[dict(rule,coverage_mode=malformed)];self.business.save(update_fields=['service_areas']);self.assertEqual(territory_mode(self.business),'ZIP_ONLY');self.assertEqual(explicit_zip_codes(self.business),[])


from concurrent.futures import ThreadPoolExecutor
from threading import Event
from django.db import close_old_connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from rest_framework.test import APIClient
from user_accounts.services.zip_territory import replace_explicit_territory


class ExplicitZipTerritoryRaceTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_direct_submission_waits_for_territory_change_and_rechecks(self):
        owner=User.objects.create_user(username='territory-race-owner',role=Roles.SBO)
        customer=User.objects.create_user(username='territory-race-customer',role=Roles.CUSTOMER)
        leaf=ServiceCategory.objects.create(name='Race fixture leaf',key='territory-race-leaf')
        business=Business.objects.create(owner=owner,name='Race fixture company',business_presence_mode=Business.PRESENCE_ON_SITE,base_zip='36117',service_radius_miles=25,service_areas=replace_explicit_territory([],['36117'],'COMBINED'))
        business.services_offered.add(leaf);FavoriteBusiness.objects.create(customer=customer,business=business)
        started=Event()
        payload={'category':leaf.pk,'title':'Fixture race request','service_address':'1 Fictional Road','service_zip':'36117','target_business':business.pk,'is_marketplace':False}
        def submit():
            close_old_connections()
            try:
                client=APIClient();client.force_authenticate(User.objects.get(pk=customer.pk));started.set()
                return client.post('/api/v1/service-requests/',payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4())).status_code
            finally: close_old_connections()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                locked=Business.objects.select_for_update().get(pk=business.pk)
                locked.service_areas=replace_explicit_territory(locked.service_areas,['36118'],'ZIP_ONLY');locked.save(update_fields=['service_areas'])
                future=pool.submit(submit);self.assertTrue(started.wait(5))
            self.assertEqual(future.result(timeout=15),400)
        self.assertFalse(Ticket.objects.filter(customer=customer).exists())
