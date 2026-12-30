from dataclasses import replace
from datetime import date,datetime,timezone
from unittest import TestCase
from user_accounts.services.business_commercial_policy import CRM_LEADS_METERED
from user_accounts.services.invoice_tax_review import (
    ManualTaxLine,verified_invoice_tax_preview,FixedFareRule,CompletedServiceReceipt,fixed_fare_auto_draft_review,
)


class InvoiceTaxReviewTests(TestCase):
    def setUp(self):
        self.day=date(2027,1,5)
        self.line=ManualTaxLine("service","SERVICE_SUBTOTAL",10000,10000,1000,"TAXABLE","10",
          "ILLUSTRATIVE-JURISDICTION","verified-location-fixture","synthetic-fixed-fare",
          self.day,self.day,"fictional-rate-provenance",True,True,True,"VERIFIED_REGISTERED")
        self.fee=replace(self.line,line_id="fee",kind="PLATFORM_FEE_PASS_THROUGH",subtotal_cents=100,
          taxable_cents=0,tax_cents=0,classification="NONTAXABLE",rate_percent="0",
          provenance_ref="fictional-fee-tax-determination")
    def preview(self,lines,**kw):
        params=dict(business_id=7,ticket_id=42,plan_code=CRM_LEADS_METERED,lines=lines,
            transaction_date=self.day,service_location_ref="verified-location-fixture",service_category_key="synthetic-fixed-fare",
            fee_pass_through_lawful_verified=True)
        params.update(kw)
        return verified_invoice_tax_preview(**params)
    def test_illustrative_tax_excluded_and_customer_pass_through_not_compounded(self):
        result=self.preview([self.line,self.fee])
        self.assertEqual(result["service_subtotal_cents"],10000)
        self.assertEqual(result["sales_tax_cents"],1000)
        self.assertEqual(result["customer_total_preview_cents"],11100)
        self.assertEqual(result["platform_fee_math_preview_cents"],100)
        self.assertFalse(result["platform_fee_earned"])
        self.assertFalse(result["invoice_issuance_enabled"])
        self.assertFalse(result["automatic_tax_enabled"])
    def test_unknown_tax_location_registration_or_rate_hold(self):
        for bad in (replace(self.line,rate_percent=None),replace(self.line,tax_cents=999),
                    replace(self.line,registration_status="UNKNOWN"),replace(self.line,service_location_ref="wrong"),
                    replace(self.line,provenance_ref=""),replace(self.line,owner_review_verified=False),
                    replace(self.line,taxability_verified=False),replace(self.line,effective_date=date(2027,2,1))):
            r=self.preview([bad,self.fee])
            self.assertIsNone(r["sales_tax_cents"]);self.assertIsNone(r["customer_total_preview_cents"])
            self.assertEqual(r["status"],"held_tax_review")
        self.assertEqual(self.preview([self.line,self.fee],fee_pass_through_lawful_verified=False)["status"],"held_tax_review")
        markup=replace(self.fee,subtotal_cents=200)
        self.assertEqual(self.preview([self.line,markup])["status"],"held_tax_review")
    def test_fixed_fare_optional_draft_after_completion_not_payment(self):
        rule=FixedFareRule(7,"synthetic-fixed-fare",10000,True,"PAYMENT_UPON_DELIVERY",True,True,self.day,True)
        receipt=CompletedServiceReceipt(7,42,"synthetic-fixed-fare",datetime(2027,1,5,tzinfo=timezone.utc),True,"COMPLETED",None)
        tax=self.preview([self.line,self.fee])
        ready=fixed_fare_auto_draft_review(rule,receipt,tax)
        self.assertTrue(ready["would_prepare_draft"])
        self.assertFalse(ready["draft_created"]);self.assertFalse(ready["paid"])
        self.assertFalse(ready["auto_issue_enabled"]);self.assertFalse(ready["auto_charge_enabled"]);self.assertFalse(ready["email_sent"])
        for changed in (replace(receipt,status="IN_PROGRESS"),replace(receipt,completion_verified=False),replace(receipt,existing_invoice_id=99),replace(receipt,business_id=8)):
            self.assertFalse(fixed_fare_auto_draft_review(rule,changed,tax)["would_prepare_draft"])
        self.assertFalse(fixed_fare_auto_draft_review(replace(rule,auto_draft_opt_in=False),receipt,tax)["would_prepare_draft"])
        self.assertFalse(fixed_fare_auto_draft_review(replace(rule,approved_fare_cents=11000),receipt,tax)["would_prepare_draft"])
        self.assertFalse(fixed_fare_auto_draft_review(rule,receipt,self.preview([replace(self.line,tax_cents=None)]))["would_prepare_draft"])
