from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from user_accounts.models.personal_finance import FinanceAccount, FinanceConnection, FinanceTransaction
from user_accounts.services import plaid_finance as plaid
from user_accounts.services.finance_spending import classify_flow


class BankSandboxSpendingTests(APITestCase):
    base = "/api/v1/personal-finance/"
    link = "/api/v1/personal-finance/connections/plaid/"

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="bank-synthetic-owner", email="bank-owner@example.invalid", password="synthetic")
        self.other = User.objects.create_user(username="bank-synthetic-outsider", email="bank-other@example.invalid", password="synthetic")
        self.client.force_authenticate(self.owner)
        self.env = {
            "FINANCE_PLAID_SANDBOX_ENABLED": "true",
            "FINANCE_PLAID_SANDBOX_DATABASE_NAME": str(settings.DATABASES["default"]["NAME"]),
            "FINANCE_PLAID_SANDBOX_USER_IDS": str(self.owner.pk),
            "FINANCE_TOKEN_ENCRYPTION_KEY": "synthetic-encryption-only",
            "PLAID_ENV": "sandbox", "PLAID_CLIENT_ID": "synthetic-client", "PLAID_SECRET": "synthetic-secret",
        }

    def test_default_disabled_wrong_env_db_or_user_and_no_provider_calls(self):
        with patch.dict("os.environ", self.env), patch.object(plaid.requests, "post") as provider:
            valid = self.client.get(self.link+"status/").data
            self.assertTrue(valid["configured"])
            self.assertTrue(valid["sandbox_only"])
            self.client.force_authenticate(self.other)
            self.assertFalse(self.client.get(self.link+"status/").data["configured"])
            self.assertEqual(self.client.post(self.link+"link-token/", {"confirmed":True},format="json").status_code,503)
            self.client.force_authenticate(self.owner)
            for key, value in [("PLAID_ENV","production"),("FINANCE_PLAID_SANDBOX_ENABLED","false"),("FINANCE_PLAID_SANDBOX_DATABASE_NAME","unrelated"),("FINANCE_TOKEN_ENCRYPTION_KEY","")]:
                with patch.dict("os.environ", {key:value}):
                    self.assertFalse(self.client.get(self.link+"status/").data["configured"])
                    self.assertEqual(self.client.post(self.link+"link-token/", {"confirmed":True},format="json").status_code,503)
            with self.assertRaises(plaid.FinanceConnectionUnavailable):
                plaid.plaid_post("/transfer/create", {})
            with self.assertRaises(plaid.FinanceConnectionUnavailable):
                plaid.plaid_post("/transactions/sync", {"access_token":"access-production-private"})
            provider.assert_not_called()

    def test_signed_receipt_bound_to_owner_exact_public_token_and_transactions_only(self):
        with patch.dict("os.environ", self.env), patch.object(plaid, "plaid_post") as provider, patch.object(plaid, "sync_connection", side_effect=lambda row:row):
            self.assertEqual(self.client.post(self.link+"link-token/", {},format="json").status_code,400)
            provider.assert_not_called()
            provider.return_value={"link_token":"link-sandbox-synthetic"}
            response=self.client.post(self.link+"link-token/", {"confirmed":True},format="json")
            self.assertEqual(response.status_code,200)
            self.assertEqual(provider.call_args.args[1]["products"],["transactions"])
            self.assertNotIn("webhook",provider.call_args.args[1])
            intent=response.data["consent_intent"]
            token="public-sandbox-approved-synthetic"
            self.assertEqual(self.client.post(self.link+"exchange/", {"public_token":token},format="json").status_code,400)
            provider.reset_mock()
            self.client.force_authenticate(self.other)
            with patch.dict("os.environ",{"FINANCE_PLAID_SANDBOX_USER_IDS":f"{self.owner.pk},{self.other.pk}"}):
                self.assertEqual(self.client.post(self.link+"exchange/", {"public_token":token,"consent_intent":intent},format="json").status_code,502)
            provider.assert_not_called()
            self.client.force_authenticate(self.owner)
            receipt={"link_token":"link-sandbox-synthetic","metadata":{"initial_products":["transactions"]},
                     "link_sessions":[{"finished_at":"synthetic-finished","results":{"item_add_results":[{"public_token":token,"institution":{"institution_id":"ins_synthetic","name":"Fictional bank"}}]}}]}
            provider.return_value=receipt
            self.assertEqual(self.client.post(self.link+"exchange/",{"public_token":"public-sandbox-mismatch","consent_intent":intent},format="json").status_code,502)
            self.assertFalse(FinanceConnection.objects.filter(user=self.owner).exists())
            provider.reset_mock()
            provider.side_effect=[receipt,{"access_token":"access-sandbox-synthetic","item_id":"item-synthetic"}]
            response=self.client.post(self.link+"exchange/",{"public_token":token,"consent_intent":intent,"institution":{"name":"UNTRUSTED"}},format="json")
            self.assertEqual(response.status_code,201)
            self.assertEqual(response.data["institution_name"],"Fictional bank")
            self.assertNotIn("encrypted_access_token",response.data)
            row=FinanceConnection.objects.get(user=self.owner)
            self.assertEqual(row.metadata["provider_products"],["transactions"])
            self.assertNotEqual(row.encrypted_access_token,"access-sandbox-synthetic")
            self.assertEqual([call.args[0] for call in provider.call_args_list],["/link/token/get","/item/public_token/exchange"])

    def test_spending_owner_scope_pending_transfer_refund_unknown_and_pages(self):
        today=timezone.localdate()
        account=FinanceAccount.objects.create(user=self.owner,name="Synthetic checking",kind=FinanceAccount.Kind.CHECKING,currency="USD")
        foreign=FinanceAccount.objects.create(user=self.other,name="Foreign checking",kind=FinanceAccount.Kind.CHECKING,currency="USD")
        cad=FinanceAccount.objects.create(user=self.owner,name="Synthetic CAD",currency="CAD")
        def row(i,amount,primary="",detail="",pending=False,owner=None,acc=None,age=0):
            return FinanceTransaction.objects.create(user=owner or self.owner,account=acc or account,provider_transaction_id=f"synthetic-{i}",date=today-timedelta(days=age),amount=Decimal(amount),pending=pending,category_primary=primary,category_detailed=detail)
        row(1,"100","FOOD_AND_DRINK","FOOD_AND_DRINK_GROCERIES")
        row(2,"20","GENERAL_MERCHANDISE",age=1)
        row(3,"-5","GENERAL_MERCHANDISE")
        row(4,"-500","INCOME")
        row(5,"120","LOAN_PAYMENTS","LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        row(6,"-120","TRANSFER_IN")
        row(7,"25","FOOD_AND_DRINK",pending=True)
        row(8,"15")
        row(9,"75","LOAN_PAYMENTS")
        row(10,"99","FOOD_AND_DRINK",acc=cad)
        row(11,"999","FOOD_AND_DRINK",owner=self.other,acc=foreign)
        row(12,"999","FOOD_AND_DRINK",age=15)
        url=self.base+"transactions/spending-summary/?days=7"
        response=self.client.get(url)
        self.assertEqual(response.status_code,200)
        data=response.data
        self.assertEqual(data["gross_categorized_purchases"],"120.00")
        self.assertEqual(data["recorded_income"],"500.00")
        self.assertEqual(data["categorized_refunds"],"5.00")
        self.assertEqual(data["debt_payments"],"75.00")
        self.assertEqual(data["transfer_activity"],"240.00")
        self.assertEqual(data["review_activity"],"15.00")
        self.assertEqual(data["excluded_pending_count"],1)
        self.assertEqual(data["excluded_non_usd_count"],1)
        self.assertEqual(data["categories"][0],{"category":"GROCERIES","label":"Groceries","amount":"100.00"})
        self.assertEqual(len(data["daily"]),7)
        self.assertFalse(data["coverage_verified"])
        self.assertEqual(self.client.get(self.base+"transactions/spending-summary/?days=10000").status_code,400)
        self.assertEqual(self.client.get(url+"&user="+str(self.other.pk)).data["gross_categorized_purchases"],"120.00")
        cad.kind=FinanceAccount.Kind.CHECKING
        cad.current_balance=Decimal("900.00")
        cad.save(update_fields=["kind","current_balance"])
        account.current_balance=Decimal("100.00")
        account.save(update_fields=["current_balance"])
        self.assertEqual(self.client.get(self.base+"dashboard/").data["net_position"]["cash"],Decimal("100.00"))
        imported=FinanceTransaction.objects.get(user=self.owner,provider_transaction_id="synthetic-1")
        self.assertEqual(self.client.patch(self.base+f"transactions/{imported.pk}/",{"amount":"1.00"},format="json").status_code,400)
        self.assertEqual(self.client.delete(self.base+f"transactions/{imported.pk}/").status_code,400)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(url).status_code,{401,403})

    def test_pending_to_posted_and_modified_category_not_double_counted(self):
        today=timezone.localdate().isoformat()
        conn=FinanceConnection.objects.create(user=self.owner,provider_item_id="synthetic-item",encrypted_access_token="opaque",metadata={"provider_products":["transactions"]})
        account=FinanceAccount.objects.create(user=self.owner,connection=conn,name="Checking",provider_account_id="synthetic-account",currency="USD")
        pending={"transaction_id":"pending-synthetic","account_id":account.provider_account_id,"amount":8,"date":today,"pending":True,"iso_currency_code":"USD","personal_finance_category":{"primary":"FOOD_AND_DRINK"}}
        posted={**pending,"transaction_id":"posted-synthetic","pending_transaction_id":pending["transaction_id"],"pending":False,"amount":9}
        modified={**posted,"personal_finance_category":{"primary":"LOAN_PAYMENTS","detailed":"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"}}
        with patch.object(plaid,"decrypt_token",return_value="access-sandbox-synthetic"),patch.object(plaid,"plaid_post") as provider:
            provider.side_effect=[{"added":[pending],"next_cursor":"one","has_more":False},{"added":[posted],"next_cursor":"two","has_more":False},{"modified":[modified],"next_cursor":"three","has_more":False}]
            for _ in range(3):plaid.sync_transactions(conn)
        self.assertFalse(FinanceTransaction.objects.filter(provider_transaction_id=pending["transaction_id"]).exists())
        saved=FinanceTransaction.objects.get(provider_transaction_id=posted["transaction_id"])
        self.assertTrue(saved.is_transfer)
        self.assertEqual(saved.amount,Decimal("9.00"))
        self.assertEqual(saved.category_detailed,"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        data=self.client.get(self.base+"transactions/spending-summary/").data
        self.assertEqual(data["gross_categorized_purchases"],"0.00")
        self.assertEqual(data["transfer_activity"],"9.00")
        self.assertEqual(classify_flow(Decimal("-10"),"GENERAL_MERCHANDISE",""),"refund")
        FinanceTransaction.objects.create(user=self.owner,account=account,date=timezone.localdate(),amount=Decimal("9.00"),category_primary="GENERAL_MERCHANDISE")
        manual_review=self.client.get(self.base+"transactions/spending-summary/").data
        self.assertEqual(manual_review["gross_categorized_purchases"],"0.00")
        self.assertEqual(manual_review["review_activity"],"9.00")

    def test_transaction_only_sync_never_calls_liabilities(self):
        conn=FinanceConnection.objects.create(user=self.owner,provider_item_id="synthetic-item",encrypted_access_token="opaque",metadata={"provider_products":["transactions"]})
        with patch.object(plaid,"plaid_is_configured",return_value=True),patch.object(plaid,"sync_transactions"),patch.object(plaid,"sync_liabilities") as liabilities:
            plaid.sync_connection(conn)
            liabilities.assert_not_called()
