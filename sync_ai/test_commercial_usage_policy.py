from unittest import TestCase
from sync_ai.commercial_usage_policy import usage_decision, topup_provider_capacity, supplemental_capacity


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
