from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


@override_settings(
    AUTH_VERIFICATION_BYPASS_EMAILS=[
        "auth-test@example.com",
    ]
)
class TestAuth(APITestCase):
    register_url = "/api/v1/auth/register/"
    login_url = "/api/v1/auth/login/"
    me_url = "/api/v1/auth/me/"
    logout_url = "/api/v1/auth/logout/"

    def test_register_and_login(self):
        register_payload = {
            "email": "auth-test@example.com",
            "username": "auth_test_user",
            "password": "StrongTestPassword123!",
            "confirm_password": "StrongTestPassword123!",
            "first_name": "Auth",
            "last_name": "Test",
            "affiliate_code": "",
            "promo_code": "",
            "registration_source": "WEB",
        }

        register_response = self.client.post(
            self.register_url,
            register_payload,
            format="json",
        )

        self.assertEqual(
            register_response.status_code,
            status.HTTP_201_CREATED,
            register_response.data,
        )

        self.assertIn("token", register_response.data)
        self.assertIn("user", register_response.data)

        registered_user = register_response.data["user"]

        self.assertEqual(
            registered_user["email"],
            "auth-test@example.com",
        )
        self.assertTrue(
            registered_user["email_verified"]
        )

        user = User.objects.get(
            email__iexact="auth-test@example.com"
        )

        self.assertTrue(user.email_verified)
        self.assertTrue(user.is_test_account)
        self.assertEqual(
            user.registration_source,
            "WEB",
        )

        login_payload = {
            "identifier": "auth-test@example.com",
            "password": "StrongTestPassword123!",
        }

        login_response = self.client.post(
            self.login_url,
            login_payload,
            format="json",
        )

        self.assertEqual(
            login_response.status_code,
            status.HTTP_200_OK,
            login_response.data,
        )

        self.assertIn("token", login_response.data)
        self.assertEqual(
            login_response.data["user_id"],
            user.id,
        )
        self.assertTrue(
            login_response.data["email_verified"]
        )

    def test_register_rejects_duplicate_email_case_insensitively(self):
        User.objects.create_user(
            username="existing_auth_user",
            email="existing@example.com",
            password="StrongTestPassword123!",
            email_verified=True,
        )

        payload = {
            "email": "EXISTING@example.com",
            "username": "another_auth_user",
            "password": "StrongTestPassword123!",
            "confirm_password": "StrongTestPassword123!",
            "first_name": "Another",
            "last_name": "User",
            "registration_source": "WEB",
        }

        response = self.client.post(
            self.register_url,
            payload,
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_400_BAD_REQUEST,
            response.data,
        )

        self.assertIn("email", response.data)

    def test_register_rejects_mismatched_passwords(self):
        payload = {
            "email": "auth-test@example.com",
            "username": "password_mismatch_user",
            "password": "StrongTestPassword123!",
            "confirm_password": "DifferentPassword123!",
            "first_name": "Password",
            "last_name": "Mismatch",
            "registration_source": "WEB",
        }

        response = self.client.post(
            self.register_url,
            payload,
            format="json",
        )

        self.assertEqual(
            response.status_code,
            status.HTTP_400_BAD_REQUEST,
            response.data,
        )

        self.assertIn(
            "confirm_password",
            response.data,
        )

    def test_authenticated_user_can_read_me(self):
        user = User.objects.create_user(
            username="me_test_user",
            email="me-test@example.com",
            password="StrongTestPassword123!",
            email_verified=True,
        )

        login_response = self.client.post(
            self.login_url,
            {
                "identifier": "me-test@example.com",
                "password": "StrongTestPassword123!",
            },
            format="json",
        )

        self.assertEqual(
            login_response.status_code,
            status.HTTP_200_OK,
            login_response.data,
        )

        token = login_response.data["token"]

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Token {token}"
        )

        me_response = self.client.get(
            self.me_url
        )

        self.assertEqual(
            me_response.status_code,
            status.HTTP_200_OK,
            me_response.data,
        )

        self.assertEqual(
            me_response.data["id"],
            user.id,
        )
        self.assertEqual(
            me_response.data["email"],
            "me-test@example.com",
        )
        self.assertTrue(
            me_response.data["email_verified"]
        )

    def test_logout_removes_token(self):
        user = User.objects.create_user(
            username="logout_test_user",
            email="logout-test@example.com",
            password="StrongTestPassword123!",
            email_verified=True,
        )

        login_response = self.client.post(
            self.login_url,
            {
                "identifier": user.email,
                "password": "StrongTestPassword123!",
            },
            format="json",
        )

        self.assertEqual(
            login_response.status_code,
            status.HTTP_200_OK,
            login_response.data,
        )

        token = login_response.data["token"]

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Token {token}"
        )

        logout_response = self.client.post(
            self.logout_url,
            {},
            format="json",
        )

        self.assertEqual(
            logout_response.status_code,
            status.HTTP_200_OK,
            logout_response.data,
        )

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Token {token}"
        )

        me_response = self.client.get(
            self.me_url
        )

        self.assertEqual(
            me_response.status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

class VerifiedRegistrationMailTests(APITestCase):
    def _registration(self,email,source="WEB"):
        from datetime import timedelta
        from django.utils import timezone
        from django.core import signing
        from user_accounts.models import EmailVerificationChallenge
        from user_accounts.serializers.auth import REGISTRATION_PROOF_SALT
        now=timezone.now();challenge=EmailVerificationChallenge(email=email,purpose=EmailVerificationChallenge.PURPOSE_REGISTER,expires_at=now+timedelta(minutes=10),verified_at=now)
        challenge.set_code("123456");challenge.save()
        proof=signing.dumps({"email":email,"purpose":challenge.purpose,"challenge_id":str(challenge.public_id)},salt=REGISTRATION_PROOF_SALT,compress=True)
        return challenge,{"email":email,"username":email.split("@")[0],"password":"SyntheticPassword123!","confirm_password":"SyntheticPassword123!","first_name":"Synthetic","last_name":"Owner","registration_proof":proof,"registration_source":source}

    def test_verified_register_welcome_and_opted_in_alert_are_one_attempt_each(self):
        from unittest.mock import patch
        from user_accounts.services.registration_mail import welcome_status,queue_registration_mail
        from user_accounts.models import AuditLog
        from sync_ai.founder_access import PILOT_EMAIL
        founder=User.objects.create_user(username="synthetic-foundernotification",email=PILOT_EMAIL,email_verified=True)
        with override_settings(FREELANCE_PILOT_USER_ID=str(founder.pk)),patch("user_accounts.services.registration_mail.mail_configured",return_value=True),patch("user_accounts.services.registration_mail.get_connection"),patch("user_accounts.services.registration_mail.send_mail",return_value=1) as send:
            self.client.force_authenticate(founder)
            url="/api/v1/auth/signup-alert-preference/"
            self.assertFalse(self.client.get(url).data["enabled"]);self.assertEqual(self.client.post(url,{"enabled":True},format="json").status_code,200)
            self.client.force_authenticate(None)
            challenge,payload=self._registration("verified-new@example.test")
            with self.captureOnCommitCallbacks(execute=True):response=self.client.post("/api/v1/auth/register/",payload,format="json")
            self.assertEqual(response.status_code,201,response.data);new=User.objects.get(email=payload["email"]);challenge.refresh_from_db()
            self.assertEqual(welcome_status(new),"ACCEPTED");self.assertEqual(send.call_count,2)
            welcome,alert=send.call_args_list
            self.assertEqual(welcome.args[3],[payload["email"]]);self.assertIn("https://syncworksapp.com/login",welcome.args[1]);self.assertNotIn(payload["password"],welcome.args[1])
            self.assertEqual(alert.args[3],[PILOT_EMAIL]);self.assertNotIn(payload["email"],alert.args[1]);self.assertNotIn(payload["password"],alert.args[1]);self.assertIn("https://syncworksapp.com/platform",alert.args[1])
            with self.captureOnCommitCallbacks(execute=True):queue_registration_mail(new,challenge)
            self.assertEqual(send.call_count,2)
            self.assertEqual(self.client.post("/api/v1/auth/register/",payload,format="json").status_code,400)
            self.client.force_authenticate(new);self.assertEqual(self.client.get(url).status_code,403);self.assertEqual(self.client.post(url,{"enabled":True},format="json").status_code,403)
            self.client.force_authenticate(founder);self.assertEqual(self.client.post(url,{"enabled":False},format="json").status_code,200)
            self.client.force_authenticate(None);_,other=self._registration("verified-second@example.test")
            with self.captureOnCommitCallbacks(execute=True):self.assertEqual(self.client.post("/api/v1/auth/register/",other,format="json").status_code,201)
            self.assertEqual(send.call_count,3)

    def test_zero_or_ambiguous_mail_does_not_rollback_registration_or_retry(self):
        from unittest.mock import patch
        from user_accounts.services.registration_mail import welcome_status,queue_registration_mail
        for i,outcome in enumerate(("FAILED","UNKNOWN")):
            challenge,payload=self._registration(f"verified-fail{i}@example.test")
            with patch("user_accounts.services.registration_mail.mail_configured",return_value=True),patch("user_accounts.services.registration_mail.get_connection"),patch("user_accounts.services.registration_mail.send_mail",return_value=0,side_effect=RuntimeError("synthetic transport") if i else None) as send:
                with self.captureOnCommitCallbacks(execute=True):response=self.client.post("/api/v1/auth/register/",payload,format="json")
                self.assertEqual(response.status_code,201,response.data);new=User.objects.get(email=payload["email"]);challenge.refresh_from_db();self.assertEqual(welcome_status(new),outcome)
                with self.captureOnCommitCallbacks(execute=True):queue_registration_mail(new,challenge)
                self.assertEqual(send.call_count,1)

    def test_unverified_or_internal_registration_does_not_send(self):
        from unittest.mock import patch
        from user_accounts.services.registration_mail import welcome_status
        challenge,payload=self._registration("verified-internal@example.test",source="INTERNAL")
        with patch("user_accounts.services.registration_mail.send_mail") as send:
            with self.captureOnCommitCallbacks(execute=True):response=self.client.post("/api/v1/auth/register/",payload,format="json")
            self.assertEqual(response.status_code,201,response.data);self.assertEqual(welcome_status(User.objects.get(email=payload["email"])),"NOT_QUEUED");send.assert_not_called()
            _,invalid=self._registration("invalid-proof@example.test");invalid["registration_proof"]="invalid"
            self.assertEqual(self.client.post("/api/v1/auth/register/",invalid,format="json").status_code,400);self.assertFalse(User.objects.filter(email=invalid["email"]).exists());send.assert_not_called()

    def test_verification_delivery_zero_does_not_claim_code_sent(self):
        from unittest.mock import patch
        from user_accounts.models import EmailVerificationChallenge
        with patch("user_accounts.services.email_verification.send_mail",return_value=0):
            r=self.client.post("/api/v1/auth/email/start-verification/",{"email":"zero-verify@example.test","purpose":"REGISTER"},format="json")
            self.assertEqual(r.status_code,503,r.data);self.assertFalse(EmailVerificationChallenge.objects.filter(email="zero-verify@example.test").exists())
