from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import serializers
from rest_framework.test import APIClient

from user_accounts.models.business import Business
from user_accounts.models.promo import PromoCode, PromoRedemption
from user_accounts.models.user_billing import UserBillingProfile
from user_accounts.serializers.auth import RegisterSerializer

User=get_user_model()
REG="/api/v1/auth/register/"
LEGACY_CREATE="/api/v1/me/businesses/create/"
NATIVE_CREATE="/api/v1/businesses/"

def user(name):
    return User.objects.create_user(username=name,email=f"{name}@example.test",password="SyntheticOnly123!",email_verified=True)

@override_settings(SW_PROMO_UPGRADE_ENABLED=True,SW_PROMO_UPGRADE_CODE="SYNTHETIC-LEGACY",
    AUTH_VERIFICATION_BYPASS_EMAILS=["promo-signup-limited@example.test","promo-signup-unlimited@example.test","promo-signup-stale@example.test"])
class PromoInheritanceTests(TestCase):
    def setUp(self):
        self.client=APIClient()
        self.owner=user("promo-inheritance-owner")
        self.client.force_authenticate(self.owner)

    def grant(self,code,billing=False,waived=True):
        profile,_=UserBillingProfile.objects.get_or_create(user=self.owner)
        profile.grant_beta_access(code=code,billing_exempt=billing,subscriptions_waived=waived)
        profile.save()
        return profile

    def create_legacy(self,name,**extra):
        r=self.client.post(LEGACY_CREATE,{"name":name,**extra},format="json")
        self.assertEqual(r.status_code,201,r.data)
        return Business.objects.get(id=r.data["business_id"])

    def register_payload(self,suffix,code):
        return {"email":f"promo-signup-{suffix}@example.test","username":f"promo-signup-{suffix}","password":"SyntheticPassword123!","confirm_password":"SyntheticPassword123!","first_name":"Synthetic","last_name":"User","registration_source":"WEB","promo_code":code}

    def test_capped_code_granted_to_prior_business_does_not_inherit_into_new_business(self):
        promo=PromoCode.objects.create(code="SYNTH-CAP",waive_subscriptions=True,max_redemptions=1,redemption_count=1)
        self.grant(promo.code)
        prior=Business.objects.create(name="Prior entitled business",owner=self.owner,subscriptions_exempt=True)
        PromoRedemption.objects.create(promo=promo,user=self.owner,business=prior)
        newer=self.create_legacy("New business, no automatic grant")
        self.assertFalse(newer.subscriptions_exempt)
        self.assertFalse(newer.billing_exempt)
        self.assertFalse(newer.accepts_marketplace_tickets)
        prior.refresh_from_db()
        self.assertTrue(prior.subscriptions_exempt)
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,1)
        self.assertEqual(PromoRedemption.objects.filter(promo=promo).count(),1)

    def test_unused_capped_code_requires_explicit_business_redemption_not_inheritance(self):
        promo=PromoCode.objects.create(code="SYNTH-LIMITED",waive_subscriptions=True,max_redemptions=2)
        self.grant(promo.code)
        business=self.create_legacy("Requires explicit code redemption")
        self.assertFalse(business.subscriptions_exempt)
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,0)
        self.assertFalse(PromoRedemption.objects.filter(promo=promo).exists())
        response=self.client.post("/api/v1/auth/upgrade-to-sbo-promo/",{"code":promo.code,"business_id":business.id},format="json")
        self.assertEqual(response.status_code,200,response.data)
        business.refresh_from_db()
        self.assertTrue(business.subscriptions_exempt)
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,1)

    def test_unlimited_active_respects_original_grant_and_current_flags(self):
        promo=PromoCode.objects.create(code="SYNTH-UNLIMITED",waive_subscriptions=True,billing_exempt=False)
        self.grant(promo.code,billing=True,waived=True)
        business=self.create_legacy("Active unlimited")
        self.assertTrue(business.subscriptions_exempt)
        self.assertFalse(business.billing_exempt)
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,1)
        self.assertTrue(PromoRedemption.objects.filter(promo=promo,business=business,user=self.owner).exists())
        self.assertTrue(UserBillingProfile.objects.get(user=self.owner).beta_billing_exempt)

    def test_expired_inactive_unknown_or_ambiguous_code_never_inherits(self):
        expired=PromoCode.objects.create(code="SYNTH-EXPIRED",waive_subscriptions=True,expires_at=timezone.now()-timezone.timedelta(days=1))
        inactive=PromoCode.objects.create(code="SYNTH-INACTIVE",waive_subscriptions=True,is_active=False)
        ambiguous=PromoCode.objects.create(code="SYNTH-AMBIG",waive_subscriptions=True)
        PromoCode.objects.create(code="synth-ambig",waive_subscriptions=True)
        for code in (expired.code,inactive.code,ambiguous.code,"UNRECOGNIZED"):
            self.grant(code,billing=True)
            b=self.create_legacy("Unverified "+code)
            self.assertFalse(b.subscriptions_exempt)
            self.assertFalse(b.billing_exempt)
        self.assertFalse(PromoRedemption.objects.exists())

    def test_legacy_configured_fallback_only_waives_base_subscriptions(self):
        self.grant("SYNTHETIC-LEGACY",billing=True,waived=True)
        business=self.create_legacy("Legacy base waiver only")
        self.assertTrue(business.subscriptions_exempt)
        self.assertFalse(business.billing_exempt)

    def test_native_and_legacy_creation_require_explicit_marketplace_consent(self):
        for route in (NATIVE_CREATE,LEGACY_CREATE):
            for supplied,expected in (({},False),({"accepts_marketplace_tickets":False},False),({"accepts_marketplace_tickets":True},True)):
                r=self.client.post(route,{"name":"Synthetic consent",**supplied},format="json")
                self.assertEqual(r.status_code,201,r.data)
                business=Business.objects.get(pk=r.data.get("business_id",r.data.get("id")))
                self.assertEqual(business.accepts_marketplace_tickets,expected)
        denied=self.client.post(LEGACY_CREATE,{"name":"Invalid consent","accepts_marketplace_tickets":"false"},format="json")
        self.assertEqual(denied.status_code,400,denied.data)

    def test_limited_registration_requires_later_business_redemption_and_signup_without_it_works(self):
        promo=PromoCode.objects.create(code="SYNTH-REG-CAP",waive_subscriptions=True,max_redemptions=1)
        self.client.force_authenticate(None)
        payload=self.register_payload("limited",promo.code)
        r=self.client.post(REG,payload,format="json")
        self.assertEqual(r.status_code,400,r.data)
        self.assertIn("promo_code",r.data)
        self.assertFalse(User.objects.filter(email=payload["email"]).exists())
        payload["promo_code"]=""
        r=self.client.post(REG,payload,format="json")
        self.assertEqual(r.status_code,201,r.data)
        new_user=User.objects.get(email=payload["email"])
        self.assertFalse(UserBillingProfile.objects.get(user=new_user).beta_access_granted)
        promo.refresh_from_db()
        self.assertEqual(promo.redemption_count,0)

    def test_valid_unlimited_registration_remains_supported(self):
        promo=PromoCode.objects.create(code="SYNTH-REG-UNLIMITED",waive_subscriptions=True)
        self.client.force_authenticate(None)
        payload=self.register_payload("unlimited",promo.code)
        r=self.client.post(REG,payload,format="json")
        self.assertEqual(r.status_code,201,r.data)
        new_user=User.objects.get(email=payload["email"])
        profile=UserBillingProfile.objects.get(user=new_user)
        self.assertTrue(profile.beta_access_granted)
        self.assertTrue(profile.beta_subscriptions_waived)
        self.assertFalse(profile.beta_billing_exempt)
        self.assertFalse(PromoRedemption.objects.exists())

    def test_registration_rechecks_eligibility_before_account_creation(self):
        promo=PromoCode.objects.create(code="SYNTH-REG-STALE",waive_subscriptions=True)
        payload=self.register_payload("stale",promo.code)
        serializer=RegisterSerializer(data=payload)
        self.assertTrue(serializer.is_valid(),serializer.errors)
        promo.is_active=False
        promo.save(update_fields=["is_active"])
        with self.assertRaises(serializers.ValidationError):
            serializer.save()
        self.assertFalse(User.objects.filter(email=payload["email"]).exists())
        self.assertFalse(PromoRedemption.objects.exists())
