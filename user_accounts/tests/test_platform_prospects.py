from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from user_accounts.models import (
    Business, PlatformBusinessProspect, PlatformProspectActivity, User,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="notifications@syncworksapp.com",
    FRONTEND_URL="https://syncworksapp.com",
)
class PlatformProspectTests(TestCase):
    def setUp(self):
        self.founder = User.objects.create_user(
            username="prospect-founder",
            email="jacoblord7@outlook.com",
            password="SecureTestPass123!",
        )
        self.other = User.objects.create_user(
            username="outsider",
            email="outsider@example.com",
            password="SecureTestPass123!",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.founder)

    def test_restrict_non_founder_even_if_staff(self):
        self.other.is_staff = True
        self.other.is_superuser = True
        self.other.save(update_fields=["is_staff", "is_superuser"])
        self.client.force_authenticate(self.other)
        result = self.client.get("/api/v1/platform/prospects/")
        self.assertEqual(result.status_code, 403)

    def test_create_invite_history_and_metrics(self):
        created = self.client.post(
            "/api/v1/platform/prospects/",
            {
                "company_name": "Test Electric",
                "contact_name": "Chris",
                "email": "CHRIS@EXAMPLE.COM",
                "interests": ["DISPATCH", "ROUTING"],
                "next_action": "Send setup invitation",
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        prospect_id = created.data["id"]
        sent = self.client.post(f"/api/v1/platform/prospects/{prospect_id}/send-invite/")
        self.assertEqual(sent.status_code, 200, sent.data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/register?role=business", mail.outbox[0].body)
        self.assertNotIn("email=",mail.outbox[0].body)
        self.assertNotIn("chris%40example.com",mail.outbox[0].body)
        self.assertEqual(
            PlatformProspectActivity.objects.filter(
                prospect_id=prospect_id, kind="INVITATION",
            ).count(), 1,
        )
        self.assertEqual(
            self.client.post(f"/api/v1/platform/prospects/{prospect_id}/send-invite/").status_code,
            429,
        )
        metrics = self.client.get("/api/v1/platform/prospects/metrics/")
        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.data["invited"], 1)
        self.assertEqual(metrics.data["registered"], 0)

    def test_signup_matching_uses_verified_account_email(self):
        new_owner = User.objects.create_user(
            username="business-owner",
            email="electric@example.com",
            password="SecureTestPass123!", email_verified=True,
        )
        record = PlatformBusinessProspect.objects.create(
            company_name="Test Electric", email="electric@example.com",
            created_by=self.founder,
        )
        Business.objects.create(
            name="Test Electric", owner=new_owner,
        )
        rows = self.client.get("/api/v1/platform/prospects/")
        self.assertEqual(rows.status_code, 200)
        record.refresh_from_db()
        self.assertIsNotNone(record.linked_business_id)
        self.assertEqual(record.status, "REGISTERED")
        self.assertIsNotNone(record.signed_up_at)

    def test_ambiguous_businesses_do_not_claim_wrong_conversion(self):
        owner = User.objects.create_user(
            username="multiple-owner", email="multi@example.com",
            password="SecureTestPass123!", email_verified=True,
        )
        Business.objects.create(name="First Services", owner=owner)
        Business.objects.create(name="Second Services", owner=owner)
        record = PlatformBusinessProspect.objects.create(
            company_name="Unknown Services",
            email="multi@example.com", created_by=self.founder,
        )
        self.client.get("/api/v1/platform/prospects/")
        record.refresh_from_db()
        self.assertIsNone(record.linked_business_id)

    def test_outreach_history_cannot_forge_sent_invitation(self):
        created = self.client.post(
            "/api/v1/platform/prospects/",
            {"company_name": "Another Service"},
            format="json",
        )
        pid = created.data["id"]
        res = self.client.post(
            f"/api/v1/platform/prospects/{pid}/log-activity/",
            {"kind": "INVITATION", "body": "I sent this"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            PlatformProspectActivity.objects.filter(prospect_id=pid, kind="INVITATION").count(),
            0,
        )


class PreparedBusinessInviteTests(TestCase):
    def setUp(self):
        from sync_ai.founder_access import PILOT_EMAIL
        self.founder=User.objects.create_user(username="prepared-founder",email=PILOT_EMAIL,password="SyntheticPassword123!",email_verified=True)
        self.other=User.objects.create_user(username="prepared-outsider",email="outsider-prepared@example.test",password="SyntheticPassword123!",email_verified=True)
        self.prospect=PlatformBusinessProspect.objects.create(company_name="Synthetic Electric",email="prepared-client@example.test",phone="555-0100",notes="Private internal notes",created_by=self.founder)
        self.client=APIClient();self.client.force_authenticate(self.founder)
        self.prepare_url=f"/api/v1/platform/prospects/{self.prospect.pk}/prepare-secure-link/"
        self.revoke_url=f"/api/v1/platform/prospects/{self.prospect.pk}/revoke-secure-link/"
    def _proof(self,email):
        from datetime import timedelta
        from django.utils import timezone
        from django.core import signing
        from user_accounts.models import EmailVerificationChallenge
        from user_accounts.serializers.auth import REGISTRATION_PROOF_SALT
        now=timezone.now();challenge=EmailVerificationChallenge(email=email,purpose=EmailVerificationChallenge.PURPOSE_REGISTER,expires_at=now+timedelta(minutes=10),verified_at=now)
        challenge.set_code("123456");challenge.save()
        return signing.dumps({"email":email,"purpose":challenge.purpose,"challenge_id":str(challenge.public_id)},salt=REGISTRATION_PROOF_SALT,compress=True)
    def test_prepare_resolve_and_claim_requires_exact_verified_recipient_and_review(self):
        from user_accounts.models import PreparedBusinessInvite
        from user_accounts.services.prepared_business_invites import digest
        from unittest.mock import patch
        from urllib.parse import urlsplit
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk)):
            self.client.force_authenticate(self.other)
            self.assertEqual(self.client.post(self.prepare_url,{"confirm_prepare":True,"expected_email":self.prospect.email},format="json").status_code,403)
            self.client.force_authenticate(self.founder)
            self.assertEqual(self.client.post(self.prepare_url,{"confirm_prepare":True,"expected_email":"wrong@example.test"},format="json").status_code,400)
            result=self.client.post(self.prepare_url,{"confirm_prepare":True,"expected_email":self.prospect.email},format="json")
            self.assertEqual(result.status_code,200,result.data);self.assertFalse(result.data["sent"])
            url=result.data["share_url"];self.assertNotIn(self.prospect.email,url);self.assertNotIn(self.prospect.company_name,url);token=urlsplit(url).fragment.split("=")[1]
            invite=PreparedBusinessInvite.objects.get(prospect=self.prospect);self.assertEqual(invite.token_hash,digest(token));self.assertNotEqual(invite.token_hash,token)
            self.client.force_authenticate(None)
            resolve="/api/v1/auth/prepared-business-invite/resolve/"
            wrong=self._proof("wrong@example.test");good=self._proof(self.prospect.email)
            self.assertEqual(self.client.post(resolve,{"token":token,"email":"wrong@example.test","registration_proof":wrong,"consent":True},format="json").status_code,400)
            self.assertEqual(self.client.post(resolve,{"token":token,"email":self.prospect.email,"registration_proof":good,"consent":False},format="json").status_code,400)
            result=self.client.post(resolve,{"token":token,"email":self.prospect.email,"registration_proof":good,"consent":True},format="json")
            self.assertEqual(result.status_code,200,result.data);self.assertEqual(set(result.data["prefill"]),{"business_name","business_email","phone"});self.assertNotIn("Private internal notes",str(result.data))
            payload={"email":self.prospect.email,"username":"prepared-new","first_name":"Synthetic","last_name":"Customer","password":"SyntheticPassword123!","confirm_password":"SyntheticPassword123!","registration_proof":good,"prepared_invite_token":token,"prepared_invite_consent":True}
            with patch("user_accounts.services.registration_mail.mail_configured",return_value=False),self.captureOnCommitCallbacks(execute=True):
                registered=self.client.post("/api/v1/auth/register/",payload,format="json")
            self.assertEqual(registered.status_code,201,registered.data);self.assertTrue(registered.data["prepared_invite_claimed"])
            new=User.objects.get(email=self.prospect.email);invite.refresh_from_db();self.assertEqual(invite.claimed_by_id,new.id);self.assertIsNotNone(invite.claimed_at);self.assertFalse(Business.objects.filter(owner=new).exists())
            self.assertEqual(self.client.post(resolve,{"token":token,"email":self.prospect.email,"registration_proof":good,"consent":True},format="json").status_code,400)
            self.client.force_authenticate(self.other);self.assertIsNone(self.client.get("/api/v1/auth/prepared-business-prefill/").data["prefill"])
            self.client.force_authenticate(new);self.assertEqual(self.client.get("/api/v1/auth/prepared-business-prefill/").data["prefill"]["business_name"],"Synthetic Electric")
    def test_revoked_rotated_expired_and_changed_recipient_not_revealed(self):
        from user_accounts.models import PreparedBusinessInvite
        from django.utils import timezone
        from datetime import timedelta
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk)):
            def prepare():
                self.client.force_authenticate(self.founder);r=self.client.post(self.prepare_url,{"confirm_prepare":True,"expected_email":self.prospect.email},format="json");self.assertEqual(r.status_code,200,r.data);return r.data["share_url"].split("#prepared=")[1]
            old=prepare();new=prepare();self.assertNotEqual(old,new)
            proof=self._proof(self.prospect.email);resolve="/api/v1/auth/prepared-business-invite/resolve/"
            self.client.force_authenticate(None);self.assertEqual(self.client.post(resolve,{"token":old,"email":self.prospect.email,"registration_proof":proof,"consent":True},format="json").status_code,400)
            self.client.force_authenticate(self.founder);self.assertEqual(self.client.post(self.revoke_url,{"confirm_revoke":True},format="json").status_code,200)
            self.client.force_authenticate(None);self.assertEqual(self.client.post(resolve,{"token":new,"email":self.prospect.email,"registration_proof":proof,"consent":True},format="json").status_code,400)
            expired=prepare();PreparedBusinessInvite.objects.filter(prospect=self.prospect,revoked_at__isnull=True).update(expires_at=timezone.now()-timedelta(seconds=1))
            self.client.force_authenticate(None);self.assertEqual(self.client.post(resolve,{"token":expired,"email":self.prospect.email,"registration_proof":proof,"consent":True},format="json").status_code,400)
            changed=prepare();old_email=self.prospect.email;self.prospect.email="changed@example.test";self.prospect.save(update_fields=["email"])
            self.client.force_authenticate(None);self.assertEqual(self.client.post(resolve,{"token":changed,"email":old_email,"registration_proof":proof,"consent":True},format="json").status_code,400)
            self.assertFalse(User.objects.filter(email=old_email).exists())
