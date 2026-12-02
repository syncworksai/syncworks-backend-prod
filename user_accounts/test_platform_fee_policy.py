import unittest

from user_accounts.platform_fee_policy import quote_customer_platform_fee


class CustomerPlatformFeePolicyTests(unittest.TestCase):
    def test_fee_boundaries(self):
        for service, expected in [(0, 0), (1, 50), (49, 50), (50, 50), (1000, 50),
                                  (4949, 50), (4999, 50), (5000, 50),
                                  (5049, 50), (5050, 51),
                                  (35000, 350), (199949, 1999),
                                  (199950, 2000), (200000, 2000),
                                  (1000000, 2000)]:
            with self.subTest(service=service):
                quote = quote_customer_platform_fee(service)
                self.assertEqual(quote.platform_fee_cents, expected)
                self.assertEqual(quote.customer_total_before_processing_cents,
                                 service + expected)
                self.assertEqual(quote.business_service_proceeds_before_processing_cents,
                                 service)

    def test_invalid_inputs(self):
        for bad in [-1, 10.5, "100", True, None]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                quote_customer_platform_fee(bad)


if __name__ == "__main__":
    unittest.main()
