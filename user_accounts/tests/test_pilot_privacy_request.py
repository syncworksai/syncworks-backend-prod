from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user_accounts.models.platform_pilot_interest import PilotInterest, PilotInterestSuppression, PilotPrivacyChallenge, PilotPrivacyRequest
from user_accounts.services.pilot_interest_privacy import email_key, BUCKET_TTL, RECEIPT_TTL
from user_accounts.views.pilot_interest import CONSENT_VERSION

BASE="/api/v1/public/pilot-interest/privacy/"
REVIEW="/api/v1/platform/pilot-interest/privacy-requests/"

@override_settings(SYNCWORKS_PILOT_INTEREST_ENABLED=True,SYNCWORKS_PILOT_INTEREST_PRIVACY_APPROVED=True,
                   SYNCWORKS_PILOT_INTEREST_RETENTION_ENABLED=True,SYNCWORKS_PILOT_INTEREST_SUPPRESSION_KEY="fictional-only-key-for-pilot-tests-1234567890")
class PilotPrivacyRequestTests(TestCase):
    email="fictional@example.invalid"
    def setUp(self):
        User=get_user_model()
        self.founder=User.objects.create_user(username="founder-privacy",email="jacoblord7@outlook.com",password="Password123!",email_verified=True)
        self.outsider=User.objects.create_user(username="other-privacy",email="other@example.invalid",password="Password123!",email_verified=True)
        pin=override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk));pin.enable();self.addCleanup(pin.disable)
        for namespace in ("user_accounts.views.pilot_interest.request_channel_ready","user_accounts.services.pilot_privacy_request.request_channel_ready"):
            p=patch(namespace,return_value=True);p.start();self.addCleanup(p.stop)
        # No real mail call; code captured only within fictional fixture.
        p=patch("user_accounts.services.pilot_privacy_request.send_privacy_code",return_value=True)
        self.send=p.start();self.addCleanup(p.stop)
        self.client=APIClient()

    def intake(self,**changes):
        return self.client.post("/api/v1/public/pilot-interest/",{"email":self.email,"intent":"HOUSEHOLD","marketing_opt_in":True,"consent_to_contact":True,"consent_version":CONSENT_VERSION,**changes},format="json")

    def start(self,action="WITHDRAW_MARKETING",email=None):
        return self.client.post(BASE+"start/",{"email":email or self.email,"action":action},format="json")

    def verify(self,challenge,code,email=None):
        return self.client.post(BASE+"verify/",{"email":email or self.email,"challenge_id":str(challenge),"code":code},format="json")

    def verified(self,action="WITHDRAW_MARKETING"):
        start=self.start(action)
        self.assertEqual(start.status_code,202)
        code=self.send.call_args.args[1]
        result=self.verify(start.data["challenge_id"],code)
        self.assertEqual(result.status_code,202)
        return str(result.data["request_id"])

    def test_disabled_channel_never_sends(self):
        with patch("user_accounts.services.pilot_privacy_request.request_channel_ready",return_value=False):
            self.assertEqual(self.start().status_code,503)
        self.send.assert_not_called()
        self.assertFalse(PilotPrivacyChallenge.objects.exists())

    def test_generic_start_no_eligibility_disclosure_and_no_raw_secret_storage(self):
        unknown=self.start(email="unknown@example.invalid")
        self.assertEqual(unknown.status_code,202)
        self.send.assert_not_called()
        self.assertEqual(self.intake().status_code,202)
        known=self.start()
        self.assertEqual(known.status_code,202)
        self.assertEqual(set(unknown.data),set(known.data))
        challenge=PilotPrivacyChallenge.objects.get()
        code=self.send.call_args.args[1]
        self.assertEqual(challenge.email_key,email_key(self.email))
        self.assertNotEqual(challenge.code_key,code)
        self.assertNotIn("@",challenge.email_key)
        wrong="000000" if code!="000000" else "111111"
        self.assertEqual(self.verify(known.data["challenge_id"],wrong).status_code,400)
        self.assertEqual(self.verify(known.data["challenge_id"],code,email="other@example.invalid").status_code,400)
        result=self.verify(known.data["challenge_id"],code)
        self.assertEqual(result.status_code,202)
        self.assertEqual(result.data["status"],"PENDING_REVIEW")
        self.assertEqual(self.verify(known.data["challenge_id"],code).status_code,400)
        request_id=str(result.data["request_id"])
        status=self.client.post(BASE+"status/",{"request_id":request_id},format="json")
        self.assertEqual(status.data,{"status":"PENDING_REVIEW"})
        review=PilotPrivacyRequest.objects.get()
        self.assertEqual(review.email_key,email_key(self.email))
        self.assertNotIn("@",review.email_key)

    def test_expiry_failed_delivery_and_attempt_limit(self):
        self.assertEqual(self.intake().status_code,202)
        with patch("user_accounts.services.pilot_privacy_request.send_privacy_code",return_value=False) as failed:
            start=self.start()
            self.assertEqual(start.status_code,202)
            self.assertEqual(self.verify(start.data["challenge_id"],failed.call_args.args[1]).status_code,400)
        start=self.start()
        code=self.send.call_args.args[1]
        PilotPrivacyChallenge.objects.filter(challenge_id=start.data["challenge_id"]).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.verify(start.data["challenge_id"],code).status_code,400)
        start=self.start()
        code=self.send.call_args.args[1]
        wrong="000000" if code!="000000" else "111111"
        for _ in range(6):
            self.assertEqual(self.verify(start.data["challenge_id"],wrong).status_code,400)
        self.assertEqual(self.verify(start.data["challenge_id"],code).status_code,400)
        self.assertFalse(PilotPrivacyRequest.objects.exists())

    def test_founder_scope_review_and_pseudonymous_receipt(self):
        self.assertEqual(self.intake().status_code,202)
        request_id=self.verified("WITHDRAW_MARKETING")
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.get(REVIEW).status_code,403)
        self.assertEqual(self.client.post(REVIEW,{"request_id":request_id,"action":"WITHDRAW_MARKETING","confirmed_manual":True},format="json").status_code,403)
        self.client.force_authenticate(self.founder)
        listing=self.client.get(REVIEW)
        self.assertEqual(listing.data["pending"],1)
        self.assertEqual(listing.data["rows"][0]["email"],self.email)
        self.assertEqual(self.client.post(REVIEW,{"request_id":request_id,"action":"ERASE","confirmed_manual":True},format="json").status_code,409)
        self.assertEqual(self.client.post(REVIEW,{"request_id":request_id,"action":"WITHDRAW_MARKETING","confirmed_manual":False},format="json").status_code,400)
        result=self.client.post(REVIEW,{"request_id":request_id,"action":"WITHDRAW_MARKETING","confirmed_manual":True},format="json")
        self.assertEqual(result.status_code,200)
        row=PilotInterest.objects.get()
        self.assertTrue(row.pilot_contact_allowed)
        self.assertFalse(row.marketing_opt_in)
        self.assertEqual(PilotPrivacyRequest.objects.get().email_key,"")
        self.assertEqual(self.client.post(BASE+"status/",{"request_id":request_id},format="json").data,{"status":"HANDLED"})
        self.assertEqual(self.client.post(REVIEW,{"request_id":request_id,"action":"WITHDRAW_MARKETING","confirmed_manual":True},format="json").status_code,409)

    def test_verified_erasure_and_retention_only_for_handled_receipts(self):
        self.assertEqual(self.intake().status_code,202)
        self.assertEqual(self.intake(intent="BUSINESS").status_code,202)
        erase_id=self.verified("ERASE")
        self.client.force_authenticate(self.founder)
        result=self.client.post(REVIEW,{"request_id":erase_id,"action":"ERASE","confirmed_manual":True},format="json")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["affected"],2)
        self.assertFalse(PilotInterest.objects.exists())
        self.assertTrue(PilotInterestSuppression.objects.filter(email_key=email_key(self.email)).exists())
        # A suppressed address can request verified access without creating a new lead.
        pending_id=self.verified("ACCESS")
        self.assertEqual(self.client.post(REVIEW,{"request_id":pending_id,"action":"ACCESS","confirmed_manual":True},format="json").status_code,400)
        self.assertFalse(PilotInterest.objects.exists())
        now=timezone.now()
        PilotPrivacyRequest.objects.filter(request_id=erase_id).update(handled_at=now-RECEIPT_TTL-timedelta(seconds=1))
        PilotPrivacyRequest.objects.filter(request_id=pending_id).update(verified_at=now-timedelta(days=100))
        PilotPrivacyChallenge.objects.all().update(created_at=now-BUCKET_TTL-timedelta(seconds=1))
        call_command("pilot_interest_retention",apply=True,stdout=StringIO())
        self.assertFalse(PilotPrivacyChallenge.objects.exists())
        self.assertFalse(PilotPrivacyRequest.objects.filter(request_id=erase_id).exists())
        self.assertTrue(PilotPrivacyRequest.objects.filter(request_id=pending_id,status="PENDING").exists())
        self.assertEqual(self.client.get(REVIEW).data["review_due"],1)
        self.assertEqual(self.client.post(REVIEW,{"request_id":pending_id,"action":"ACCESS","confirmed_manual":True,"access_handled_confirmed":True},format="json").status_code,200)
        self.assertEqual(PilotPrivacyRequest.objects.get(request_id=pending_id).email_key,"")
