import unittest
from household_finance_access import AccountGrant, can_read_account

class AccessTests(unittest.TestCase):
    def allowed(self, grant, actor="b", household="h", members=frozenset({"a","b"}), assistant=False):
        return can_read_account(grant, actor_id=actor, household_id=household,
                                active_member_ids=members, via_assistant=assistant)
    def test_private_by_default(self):
        self.assertFalse(self.allowed(AccountGrant("h","a")))
    def test_explicit_share(self):
        self.assertTrue(self.allowed(AccountGrant("h","a",frozenset({"b"}))))
    def test_cross_household(self):
        self.assertFalse(self.allowed(AccountGrant("h","a",frozenset({"b"})), household="other"))
    def test_revoked_membership(self):
        self.assertFalse(self.allowed(AccountGrant("h","a",frozenset({"b"})), members=frozenset({"a"})))
    def test_assistant_requires_opt_in(self):
        self.assertFalse(self.allowed(AccountGrant("h","a"), actor="a", assistant=True))
