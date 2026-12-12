import unittest
from household_finance_provider_policy import enrollment_allowed

class ProviderPolicyTests(unittest.TestCase):
    def check(self, **overrides):
        args = dict(provider="plaid", environment="trial", cumulative_enrollments=9,
                    requested_products={"transactions"}, pilot_authorized=True,
                    free_plan_verified=True)
        args.update(overrides)
        return enrollment_allowed(**args)
    def test_trial(self):
        self.assertTrue(self.check())
    def test_cap(self):
        self.assertFalse(self.check(cumulative_enrollments=10))
    def test_unverified_plan(self):
        self.assertFalse(self.check(free_plan_verified=False))
    def test_paid_environment(self):
        self.assertFalse(self.check(environment="production"))
    def test_payments_disallowed(self):
        self.assertFalse(self.check(requested_products={"transfer"}))
    def test_nonpilot(self):
        self.assertFalse(self.check(pilot_authorized=False))
    def test_teller_cap(self):
        self.assertFalse(self.check(provider="teller", environment="development", cumulative_enrollments=100))
