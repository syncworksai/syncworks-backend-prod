from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token

from .models import AccessState
from .services import authorize, enroll, revoke, unlock


@override_settings(
    SECONDARY_ACCESS_ENABLED=True,
    SECONDARY_ACCESS_PEPPER="unit-test-only-" + "x" * 32,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class SecondaryAccessTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="owner-test", password="test-account-password", email_verified=True)
        self.other = get_user_model().objects.create_user(
            username="other-test", password="test-account-password", email_verified=True)
        self.login = Token.objects.get_or_create(user=self.owner)[0].key
        self.other_login = Token.objects.get_or_create(user=self.other)[0].key

    def test_disabled_or_unsupported_database_denies(self):
        with override_settings(SECONDARY_ACCESS_ENABLED=False,
                               SECONDARY_ACCESS_OWNER_ID=str(self.owner.pk)):
            self.assertFalse(enroll(self.owner.pk, self.login, "test-account-password", "012345"))
        with override_settings(SECONDARY_ACCESS_OWNER_ID=str(self.owner.pk)):
            with patch("secondary_access.services._supports_locking", return_value=False):
                self.assertFalse(enroll(self.owner.pk, self.login, "test-account-password", "012345"))
        self.assertFalse(AccessState.objects.exists())

    def test_sequential_lifecycle_and_isolation(self):
        # Exercise sequential logic on SQLite too. This is not a concurrency test;
        # actual row-lock enforcement must be tested on PostgreSQL before release.
        with override_settings(SECONDARY_ACCESS_OWNER_ID=str(self.owner.pk)):
            with patch("secondary_access.services._supports_locking", return_value=True):
                self.assertFalse(enroll(self.other.pk, self.other_login, "test-account-password", "012345"))
                self.assertFalse(enroll(self.owner.pk, self.other_login, "test-account-password", "012345"))
                self.assertFalse(enroll(self.owner.pk, self.login, "wrong", "012345"))
                self.assertTrue(enroll(self.owner.pk, self.login, "test-account-password", "012345"))
                self.assertFalse(enroll(self.owner.pk, self.login, "test-account-password", "999999"))
                self.assertIsNone(unlock(self.owner.pk, self.login, "999999"))
                grant = unlock(self.owner.pk, self.login, "012345")
                self.assertTrue(grant)
                state = AccessState.objects.get(account=self.owner)
                self.assertNotEqual(state.grant_digest, grant)
                self.assertNotEqual(state.pin_hash, "012345")
                self.assertTrue(authorize(self.owner.pk, self.login, grant))
                self.assertFalse(authorize(self.other.pk, self.other_login, grant))
                self.assertFalse(authorize(self.owner.pk, self.other_login, grant))
                self.assertTrue(revoke(self.owner.pk, self.login))
                self.assertFalse(authorize(self.owner.pk, self.login, grant))
                for _ in range(5):
                    self.assertIsNone(unlock(self.owner.pk, self.login, "999999"))
                self.assertIsNone(unlock(self.owner.pk, self.login, "012345"))
                self.assertEqual(AccessState.objects.get(account=self.owner).failures, 5)

    def test_http_access_and_no_cache(self):
        from rest_framework.test import APIClient
        client = APIClient()
        base = "/api/v1/auth/secondary/"
        self.assertIn(client.post(base + "status/", {}, format="json").status_code, (401, 403))
        with override_settings(SECONDARY_ACCESS_OWNER_ID=str(self.owner.pk)):
            with patch("secondary_access.services._supports_locking", return_value=True):
                client.credentials(HTTP_AUTHORIZATION="Token " + self.other_login)
                self.assertEqual(client.post(base + "status/", {}, format="json").status_code, 404)
                client.credentials(HTTP_AUTHORIZATION="Token " + self.login)
                self.assertEqual(client.post(base + "status/", {}, format="json").data, {"enrolled": False})
                self.assertEqual(client.post(base + "enroll/", {
                    "password": "test-account-password", "pin": "012345"}, format="json").status_code, 200)
                response = client.post(base + "unlock/", {"pin": "012345"}, format="json")
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                grant = response.data["grant"]
                self.assertEqual(client.post(base + "check/", {"grant": grant}, format="json").status_code, 200)
                self.assertEqual(client.post(base + "lock/", {}, format="json").status_code, 204)
                self.assertEqual(client.post(base + "check/", {"grant": grant}, format="json").status_code, 403)
        with override_settings(SECONDARY_ACCESS_ENABLED=False):
            self.assertEqual(client.post(base + "status/", {}, format="json").status_code, 404)


from concurrent.futures import ThreadPoolExecutor
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature


@override_settings(
    SECONDARY_ACCESS_ENABLED=True,
    SECONDARY_ACCESS_PEPPER="unit-test-only-" + "x" * 32,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class ConcurrentAttemptsTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_failed_attempts_cannot_bypass_lockout(self):
        owner = get_user_model().objects.create_user(
            username="concurrent-owner", password="test-password", email_verified=True)
        login = Token.objects.get_or_create(user=owner)[0].key
        account_id = owner.pk

        def fail():
            close_old_connections()
            try:
                return unlock(account_id, login, "999999")
            finally:
                close_old_connections()

        with override_settings(SECONDARY_ACCESS_OWNER_ID=str(account_id)):
            self.assertTrue(enroll(account_id, login, "test-password", "012345"))
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(fail) for _ in range(6)]
                for future in futures:
                    self.assertIsNone(future.result(timeout=30))
            self.assertEqual(AccessState.objects.get(account=owner).failures, 5)
            self.assertIsNone(unlock(account_id, login, "012345"))
