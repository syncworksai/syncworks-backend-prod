from dataclasses import replace
from datetime import date,datetime,timezone
from django.test import SimpleTestCase
from user_accounts.services.business_commercial_policy import CollectionEvidence,CRM_LEADS_METERED,FULL_BUSINESS_FLAT
from user_accounts.services.business_monthly_fee_review import (
    FinalizedInvoiceEvidence,VerifiedInvoiceWebhook,HostedAutopayConsent,
    founder_monthly_projection,review_month,review_combined_invoice,CurrentPlanEvidence,ApprovedAddonEvidence,review_invoice_month,review_month_portfolio,autopay_review_eligible,
)


class MonthlyFeeReviewTests(SimpleTestCase):
    def setUp(self):
        self.as_of=datetime(2027,3,2,tzinfo=timezone.utc)
        self.a=CollectionEvidence(7,"a",CRM_LEADS_METERED,True,"VENMO","USD",1000000,1000000,
            True,True,True,True,collected_at=datetime(2027,1,12,tzinfo=timezone.utc),
            service_subtotal_cents=1000000,sales_tax_cents=0,platform_fee_pass_through_cents=0,
            other_disclosed_charges_cents=0,breakdown_verified=True)
        self.b=replace(self.a,collection_id="b",method="CASH_APP")
        self.c=replace(self.a,collection_id="c",method="CHECK",collected_at=datetime(2027,2,12,tzinfo=timezone.utc))
        self.jan=review_month(7,"2027-01","America/Chicago",[self.a,self.b,self.c],as_of=self.as_of)
        self.feb=review_month(7,"2027-02","America/Chicago",[self.a,self.b,self.c],as_of=self.as_of)
        self.jan_bill=review_combined_invoice(7,"2027-01","America/Chicago",CurrentPlanEvidence(7,"2027-01",CRM_LEADS_METERED,True,True),as_of=self.as_of)
        self.feb_bill=review_combined_invoice(7,"2027-02","America/Chicago",CurrentPlanEvidence(7,"2027-02",CRM_LEADS_METERED,True),as_of=self.as_of,prior_month=self.jan,prior_month_verified=True)
        self.invoice=FinalizedInvoiceEvidence(7,"2027-01",self.jan_bill["ledger_digest"],"acct_fixture","cus_fixture","in_fixture_jan","USD",4995,date(2027,2,10),True,False)
        self.event=VerifiedInvoiceWebhook("evt_fixture","invoice.paid",True,True,7,"2027-01",self.jan_bill["ledger_digest"],
            "acct_fixture","cus_fixture","in_fixture_jan","USD",4995,4995,0,False,True,False)

    def test_monthly_per_transaction_fee_digest_and_held_receipts(self):
        self.assertEqual(self.jan["accrued_fee_preview_cents"],10000)
        self.assertEqual(self.feb["accrued_fee_preview_cents"],5000)
        self.assertFalse(self.jan["finalization_enabled"])
        self.assertIsNone(self.jan["payment_link"])
        repeat=review_month(7,"2027-01","America/Chicago",[self.b,self.a,self.a,self.c],as_of=self.as_of)
        self.assertEqual(repeat["ledger_digest"],self.jan["ledger_digest"])
        self.assertEqual(repeat["idempotency_key_preview"],self.jan["idempotency_key_preview"])
        held=review_month(7,"2027-01","America/Chicago",[self.a,replace(self.a,method="CASH"),replace(self.b,collected_at=None)],as_of=self.as_of)
        self.assertFalse(held["reconciliation_complete_preview"])
        self.assertGreater(held["held_transaction_count"],0)
        self.assertGreater(held["unassigned_date_receipt_count"],0)
        flat=review_month(7,"2027-01","America/Chicago",[replace(self.a,tier_at_collection=FULL_BUSINESS_FLAT)],as_of=self.as_of)
        self.assertEqual(flat["accrued_fee_preview_cents"],0)

    def test_matching_verified_stripe_paid_event_only_and_idempotency(self):
        r=review_invoice_month(self.jan_bill,self.invoice,[self.event,self.event],as_of_date=date(2027,2,20))
        self.assertEqual(r["status"],"paid_verified_preview")
        self.assertEqual(r["invoice_collected_verified_preview_cents"],4995)
        self.assertEqual(r["invoice_outstanding_preview_cents"],0)
        for bad in (
            replace(self.event,signature_verified=False),replace(self.event,provider_receipt_verified=False),
            replace(self.event,business_id=8),replace(self.event,stripe_customer_id="cus_wrong"),
            replace(self.event,stripe_account_id="acct_wrong"),replace(self.event,livemode=True),
            replace(self.event,ledger_digest="wrong"),replace(self.event,period="2027-02"),
            replace(self.event,amount_paid_cents=4994),replace(self.event,amount_remaining_cents=1),
            replace(self.event,paid_out_of_band=True),replace(self.event,actual_platform_collection_verified=False),
        ):
            result=review_invoice_month(self.jan_bill,self.invoice,[bad],as_of_date=date(2027,2,20))
            self.assertEqual(result["status"],"reconciliation_review")
            self.assertIsNone(result["invoice_collected_verified_preview_cents"])
        duplicate_conflict=review_invoice_month(self.jan_bill,self.invoice,[self.event,replace(self.event,event_type="invoice.payment_failed")],as_of_date=date(2027,2,20))
        self.assertEqual(duplicate_conflict["status"],"reconciliation_review")
        refund=review_invoice_month(self.jan_bill,self.invoice,[self.event,replace(self.event,event_id="evt_refund",event_type="charge.refunded")],as_of_date=date(2027,2,20))
        self.assertEqual(refund["status"],"reconciliation_review")

    def test_overdue_review_not_lockout_and_preserved_functions(self):
        failure=replace(self.event,event_type="invoice.payment_failed",event_id="evt_fail",amount_paid_cents=0,amount_remaining_cents=4995,actual_platform_collection_verified=False)
        first=review_invoice_month(self.jan_bill,self.invoice,[failure],as_of_date=date(2027,2,10))
        self.assertEqual(first["status"],"payment_failed_review")
        self.assertTrue(first["warning_recommended"]);self.assertFalse(first["restriction_review_recommended"])
        old=review_invoice_month(self.jan_bill,self.invoice,[],as_of_date=date(2027,5,11),prior_warning_verified=True)
        self.assertEqual(old["overdue_days"],90)
        self.assertTrue(old["restriction_review_recommended"])
        self.assertFalse(old["restriction_enforcement_enabled"])
        for key in ("read_only_history","export","active_customer_jobs","active_job_status","billing","pay","support","appeal"):
            self.assertIn(key,old["preserved_functions"])
        no_warning=review_invoice_month(self.jan_bill,self.invoice,[],as_of_date=date(2027,5,11))
        self.assertFalse(no_warning["restriction_review_recommended"])
        appeal=review_invoice_month(self.jan_bill,self.invoice,[],as_of_date=date(2027,5,11),prior_warning_verified=True,open_appeal=True)
        self.assertFalse(appeal["restriction_review_recommended"])

    def test_new_month_does_not_erase_earlier_unpaid_and_reused_invoice_held(self):
        feb_inv=replace(self.invoice,period="2027-02",ledger_digest=self.feb_bill["ledger_digest"],invoice_id="in_fixture_feb",amount_due_cents=14995,due_date=date(2027,3,10))
        feb_event=replace(self.event,event_id="evt_feb",period="2027-02",ledger_digest=self.feb_bill["ledger_digest"],invoice_id="in_fixture_feb",amount_due_cents=14995,amount_paid_cents=14995)
        portfolio=review_month_portfolio([self.jan_bill,self.feb_bill],[self.invoice,feb_inv],[feb_event],as_of_date=date(2027,5,11),prior_warnings=("2027-01",))
        self.assertEqual(portfolio["verified_known_outstanding_preview_cents"],4995)
        self.assertEqual([x["status"] for x in portfolio["months"]],["overdue_review","paid_verified_preview"])
        reused=review_month_portfolio([self.jan_bill,self.feb_bill],[self.invoice,replace(feb_inv,invoice_id=self.invoice.invoice_id)],[self.event],as_of_date=date(2027,5,11))
        self.assertEqual(reused["unreconciled_month_count"],2)

    def test_explicit_autopay_consent_not_card_on_file(self):
        consent=HostedAutopayConsent(7,"acct_fixture","cus_fixture","pm_fixture",True,True,True,
            datetime(2027,1,1,tzinfo=timezone.utc),None,"terms-review-1",False)
        self.assertTrue(autopay_review_eligible(self.invoice,consent,as_of=self.as_of,required_terms_version="terms-review-1"))
        for bad in (replace(consent,explicit_monthly_platform_fee_consent=False),replace(consent,authorized_owner_verified=False),replace(consent,hosted_setup_verified=False),replace(consent,revoked_at=self.as_of),replace(consent,stripe_customer_id="cus_wrong"),replace(consent,terms_version="old"),replace(consent,payment_method_token="4111111111111111")):
            self.assertFalse(autopay_review_eligible(self.invoice,bad,as_of=self.as_of,required_terms_version="terms-review-1"))


    def test_combined_exact_example_and_flat_switch(self):
        jan_fee=review_month(7,"2027-01","America/Chicago",[self.a],as_of=self.as_of)
        feb_plan=CurrentPlanEvidence(7,"2027-02",CRM_LEADS_METERED,True)
        feb=review_combined_invoice(7,"2027-02","America/Chicago",feb_plan,as_of=self.as_of,prior_month=jan_fee,prior_month_verified=True)
        self.assertEqual(self.jan_bill["invoice_total_preview_cents"],4995)
        self.assertEqual(feb["invoice_total_preview_cents"],9995)
        self.assertEqual(feb["prior_fee_preview_cents"],5000)
        self.assertEqual(len(feb["lines"]),2)
        self.assertFalse(feb["finalization_enabled"])
        flat=review_combined_invoice(7,"2027-02","America/Chicago",replace(feb_plan,tier=FULL_BUSINESS_FLAT),as_of=self.as_of,prior_month=jan_fee,prior_month_verified=True)
        self.assertEqual(flat["invoice_total_preview_cents"],14995)
        flat_fee=review_month(7,"2027-01","America/Chicago",[replace(self.a,tier_at_collection=FULL_BUSINESS_FLAT)],as_of=self.as_of)
        flat_only=review_combined_invoice(7,"2027-02","America/Chicago",replace(feb_plan,tier=FULL_BUSINESS_FLAT),as_of=self.as_of,prior_month=flat_fee,prior_month_verified=True)
        self.assertEqual(flat_only["invoice_total_preview_cents"],9995)
        self.assertEqual(len(flat_only["lines"]),1)

    def test_hold_missing_wrong_or_previously_finalized_sources(self):
        plan=CurrentPlanEvidence(7,"2027-02",CRM_LEADS_METERED,True)
        def make(**kw):
            return review_combined_invoice(7,"2027-02","America/Chicago",plan,as_of=self.as_of,**kw)
        invalid=[make(),make(prior_month=self.jan),make(prior_month=self.feb,prior_month_verified=True),make(prior_month={**self.jan,"accrued_fee_preview_cents":1},prior_month_verified=True),make(prior_month=self.jan,prior_month_verified=True,finalized_line_keys=["platform:7:prior-fee:2027-01"]), make(prior_month=self.jan,prior_month_verified=True,finalized_line_keys=["platform:7:base:2027-02"])]
        for bill in invalid:
            self.assertIsNone(bill["invoice_total_preview_cents"]);self.assertFalse(bill["reconciliation_complete_preview"])
        addon=ApprovedAddonEvidence(7,"2027-02","synthetic-only",123,"approval-fixture",True)
        approved=make(prior_month=self.jan,prior_month_verified=True,approved_addons=[addon])
        self.assertEqual(approved["invoice_total_preview_cents"],15118)
        self.assertIsNone(make(prior_month=self.jan,prior_month_verified=True,approved_addons=[replace(addon,verified=False)])["invoice_total_preview_cents"])


    def test_projection_separates_mtd_accrued_owed_and_verified_collected(self):
        as_of=datetime(2027,2,15,tzinfo=timezone.utc)
        accrual=review_month(7,"2027-02","America/Chicago",[self.c],as_of=as_of)
        feb_plan=CurrentPlanEvidence(7,"2027-02",CRM_LEADS_METERED,True)
        jan_fee=review_month(7,"2027-01","America/Chicago",[self.a],as_of=self.as_of)
        feb_bill=review_combined_invoice(7,"2027-02","America/Chicago",feb_plan,as_of=as_of,prior_month=jan_fee,prior_month_verified=True)
        feb_invoice=replace(self.invoice,period="2027-02",ledger_digest=feb_bill["ledger_digest"],invoice_id="in_feb",amount_due_cents=9995,due_date=date(2027,2,10))
        feb_payment=replace(self.event,period="2027-02",ledger_digest=feb_bill["ledger_digest"],invoice_id="in_feb",amount_due_cents=9995,amount_paid_cents=9995,paid_at=datetime(2027,2,12,tzinfo=timezone.utc))
        portfolio=review_month_portfolio([self.jan_bill,feb_bill],[self.invoice,feb_invoice],[feb_payment],as_of_date=as_of.date())
        p=founder_monthly_projection(accrual,feb_plan,CRM_LEADS_METERED,portfolio,as_of=as_of)
        self.assertEqual(p["verified_subset_accrued_fee_preview_cents"],5000)
        self.assertEqual(p["known_owed_outstanding_preview_cents"],4995)
        self.assertEqual(p["invoice_collected_mtd_verified_subset_preview_cents"],9995)
        self.assertEqual(p["fee_collected_mtd_verified_subset_preview_cents"],5000)
        self.assertEqual(p["projected_next_invoice_subtotal_preview_cents"],9995)
        self.assertFalse(p["autopay_enabled"])
        self.assertNotIn("in_feb",str(p))
        self.assertNotIn("cus_fixture",str(p))
        self.assertIsNone(founder_monthly_projection(accrual,replace(feb_plan,verified=False),FULL_BUSINESS_FLAT,portfolio,as_of=as_of)["verified_current_tier"])
