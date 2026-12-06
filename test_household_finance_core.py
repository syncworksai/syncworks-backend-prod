import unittest
from decimal import Decimal
from household_finance_core import monthly_snapshot, compare_monthly_scenarios

class HouseholdFinanceTests(unittest.TestCase):
    def snapshot(self, income):
        return monthly_snapshot(net_income=income, essential_expenses=[1800], debt_minimums=[500], other_commitments=[200])
    def test_single_income_deficit(self):
        self.assertEqual(self.snapshot([2000])["status"], "deficit")
    def test_dual_income_surplus(self):
        self.assertEqual(self.snapshot([2000, 1500])["monthly_remainder"], Decimal("1000"))
    def test_missing_amount(self):
        with self.assertRaises(ValueError):
            self.snapshot([None])
    def test_scenario(self):
        result = compare_monthly_scenarios(self.snapshot([2000]), self.snapshot([2500]), upfront_cost=1000)
        self.assertEqual(result["simple_break_even_months"], Decimal("2"))
