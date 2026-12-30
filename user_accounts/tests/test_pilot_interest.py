from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from user_accounts.models.platform_pilot_interest import PilotInterest, PilotInterestRateBucket
from user_accounts.views.pilot_interest import CONSENT_VERSION


@override_settings(SYNCWORKS_PILOT_INTEREST_ENABLED=True)
class PilotInterestTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.founder = User.objects.create_user(username="pilot-founder", email="jacoblord7@outlook.com", password="TestPassword42!", email_verified=True)
        self.outsider = User.objects.create_user(username="pilot-outsider", email="other@example.invalid", password="TestPassword42!", email_verified=True)
        self.pin = override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk))
        self.pin.enable()
        self.addCleanup(self.pin.disable)
        self.client = APIClient()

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
