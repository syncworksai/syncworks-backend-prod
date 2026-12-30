from decimal import Decimal
from django.test import SimpleTestCase
from user_accounts.services.marketplace_payment_policy import proposed_marketplace_quote


class FeePolicyQuoteTests(SimpleTestCase):
    def test_customer_pays_1_percent_in_addition_to_service(self):
        quote = proposed_marketplace_quote("100.00")
        self.assertEqual(quote.customer_platform_fee, Decimal("1.00"))
        self.assertEqual(quote.customer_total_before_tax, Decimal("101.00"))
        self.assertEqual(quote.connected_business_gross, Decimal("100.00"))
        self.assertEqual(quote.platform_gross_fee, Decimal("1.00"))

    def test_cent_rounding_and_disallowed_overrides(self):
        self.assertEqual(proposed_marketplace_quote("10.50").customer_platform_fee, Decimal("0.11"))
        for amount in ["-1.00", "1.001", "NaN", "Infinity"]:
            with self.assertRaises(ValueError):
                proposed_marketplace_quote(amount)
        with self.assertRaises(ValueError):
            proposed_marketplace_quote("100.00", platform_fee_bps=200)


    def test_approved_fee_policy_boundaries(self):
        from user_accounts.services.marketplace_payment_policy import approved_platform_fee_cents
        for amount, expected in [(0, 0), (1, 50), (4999, 50), (5000, 50),
                                 (5049, 50), (5050, 51), (10000, 100),
                                 (199949, 1999), (199950, 2000),
                                 (200000, 2000), (1000000, 2000)]:
            for kind in ("standard", "social_group"):
                with self.subTest(amount=amount, kind=kind):
                    self.assertEqual(approved_platform_fee_cents(amount, transaction_kind=kind), expected)

    def test_approved_rent_exception_and_invalid_input(self):
        from user_accounts.services.marketplace_payment_policy import approved_platform_fee_cents
        for amount in (1, 5000, 150000, 1000000):
            self.assertEqual(approved_platform_fee_cents(amount, transaction_kind="rent"), 100)
        self.assertEqual(approved_platform_fee_cents(0, transaction_kind="rent"), 0)
        for amount in (-1, True, "100", 1.5, None):
            with self.assertRaises(ValueError):
                approved_platform_fee_cents(amount, transaction_kind="standard")
        with self.assertRaises(ValueError):
            approved_platform_fee_cents(10000, transaction_kind="unknown")


    def test_pilot_fee_preview_1_percent_with_50_dollar_cap(self):
        from user_accounts.services.marketplace_payment_policy import pilot_platform_fee_preview_cents
        for amount, expected in [
            (0, 0), (1, 0), (49, 0), (50, 1), (1050, 11),
            (10000, 100), (25000, 250), (199950, 2000),
            (200000, 2000), (499949, 4999), (499950, 5000),
            (500000, 5000), (600000, 5000), (1000000, 5000),
        ]:
            with self.subTest(amount=amount):
                self.assertEqual(pilot_platform_fee_preview_cents(amount), expected)

    def test_pilot_fee_preview_rejects_invalid_principal(self):
        from user_accounts.services.marketplace_payment_policy import pilot_platform_fee_preview_cents
        for amount in (-1, True, "100", 1.5, None):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    pilot_platform_fee_preview_cents(amount)
