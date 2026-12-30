from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user_accounts.models.platform_pilot_interest import (PilotInterest, PilotInterestRateBucket, PilotInterestSuppression, PilotInterestPrivacyReceipt)
from user_accounts.services.pilot_interest_privacy import email_key, PILOT_TTL, MARKETING_TTL, BUCKET_TTL, SUPPRESSION_TTL
from user_accounts.views.pilot_interest import CONSENT_VERSION


@override_settings(SYNCWORKS_PILOT_INTEREST_ENABLED=True, SYNCWORKS_PILOT_INTEREST_PRIVACY_APPROVED=True, SYNCWORKS_PILOT_INTEREST_SUPPRESSION_KEY="fictional-test-key-not-for-production-12345678", SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED=True)
class PilotInterestTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.founder = User.objects.create_user(username="pilot-founder", email="jacoblord7@outlook.com", password="TestPassword42!", email_verified=True)
        self.outsider = User.objects.create_user(username="pilot-outsider", email="other@example.invalid", password="TestPassword42!", email_verified=True)
        self.pin = override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk))
        self.pin.enable()
        self.addCleanup(self.pin.disable)
        self.client = APIClient()
        preview_channel=patch("user_accounts.views.pilot_interest.request_channel_ready",return_value=True)
        preview_channel.start()
        self.addCleanup(preview_channel.stop)

    def payload(self, **changes):
        return {"email": "fictional@example.invalid", "intent": "HOUSEHOLD", "source": "facebook",
                "campaign": "founding-2027", "consent_to_contact": True, "consent_version": CONSENT_VERSION, **changes}

    def submit(self, **changes):
        return self.client.post("/api/v1/public/pilot-interest/", self.payload(**changes), format="json")

    @override_settings(SYNCWORKS_PILOT_INTEREST_ENABLED=False)
    def test_default_off(self):
        self.assertEqual(self.submit().status_code, 503)
        self.assertFalse(PilotInterest.objects.exists())

    def test_consent_duplicate_and_private_fields(self):
        self.assertEqual(self.submit(consent_to_contact=False).status_code, 400)
        self.assertEqual(self.submit(stage="ONBOARDED").status_code, 400)
        self.assertEqual(self.submit().status_code, 202)
        self.assertEqual(self.submit(email="FICTIONAL@example.invalid", marketing_opt_in=True).status_code, 202)
        row = PilotInterest.objects.get()
        self.assertEqual(row.stage, "NEW")
        self.assertFalse(row.marketing_opt_in)  # duplicate must not overwrite consent
        self.assertEqual(row.source, "facebook")
        self.assertEqual(self.submit(intent="BUSINESS", marketing_opt_in=True).status_code, 202)
        self.assertEqual(PilotInterest.objects.count(), 2)
        self.assertTrue(PilotInterest.objects.get(intent="BUSINESS").marketing_opt_in)
        self.assertEqual(self.client.get("/api/v1/public/pilot-interest/").status_code, 405)

    def test_founder_review_only_and_manual_stage(self):
        self.assertEqual(self.submit().status_code, 202)
        row = PilotInterest.objects.get()
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get("/api/v1/platform/pilot-interest/").status_code, 403)
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/", {"id":row.pk,"stage":"CONTACTED","confirmed_manual":True}, format="json").status_code,403)
        self.client.force_authenticate(self.founder)
        result = self.client.get("/api/v1/platform/pilot-interest/")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data["metrics"]["stage"][0]["count"], 1)
        self.assertEqual(result.data["rows"][0]["email"], "fictional@example.invalid")
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/", {"id":row.pk,"stage":"INVITED","confirmed_manual":True}, format="json").status_code,409)
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/", {"id":row.pk,"stage":"CONTACTED","confirmed_manual":True}, format="json").status_code,200)
        row.refresh_from_db()
        self.assertEqual(row.stage,"CONTACTED")

    def test_durable_peer_rate_limit_and_no_email_enumeration(self):
        for _ in range(15):
            self.assertEqual(self.submit().status_code, 202)
        response = self.submit()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(PilotInterest.objects.count(), 1)
        self.assertTrue(PilotInterestRateBucket.objects.exists())

    def privacy(self, action, *, row=None, email="fictional@example.invalid", **changes):
        data = {"action": action, "confirmed_email": email, "identity_verified": True, "confirm_scope": True, **changes}
        if row is not None:
            data["id"] = row.pk
        return self.client.post("/api/v1/platform/pilot-interest/privacy/", data, format="json")

    @override_settings(SYNCWORKS_PILOT_INTEREST_PRIVACY_APPROVED=False)
    def test_privacy_approval_is_independent(self):
        self.assertEqual(self.submit().status_code, 503)

    @override_settings(SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED=False)
    def test_retention_approval_is_independent(self):
        self.assertEqual(self.submit().status_code, 503)

    @override_settings(SYNCWORKS_PILOT_INTEREST_SUPPRESSION_KEY="")
    def test_missing_privacy_key_fails_closed(self):
        self.assertEqual(self.submit().status_code, 503)

    def test_marketing_withdrawal_does_not_revoke_pilot_and_blocks_new_scope(self):
        self.assertEqual(self.submit(marketing_opt_in=True).status_code, 202)
        row = PilotInterest.objects.get()
        self.assertIsNotNone(row.marketing_consented_at)
        self.client.force_authenticate(self.founder)
        self.assertEqual(self.privacy("WITHDRAW_MARKETING", row=row).status_code, 200)
        row.refresh_from_db()
        self.assertFalse(row.marketing_opt_in)
        self.assertTrue(row.pilot_contact_allowed)
        self.assertIsNotNone(row.marketing_withdrawn_at)
        self.assertIsNone(row.pilot_withdrawn_at)
        suppression=PilotInterestSuppression.objects.get()
        self.assertEqual(suppression.email_key,email_key(row.email))
        self.assertIsNone(suppression.pilot_until)
        self.assertGreater(suppression.marketing_until,timezone.now())
        self.assertEqual(self.submit(intent="BUSINESS", marketing_opt_in=True).status_code, 202)
        business=PilotInterest.objects.get(intent="BUSINESS")
        self.assertTrue(business.pilot_contact_allowed)
        self.assertFalse(business.marketing_opt_in)
        self.assertIsNone(business.marketing_consented_at)
        self.assertEqual(self.submit(marketing_opt_in=True).status_code, 202)
        row.refresh_from_db()
        self.assertFalse(row.marketing_opt_in)

    def test_pilot_withdrawal_is_independent_and_clears_optional_details(self):
        self.assertEqual(self.submit(name="Fictional",locality="Example Town", marketing_opt_in=True).status_code,202)
        self.assertEqual(self.submit(intent="BUSINESS",company="Example Co",marketing_opt_in=True).status_code,202)
        row=PilotInterest.objects.get(intent="HOUSEHOLD")
        self.client.force_authenticate(self.founder)
        result=self.privacy("WITHDRAW_PILOT",row=row)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["affected"],2)
        for item in PilotInterest.objects.all():
            self.assertFalse(item.pilot_contact_allowed)
            self.assertTrue(item.marketing_opt_in)
            self.assertEqual(item.stage,"CLOSED")
            self.assertIsNone(item.next_follow_up_at)
            self.assertEqual(item.name+item.company+item.locality+item.campaign,"")
            self.assertIsNotNone(item.pilot_withdrawn_at)
        self.assertEqual(self.submit(intent="BUSINESS",marketing_opt_in=True).status_code,202)
        self.assertEqual(PilotInterest.objects.count(),2)
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/",{"id":row.pk,"stage":"CONTACTED","confirmed_manual":True},format="json").status_code,409)
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/",{"id":row.pk,"stage":"CLOSED","confirmed_manual":True,"next_follow_up_at":timezone.now().isoformat()},format="json").status_code,409)
        response=self.client.get("/api/v1/platform/pilot-interest/")
        self.assertTrue(response.data["rows"][0]["marketing_contact_active"])
        self.assertFalse(response.data["rows"][0]["pilot_contact_active"])

    def test_erasure_requires_verified_founder_and_exact_address_and_suppresses_reimport(self):
        self.assertEqual(self.submit(marketing_opt_in=True).status_code,202)
        self.assertEqual(self.submit(intent="BUSINESS",name="Fictional",company="Sample Business").status_code,202)
        row=PilotInterest.objects.get(intent="HOUSEHOLD")
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.privacy("ERASE",row=row).status_code,403)
        self.client.force_authenticate(self.founder)
        self.assertEqual(self.privacy("ERASE",row=row,identity_verified=False).status_code,400)
        self.assertEqual(self.privacy("ERASE",row=row,confirm_scope=False).status_code,400)
        self.assertEqual(self.privacy("ERASE",row=row,email="wrong@example.invalid").status_code,404)
        self.assertEqual(PilotInterest.objects.count(),2)
        response=self.privacy("ERASE",row=row,email="FICTIONAL@example.invalid")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data["affected"],2)
        self.assertFalse(PilotInterest.objects.exists())
        suppression=PilotInterestSuppression.objects.get()
        self.assertNotIn("@",suppression.email_key)
        self.assertGreater(suppression.pilot_until,timezone.now())
        self.assertGreater(suppression.marketing_until,timezone.now())
        self.assertTrue(PilotInterestPrivacyReceipt.objects.filter(pk=response.data["receipt_id"],action="ERASE",affected=2).exists())
        self.assertEqual(self.submit(intent="BUSINESS",marketing_opt_in=True).status_code,202)
        self.assertFalse(PilotInterest.objects.exists())
        self.assertEqual(self.client.get("/api/v1/platform/pilot-interest/").data["rows"],[])

    def test_expired_contact_is_hidden_even_before_retention_and_exact_email_request_available(self):
        self.assertEqual(self.submit(name="Fictional",locality="Example Town").status_code,202)
        PilotInterest.objects.update(consented_at=timezone.now()-PILOT_TTL-timedelta(seconds=1))
        row=PilotInterest.objects.get()
        self.client.force_authenticate(self.founder)
        result=self.client.get("/api/v1/platform/pilot-interest/")
        self.assertEqual(result.data["rows"],[])
        self.assertEqual(result.data["metrics"]["retention_due"],1)
        self.assertEqual(self.client.patch("/api/v1/platform/pilot-interest/",{"id":row.pk,"stage":"CONTACTED","confirmed_manual":True},format="json").status_code,409)
        self.assertEqual(self.privacy("ERASE").status_code,200)
        self.assertFalse(PilotInterest.objects.exists())

    def test_retention_is_dry_run_and_separately_gated(self):
        now=timezone.now()
        self.assertEqual(self.submit(email="expired@example.invalid").status_code,202)
        self.assertEqual(self.submit(email="marketing@example.invalid",marketing_opt_in=True, name="Example Name",locality="Example Town").status_code,202)
        self.assertEqual(self.submit(email="current@example.invalid").status_code,202)
        PilotInterest.objects.filter(email__in=["expired@example.invalid","marketing@example.invalid"]).update(consented_at=now-PILOT_TTL-timedelta(seconds=1))
        PilotInterestRateBucket.objects.create(key="old-bucket",started_at=now-BUCKET_TTL-timedelta(seconds=1))
        PilotInterestSuppression.objects.create(email_key=email_key("old@example.invalid"),pilot_until=now-timedelta(seconds=1))
        old=PilotInterestPrivacyReceipt.objects.create(action="ERASE",affected=1)
        PilotInterestPrivacyReceipt.objects.filter(pk=old.pk).update(created_at=now-SUPPRESSION_TTL-timedelta(seconds=1))
        stream=StringIO()
        call_command("pilot_interest_retention",stdout=stream)
        self.assertIn('"dry_run": true',stream.getvalue())
        self.assertEqual(PilotInterest.objects.count(),3)
        with override_settings(SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED=False):
            with self.assertRaises(CommandError):
                call_command("pilot_interest_retention",apply=True,stdout=StringIO())
        with override_settings(SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED=True):
            call_command("pilot_interest_retention",apply=True,stdout=StringIO())
        self.assertFalse(PilotInterest.objects.filter(email="expired@example.invalid").exists())
        keep=PilotInterest.objects.get(email="marketing@example.invalid")
        self.assertTrue(keep.marketing_opt_in)
        self.assertFalse(keep.pilot_contact_allowed)
        self.assertEqual(keep.name+keep.locality,"")
        self.assertEqual(keep.stage,"CLOSED")
        self.assertTrue(PilotInterest.objects.filter(email="current@example.invalid").exists())
        self.assertFalse(PilotInterestRateBucket.objects.filter(key="old-bucket").exists())
        self.assertFalse(PilotInterestSuppression.objects.filter(email_key=email_key("old@example.invalid")).exists())
        self.assertFalse(PilotInterestPrivacyReceipt.objects.filter(pk=old.pk).exists())

    def test_new_valid_intake_purges_only_old_pseudonymous_rate_buckets(self):
        now=timezone.now()
        PilotInterestRateBucket.objects.create(key="old-bucket",started_at=now-BUCKET_TTL-timedelta(seconds=1))
        PilotInterestRateBucket.objects.create(key="new-bucket",started_at=now)
        self.assertEqual(self.submit().status_code,202)
        self.assertFalse(PilotInterestRateBucket.objects.filter(key="old-bucket").exists())
        self.assertTrue(PilotInterestRateBucket.objects.filter(key="new-bucket").exists())

    def test_secure_privacy_channel_must_be_ready_before_public_intake(self):
        with patch("user_accounts.views.pilot_interest.request_channel_ready",return_value=False):
            self.assertEqual(self.submit().status_code,503)
        self.assertFalse(PilotInterest.objects.exists())
