from django.contrib.auth import get_user_model
from django.db import transaction,connection,connections
from django.test import TransactionTestCase
from rest_framework.test import APITestCase,APIClient
from user_accounts.models import Business,FavoriteBusiness
from user_accounts.models.roles import Roles

CLAIM='/api/v1/me/favorites/businesses/claim/'
RESOLVE='/api/v1/me/business-cards/resolve/'


class FavoriteClaimFixture:
    def setUp(self):
        super().setUp();U=get_user_model()
        self.customer=U.objects.create_user(username='favorite-claim-rider',email='rider@example.invalid',role=Roles.CUSTOMER)
        self.other=U.objects.create_user(username='favorite-claim-other',email='other@example.invalid',role=Roles.CUSTOMER)
        self.owner=U.objects.create_user(username='favorite-claim-owner',email='owner@example.invalid',role=Roles.SBO)
        self.a=Business.objects.create(owner=self.owner,name='Reviewed business',business_card_code='SW-REVIEWED',is_active=True)
        self.b=Business.objects.create(owner=self.owner,name='Different business',business_card_code='SW-OTHER',is_active=True)

    def client_for(self,user=None):
        c=APIClient()
        if user:c.force_authenticate(user)
        return c

    def rotate(self):
        with transaction.atomic():
            a=Business.objects.select_for_update().get(pk=self.a.pk);b=Business.objects.select_for_update().get(pk=self.b.pk)
            a.business_card_code='SW-OLD-ROTATED';a.save(update_fields=['business_card_code'])
            b.business_card_code='SW-REVIEWED';b.save(update_fields=['business_card_code'])


class FavoriteClaimReviewTests(FavoriteClaimFixture,APITestCase):
    def test_matching_review_is_idempotent_and_customer_scoped(self):
        c=self.client_for(self.customer)
        preview=c.get(RESOLVE,{'code':'SW-REVIEWED'});self.assertEqual(preview.status_code,200);self.assertEqual(preview.data['business']['id'],self.a.pk)
        body={'code':'SW-REVIEWED','expected_business_id':self.a.pk}
        first=c.post(CLAIM,body,format='json');second=c.post(CLAIM,body,format='json')
        self.assertEqual(first.status_code,201,first.data);self.assertEqual(second.data['id'],first.data['id']);self.assertEqual(first.data['business']['id'],self.a.pk)
        self.assertEqual(FavoriteBusiness.objects.filter(customer=self.customer,business=self.a).count(),1)
        foreign=self.client_for(self.other);self.assertEqual(foreign.get('/api/v1/me/favorites/businesses/').data.get('results',[]),[])
        self.assertEqual(foreign.post(CLAIM,body,format='json').status_code,201)
        self.assertEqual(FavoriteBusiness.objects.filter(customer=self.other,business=self.a).count(),1)
        self.assertIn(self.client_for().post(CLAIM,body,format='json').status_code,(401,403))

    def test_stale_code_or_wrong_expected_never_mutates(self):
        c=self.client_for(self.customer);self.assertEqual(c.get(RESOLVE,{'code':'SW-REVIEWED'}).data['business']['id'],self.a.pk)
        wrong=c.post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':self.b.pk},format='json');self.assertEqual(wrong.status_code,409,wrong.data);self.assertFalse(FavoriteBusiness.objects.exists())
        self.rotate()
        stale=c.post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':self.a.pk},format='json');self.assertEqual(stale.status_code,409,stale.data)
        self.assertNotIn('Different business',str(stale.data));self.assertFalse(FavoriteBusiness.objects.exists())
        missing=c.post(CLAIM,{'code':'SW-NOT-FOUND','expected_business_id':self.a.pk},format='json');self.assertEqual(missing.status_code,409)
        self.assertEqual(c.post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':0},format='json').status_code,400)
        # Correct new review can be confirmed; ID alone is never sufficient.
        r=c.post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':self.b.pk},format='json');self.assertEqual(r.status_code,201);self.assertEqual(r.data['business']['id'],self.b.pk)

    def test_deactivated_review_is_stale_but_legacy_contract_preserved(self):
        c=self.client_for(self.customer);self.a.is_active=False;self.a.save(update_fields=['is_active'])
        self.assertEqual(c.post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':self.a.pk},format='json').status_code,409)
        self.assertFalse(FavoriteBusiness.objects.exists())
        r=c.post(CLAIM,{'code':'SW-OTHER'},format='json');self.assertEqual(r.status_code,201);self.assertEqual(r.data['business']['id'],self.b.pk)
        self.assertEqual(c.post(CLAIM,{'code':'SW-NOT-FOUND'},format='json').status_code,400)


class FavoriteClaimConcurrencyTests(FavoriteClaimFixture,TransactionTestCase):
    def test_reassignment_races_claim_never_saves_unreviewed_business(self):
        if connection.vendor!='postgresql':self.skipTest('PostgreSQL row lock required')
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.assertEqual(self.client_for(self.customer).get(RESOLVE,{'code':'SW-REVIEWED'}).data['business']['id'],self.a.pk)
        barrier=Barrier(2)
        def claim():
            try:
                barrier.wait(timeout=10)
                return self.client_for(self.customer).post(CLAIM,{'code':'SW-REVIEWED','expected_business_id':self.a.pk},format='json').status_code
            finally:connections.close_all()
        def rotate():
            try:barrier.wait(timeout=10);self.rotate()
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(claim);b=pool.submit(rotate);result=a.result(timeout=30);b.result(timeout=30)
        self.assertIn(result,(201,409));self.assertFalse(FavoriteBusiness.objects.filter(customer=self.customer,business=self.b).exists())
        self.assertEqual(FavoriteBusiness.objects.filter(customer=self.customer,business=self.a).count(),1 if result==201 else 0)
