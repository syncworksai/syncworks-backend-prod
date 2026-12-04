from unittest import TestCase
from datetime import datetime, timedelta, timezone
from sync_ai.commercial_usage_policy import usage_decision, topup_provider_capacity, supplemental_capacity, next_offer, current_period_credit, validate_manual_grant


class CommercialUsagePolicyTests(TestCase):
    def test_thresholds(self):
        self.assertFalse(usage_decision(79, 100)["offer_topup"])
        self.assertTrue(usage_decision(80, 100)["offer_topup"])
        self.assertFalse(usage_decision(89, 100)["reminder"])
        self.assertTrue(usage_decision(90, 100)["reminder"])
        self.assertFalse(usage_decision(100, 100)["metered_access"])
        self.assertFalse(usage_decision(0, 0)["metered_access"])

    def test_capacity(self):
        self.assertEqual(topup_provider_capacity(45, 10), 45)
        self.assertEqual(topup_provider_capacity(110, 0), 0)
        self.assertEqual(supplemental_capacity(199900, 24000), 15980)
        self.assertEqual(supplemental_capacity(100, 30), 0)

    def test_invalid_inputs(self):
        for invalid in (-1, True, 1.5, None):
            with self.assertRaises(ValueError):
                usage_decision(invalid, 100)

    def test_offer_history(self):
        self.assertIsNone(next_offer(79, 100))
        self.assertEqual(next_offer(80, 100), "initial")
        self.assertIsNone(next_offer(90, 100, initial_sent=True))
        self.assertEqual(next_offer(90, 100, initial_sent=True, initial_declined=True), "reminder")
        self.assertIsNone(next_offer(99, 100, initial_sent=True, initial_declined=True, reminder_sent=True))
        self.assertIsNone(next_offer(99, 100, purchased=True))
        with self.assertRaises(ValueError):
            next_offer(90, 100, initial_declined=True)

    def test_period_expiration(self):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        end = start + timedelta(days=31)
        self.assertEqual(current_period_credit(now=start, period_start=start, period_end=end, credit_cents=50), 50)
        self.assertEqual(current_period_credit(now=end, period_start=start, period_end=end, credit_cents=50), 0)

    def test_grant_approval_and_capacity(self):
        self.assertEqual(validate_manual_grant(25, 100, approved=True), 25)
        for amount, approved in [(0, True), (101, True), (25, False)]:
            with self.assertRaises(ValueError):
                validate_manual_grant(amount, 100, approved=approved)
