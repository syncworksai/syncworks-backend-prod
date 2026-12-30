from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory, force_authenticate
from user_accounts.services.business_commercial_policy import (
    LEADS_ONLY, CRM_LEADS_METERED, FULL_BUSINESS_FLAT, PLANS,
    CollectionEvidence, PlatformFeeSettlementEvidence,
    transaction_fee_preview_cents, fee_reconciliation_preview, plan_review, replacement_review,
)
from user_accounts.viewsets.business_commercial_review import BusinessCommercialPlanReviewAPIView


class BusinessCommercialPolicyTests(SimpleTestCase):
    def setUp(self):
        self.payment=CollectionEvidence(7,"collection-1",CRM_LEADS_METERED,True,"CASH","USD",
            1000000,1000000,True,True,True,True,service_subtotal_cents=1000000,sales_tax_cents=0,platform_fee_pass_through_cents=0,other_disclosed_charges_cents=0,breakdown_verified=True)

    def test_exact_three_exclusive_tiers_and_replacement_review(self):
        review=plan_review(7)
        self.assertEqual([p["monthly_cents"] for p in review["plans"]],[2995,4995,9995])
        self.assertEqual([p["transaction_fee_bps"] for p in review["plans"]],[0,100,0])
        self.assertEqual(PLANS[CRM_LEADS_METERED].transaction_fee_cap_cents,5000)
        self.assertEqual(PLANS[CRM_LEADS_METERED].fee_payer,"BUSINESS")
        self.assertIsNone(review["minimum_fee_cents"])
        self.assertIsNone(review["current_plan"])
        self.assertFalse(review["checkout_enabled"])
        self.assertEqual(review["proration_status"],"pending")
        change=replacement_review(7,LEADS_ONLY,CRM_LEADS_METERED)
        self.assertEqual(change["monthly_difference_cents"],2000)
        self.assertEqual(change["new_monthly_cents"],4995)
        self.assertFalse(change["creates_new_business"]);self.assertFalse(change["dual_subscription"])
        self.assertEqual(replacement_review(7,CRM_LEADS_METERED,FULL_BUSINESS_FLAT)["monthly_difference_cents"],5000)
        for bad in ("SBO","FULL","LEADS"):
            with self.assertRaises(ValueError):replacement_review(7,bad,FULL_BUSINESS_FLAT)

    def test_per_transaction_cap_and_no_minimum_preview_across_methods(self):
        for method in ("CARD","CASH","CHECK","EXTERNAL_POS","VENMO","CASH_APP"):
            self.assertEqual(transaction_fee_preview_cents(replace(self.payment,method=method)),5000)
            self.assertEqual(transaction_fee_preview_cents(replace(self.payment,method=method,collected_cents=2500,eligible_principal_cents=2500,service_subtotal_cents=2500)),25)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,collected_cents=1,eligible_principal_cents=1,service_subtotal_cents=1)),0)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,collected_cents=50,eligible_principal_cents=50,service_subtotal_cents=50)),1)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,collected_cents=0,eligible_principal_cents=0,service_subtotal_cents=0)),0)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,tier_at_collection=LEADS_ONLY)),0)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,tier_at_collection=FULL_BUSINESS_FLAT)),0)
        self.assertEqual(transaction_fee_preview_cents(replace(self.payment,is_eligible=False,eligible_principal_cents=0)),0)

    def test_pre_tax_service_subtotal_excludes_tax_and_platform_fee_pass_through(self):
        example=replace(self.payment,collected_cents=11100,eligible_principal_cents=10000,
            service_subtotal_cents=10000,sales_tax_cents=1000,platform_fee_pass_through_cents=100,
            pass_through_lawful_verified=True)
        self.assertEqual(transaction_fee_preview_cents(example),100)
        no_pass=replace(example,collected_cents=11000,platform_fee_pass_through_cents=0,pass_through_lawful_verified=False)
        self.assertEqual(transaction_fee_preview_cents(no_pass),100)
        self.assertIsNone(transaction_fee_preview_cents(replace(example,pass_through_lawful_verified=False)))
        self.assertIsNone(transaction_fee_preview_cents(replace(example,collected_cents=11200,platform_fee_pass_through_cents=200)))
        self.assertIsNone(transaction_fee_preview_cents(replace(example,eligible_principal_cents=11100)))
        self.assertIsNone(transaction_fee_preview_cents(replace(example,sales_tax_cents=None)))
        self.assertIsNone(transaction_fee_preview_cents(replace(example,breakdown_verified=False)))

    def test_unverified_or_refunded_or_non_usd_is_held_not_zero(self):
        for bad in (
            replace(self.payment,tier_verified=False),replace(self.payment,tier_at_collection="SBO"),
            replace(self.payment,actually_collected_verified=False),
            replace(self.payment,syncworks_record_verified=False),
            replace(self.payment,eligibility_verified=False),replace(self.payment,is_eligible=None),
            replace(self.payment,eligible_principal_cents=1000001),replace(self.payment,eligible_principal_cents=-1),
            replace(self.payment,eligible_principal_cents=True),
            replace(self.payment,refund_or_dispute_state="REFUNDED"),
            replace(self.payment,refund_or_dispute_state="PARTIAL_DISPUTE"),
            replace(self.payment,method="UNKNOWN"),replace(self.payment,currency="EUR"),
        ):self.assertIsNone(transaction_fee_preview_cents(bad))

    def test_owed_vs_verified_platform_collected_and_duplicate_receipts(self):
        p=self.payment
        q=replace(p,collection_id="collection-2",method="CHECK") # separate $50 cap
        flat=replace(p,collection_id="collection-3",tier_at_collection=FULL_BUSINESS_FLAT)
        foreign=replace(p,business_id=8,collection_id="foreign")
        unknown=replace(p,collection_id="unknown",actually_collected_verified=False)
        receipt=PlatformFeeSettlementEvidence(7,p.collection_id,"platform-fee-1",2000,True)
        result=fee_reconciliation_preview(7,[p,p,q,flat,foreign,unknown],[receipt,receipt])
        self.assertEqual(result["reviewed_transaction_count"],3)
        self.assertEqual(result["held_transaction_count"],1)
        self.assertEqual(result["fee_owed_preview_cents"],10000)
        self.assertEqual(result["fee_collected_verified_preview_cents"],2000)
        self.assertEqual(result["fee_outstanding_preview_cents"],8000)
        self.assertEqual(result["status"],"preview_only")
        self.assertNotIn("foreign",str(result))
        conflict=fee_reconciliation_preview(7,[p,replace(p,method="CARD")],[receipt])
        self.assertEqual(conflict["held_transaction_count"],1)
        self.assertIsNone(conflict["transactions"][0]["fee_owed_preview_cents"])
        over=fee_reconciliation_preview(7,[p],[replace(receipt,amount_cents=5001)])
        self.assertEqual(over["invalid_settlement_count"],1)
        self.assertEqual(over["held_transaction_count"],1)
        uncertain=fee_reconciliation_preview(7,[p],[replace(receipt,verified=False)])
        self.assertEqual(uncertain["held_transaction_count"],1)
        reused=fee_reconciliation_preview(7,[p,q],[receipt,replace(receipt,collection_id=q.collection_id)])
        self.assertEqual(reused["held_transaction_count"],2)

    def test_owner_only_read_review_no_checkout(self):
        business=SimpleNamespace(pk=7,owner_id=1)
        factory=APIRequestFactory();view=BusinessCommercialPlanReviewAPIView.as_view()
        with patch("user_accounts.viewsets.business_commercial_review._business_context",return_value=(business,None,True)):
            for actor_id,expected in [(2,403),(1,200)]:
                req=factory.get("/business-kpis/commercial-plan-review/")
                force_authenticate(req,user=SimpleNamespace(id=actor_id,is_authenticated=True))
                r=view(req);self.assertEqual(r.status_code,expected)
                if expected==200:
                    self.assertEqual(r.data["business_id"],7)
                    self.assertFalse(r.data["checkout_enabled"])
                    self.assertEqual(r.data["upgrade_mode"],"same_business_replacement")
            req=factory.post("/business-kpis/commercial-plan-review/",{"plan":CRM_LEADS_METERED},format="json")
            force_authenticate(req,user=SimpleNamespace(id=1,is_authenticated=True))
            self.assertEqual(view(req).status_code,405)

    @override_settings(STRIPE_MODULE_CHECKOUT_ENABLED=True, STRIPE_SECRET_KEY="sk_test_fixture", PLATFORM_BASE_URL="https://example.invalid")
    def test_legacy_business_checkout_rejected_even_if_general_checkout_enabled(self):
        from user_accounts.viewsets.subscriptions import CreateSubscriptionCheckoutSessionAPIView, _resolve_price_id_for_module
        view=CreateSubscriptionCheckoutSessionAPIView.as_view()
        factory=APIRequestFactory()
        with patch("user_accounts.viewsets.subscriptions.stripe.Price.retrieve") as retrieve, patch("user_accounts.viewsets.subscriptions.stripe.Customer.create") as customer, patch("user_accounts.viewsets.subscriptions.stripe.checkout.Session.create") as checkout:
            for module in ("SBO","LEADS","SBO_FLAT",LEADS_ONLY,CRM_LEADS_METERED,FULL_BUSINESS_FLAT):
                req=factory.post("/billing/subscription/subscribe/",{"modules":[module,"FINANCE"]},format="json")
                force_authenticate(req,user=SimpleNamespace(id=1,is_authenticated=True))
                self.assertEqual(view(req).status_code,503)
                with self.assertRaises(ValueError):_resolve_price_id_for_module(module)
            retrieve.assert_not_called();customer.assert_not_called();checkout.assert_not_called()
