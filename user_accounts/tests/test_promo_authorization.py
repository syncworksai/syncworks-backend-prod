from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from user_accounts.models.business import Business, BusinessMember
from user_accounts.models.promo import PromoCode, PromoRedemption
from user_accounts.models.user_billing import UserBillingProfile
from user_accounts.viewsets.auth import UpgradeToSboPromoAPIView

User=get_user_model()
CODES="/api/v1/platform/promos/"
REDEMPTIONS="/api/v1/platform/promo-redemptions/"
REDEEM="/api/v1/auth/upgrade-to-sbo-promo/"

def make_user(name, **kw):
    return User.objects.create_user(username=name, email=f"{name}@example.test", password="SyntheticOnly123!", email_verified=True, **kw)

@override_settings(SW_PROMO_UPGRADE_ENABLED=True, SW_PROMO_UPGRADE_CODE="SYNTHETIC-LEGACY")
class PromoAuthorizationTests(TestCase):
    def setUp(self):
        self.admin=make_user("promo-admin",is_platform_admin=True)
        self.owner=make_user("promo-owner")
        self.other=make_user("promo-other",is_staff=True)
        self.business=Business.objects.create(name="Synthetic owner business",owner=self.owner)
        self.foreign=Business.objects.create(name="Synthetic foreign business",owner=self.other)
        self.promo=PromoCode.objects.create(code="SYNTHETIC-CAPPED",waive_subscriptions=True,max_redemptions=1,created_by=self.admin)
        self.client=APIClient()

    def test_anonymous_and_regular_staff_cannot_list_retrieve_create_update_delete_or_list_redemptions(self):
        for user in (None,self.other,self.owner):
            self.client.force_authenticate(user)
            detail=f"{CODES}{self.promo.id}/"
            for response in (self.client.get(CODES),self.client.get(detail),self.client.get(REDEMPTIONS),
                             self.client.post(CODES,{"code":"FORBIDDEN","billing_exempt":True},format="json"),
                             self.client.patch(detail,{"billing_exempt":True},format="json"),
                             self.client.put(detail,{"code":"FORBIDDEN"},format="json"),
                             self.client.delete(detail)):
                self.assertIn(response.status_code,(401,403),response.data)
                self.assertNotIn("SYNTHETIC-CAPPED",str(response.data))
        self.assertEqual(PromoCode.objects.count(),1)
        self.promo.refresh_from_db()
        self.assertFalse(self.promo.billing_exempt)

    def test_admin_read_status_and_safe_code_creation_update_deletion(self):
        self.client.force_authenticate(self.admin)
        detail=f"{CODES}{self.promo.id}/"
        read=self.client.get(detail)
        self.assertEqual(read.status_code,200,read.data)
        self.assertTrue(read.data["waive_subscriptions"])
        self.assertFalse(read.data["billing_exempt"])
        self.assertEqual(self.client.post(CODES,{"code":"synthetic-capped"},format="json").status_code,400)
        created=self.client.post(CODES,{"code":"synthetic-new","max_redemptions":2},format="json")
        self.assertEqual(created.status_code,201,created.data)
        row=PromoCode.objects.get(code="SYNTHETIC-NEW")
        self.assertEqual(row.created_by,self.admin)
        self.assertFalse(row.waive_subscriptions)
        self.assertEqual(self.client.patch(f"{CODES}{row.id}/",{"is_active":False},format="json").status_code,200)
        self.assertEqual(self.client.delete(f"{CODES}{row.id}/").status_code,204)
        self.assertFalse(PromoCode.objects.filter(pk=row.pk).exists())

    def assertNoGrant(self,user,business=None):
        user.refresh_from_db()
        self.assertEqual(user.role,User.ROLE_CUSTOMER)
        self.assertFalse(UserBillingProfile.objects.filter(user=user,beta_access_granted=True).exists())
        if business:
            business.refresh_from_db()
            self.assertFalse(business.billing_exempt)
            self.assertFalse(business.subscriptions_exempt)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.redemption_count,0)
        self.assertFalse(PromoRedemption.objects.exists())

    def test_missing_foreign_and_nonowner_membership_denied_before_any_grant(self):
        self.client.force_authenticate(self.other)
        BusinessMember.objects.create(business=self.business,user=self.other,role="MANAGER",is_active=True)
        for bad,status in ((self.business.id,403),(999999999,404),("bad",400),(True,400),(None,400),(0,400),("1234567890123456789012345",400)):
            r=self.client.post(REDEEM,{"code":self.promo.code,"business_id":bad},format="json")
            self.assertEqual(r.status_code,status,r.data)
            self.assertNoGrant(self.other,self.business)

    def test_limited_code_requires_owner_business_even_if_shared_header_present(self):
        self.client.force_authenticate(self.owner)
        r=self.client.post(REDEEM,{"code":self.promo.code},format="json",HTTP_X_BUSINESS_ID=str(self.business.id))
        self.assertEqual(r.status_code,400,r.data)
        self.assertNoGrant(self.owner,self.business)

    def test_owner_waives_subscriptions_not_full_billing_and_repeat_is_idempotent(self):
        self.client.force_authenticate(self.owner)
        payload={"code":self.promo.code,"business_id":self.business.id}
        r=self.client.post(REDEEM,payload,format="json")
        self.assertEqual(r.status_code,200,r.data)
        self.assertTrue(r.data["subscriptions_exempt"])
        self.assertFalse(r.data["billing_exempt"])
        self.business.refresh_from_db()
        self.assertFalse(self.business.billing_exempt)
        self.assertTrue(self.business.subscriptions_exempt)
        self.assertEqual(self.client.post(REDEEM,payload,format="json").status_code,200)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.redemption_count,1)
        self.assertEqual(PromoRedemption.objects.count(),1)
        self.assertEqual(BusinessMember.objects.get(business=self.business,user=self.owner).role,BusinessMember.ROLE_OWNER)
        self.client.force_authenticate(self.other)
        denied=self.client.post(REDEEM,{"code":self.promo.code,"business_id":self.foreign.id},format="json")
        self.assertEqual(denied.status_code,400,denied.data)
        self.other.refresh_from_db()
        self.assertEqual(self.other.role,User.ROLE_CUSTOMER)
        self.assertFalse(UserBillingProfile.objects.filter(user=self.other,beta_access_granted=True).exists())
        self.client.force_authenticate(self.admin)
        detail=f"{CODES}{self.promo.id}/"
        self.assertEqual(self.client.patch(detail,{"max_redemptions":0},format="json").status_code,400)
        self.assertEqual(self.client.patch(detail,{"code":"CHANGED"},format="json").status_code,400)
        self.assertEqual(self.client.delete(detail).status_code,400)
        self.assertEqual(self.client.patch(detail,{"is_active":False},format="json").status_code,200)
        self.assertEqual(PromoRedemption.objects.count(),1)

    def test_inactive_or_expired_code_does_not_grant(self):
        self.client.force_authenticate(self.owner)
        for update in ({"is_active":False},{"is_active":True,"expires_at":timezone.now()-timezone.timedelta(days=1)}):
            PromoCode.objects.filter(pk=self.promo.pk).update(**update)
            r=self.client.post(REDEEM,{"code":self.promo.code,"business_id":self.business.id},format="json")
            self.assertEqual(r.status_code,400,r.data)
            self.assertNoGrant(self.owner,self.business)

    def test_late_failure_rolls_back_all_earlier_mutations(self):
        self.client.force_authenticate(self.owner)
        with patch("user_accounts.viewsets.auth._ensure_owner_membership_and_upgrade_user",side_effect=RuntimeError("Synthetic transaction rollback")):
            with self.assertRaises(RuntimeError):
                self.client.post(REDEEM,{"code":self.promo.code,"business_id":self.business.id},format="json")
        self.assertNoGrant(self.owner,self.business)

    def test_unlimited_prebusiness_grant_preserves_legitimate_legacy_flow(self):
        unlimited=PromoCode.objects.create(code="SYNTHETIC-UNLIMITED",waive_subscriptions=True)
        self.client.force_authenticate(self.owner)
        r=self.client.post(REDEEM,{"code":unlimited.code},format="json")
        self.assertEqual(r.status_code,200,r.data)
        self.assertTrue(r.data["needs_business_setup"])
        self.assertTrue(r.data["subscriptions_exempt"])
        self.assertFalse(r.data["billing_exempt"])
        unlimited.refresh_from_db()
        self.assertEqual(unlimited.redemption_count,0)
        self.assertFalse(PromoRedemption.objects.exists())

@override_settings(SW_PROMO_UPGRADE_ENABLED=True, SW_PROMO_UPGRADE_CODE="SYNTHETIC-LEGACY")
class PromoConcurrentCapTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_final_slot_grants_exactly_one_business(self):
        promo=PromoCode.objects.create(code="SYNTHETIC-FINAL",waive_subscriptions=True,max_redemptions=1)
        participants=[make_user("promo-concurrent-a"),make_user("promo-concurrent-b")]
        businesses=[Business.objects.create(name=f"Concurrency {i}",owner=user) for i,user in enumerate(participants)]
        barrier=Barrier(2)
        def redeem(user_id,business_id):
            close_old_connections()
            try:
                user=User.objects.get(pk=user_id)
                request=APIRequestFactory().post(REDEEM,{"code":promo.code,"business_id":business_id},format="json")
                force_authenticate(request,user=user)
                barrier.wait(timeout=15)
                return UpgradeToSboPromoAPIView.as_view()(request).status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=[pool.submit(redeem,user.pk,business.pk) for user,business in zip(participants,businesses)]
            self.assertEqual(sorted(future.result(timeout=30) for future in results),[200,400])
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,1)
        self.assertEqual(PromoRedemption.objects.filter(promo=promo).count(),1)
        self.assertEqual(Business.objects.filter(pk__in=[b.pk for b in businesses],subscriptions_exempt=True).count(),1)
        self.assertEqual(UserBillingProfile.objects.filter(user__in=participants,beta_access_granted=True).count(),1)
