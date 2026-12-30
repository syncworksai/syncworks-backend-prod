from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase, override_settings

from user_accounts.step_up_policy import (
    ATTEMPT_LIMIT, IDLE_TIMEOUT, LOCKOUT_DURATION,
    Attempts, encode_pin, issue_grant, valid_pin, verify_pin,
)


class StepUpPolicyTests(SimpleTestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    @override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
    def test_pin_format_and_pepper(self):
        pepper = "test-only-secret-material-" + "x" * 32
        self.assertTrue(valid_pin("012345"))
        for bad in ("12345", "1234567", "１２３４５６", 123456, "12345\n"):
            self.assertFalse(valid_pin(bad))
        encoded = encode_pin("012345", pepper)
        self.assertNotIn("012345", encoded)
        self.assertTrue(verify_pin("012345", encoded, pepper))
        self.assertFalse(verify_pin("012346", encoded, pepper))
        self.assertFalse(verify_pin("012345", encoded, "missing"))
        with self.assertRaises(ValueError):
            encode_pin("012345", "")

    def test_attempt_limit_and_expiry(self):
        attempts = Attempts()
        for _ in range(ATTEMPT_LIMIT):
            attempts = attempts.failed(self.now)
        self.assertTrue(attempts.blocked(self.now))
        self.assertEqual(attempts.failed(self.now), attempts)
        end = self.now + LOCKOUT_DURATION
        self.assertFalse(attempts.blocked(end))
        self.assertEqual(attempts.failed(end).failures, 1)

    def test_grant_binding_and_expiry(self):
        secret, grant = issue_grant(account_id=1, login_secret="test-login", now=self.now)
        def permits(**changes):
            args = dict(account_id=1, login_secret="test-login", presented_grant=secret, now=self.now)
            args.update(changes)
            return grant.permits(**args)
        self.assertNotEqual(secret, grant.grant_digest)
        self.assertTrue(permits())
        self.assertFalse(permits(account_id=2))
        self.assertFalse(permits(login_secret="different-login"))
        self.assertFalse(permits(presented_grant="wrong"))
        self.assertFalse(permits(now=self.now + IDLE_TIMEOUT))
        self.assertIsNone(grant.refreshed(account_id=1, login_secret="test-login",
                          presented_grant=secret, now=self.now + IDLE_TIMEOUT))
        later = self.now + timedelta(seconds=30)
        refreshed = grant.refreshed(account_id=1, login_secret="test-login",
                                    presented_grant=secret, now=later)
        self.assertEqual(refreshed.idle_until, later + IDLE_TIMEOUT)
