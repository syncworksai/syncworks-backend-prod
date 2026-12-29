from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from user_accounts.models import User
from user_accounts.models.personal_finance import (
    FinanceAccount,
    FinanceBudget,
    FinanceConnection,
    FinanceLiability,
    FinanceObligation,
    FinanceTransaction,
)
from user_accounts.services.finance_intelligence import infer_recurring_obligations


class PersonalFinanceFoundationTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="finance-test", email="finance-test@example.com", password="test-password-123")
        self.client.force_authenticate(self.user)

    def test_dashboard_combines_connected_and_manual_finance_records(self):
        checking = FinanceAccount.objects.create(user=self.user, name="Checking", kind=FinanceAccount.Kind.CHECKING, current_balance=Decimal("2500.00"), is_manual=False)
        card = FinanceAccount.objects.create(user=self.user, name="Visa", kind=FinanceAccount.Kind.CREDIT_CARD, current_balance=Decimal("1000.00"), credit_limit=Decimal("5000.00"), is_manual=False)
        FinanceLiability.objects.create(user=self.user, account=card, name="Visa", kind=FinanceLiability.Kind.CREDIT_CARD, outstanding_balance=Decimal("1000.00"), minimum_payment=Decimal("55.00"))
        FinanceObligation.objects.create(user=self.user, linked_account=checking, name="Power", category=FinanceObligation.Category.UTILITIES, expected_amount=Decimal("180.00"), is_manual=True)
        response = self.client.get("/api/v1/personal-finance/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Decimal(response.data["net_position"]["cash"]), Decimal("2500.00"))
        self.assertEqual(Decimal(response.data["net_position"]["debt"]), Decimal("1000.00"))
        self.assertEqual(response.data["credit"]["utilization_percent"], 20.0)

    def test_user_cannot_see_another_users_accounts(self):
        other = User.objects.create_user(username="other-finance", email="other-finance@example.com", password="test-password-123")
        FinanceAccount.objects.create(user=other, name="Private", kind=FinanceAccount.Kind.CHECKING)
        response = self.client.get("/api/v1/personal-finance/accounts/")
        self.assertEqual(response.status_code, 200)
        payload = response.data
        accounts = payload.get("results", []) if isinstance(payload, dict) else payload
        self.assertEqual(len(accounts), 0)

    def test_recurring_transactions_create_inferred_obligation(self):
        account = FinanceAccount.objects.create(user=self.user, name="Checking", kind=FinanceAccount.Kind.CHECKING, current_balance=Decimal("1500.00"))
        today = timezone.localdate()
        for index, days_ago in enumerate((60, 30, 0), start=1):
            FinanceTransaction.objects.create(user=self.user, account=account, provider_transaction_id=f"netflix-{index}", merchant_name="Netflix", description="Netflix subscription", amount=Decimal("19.99"), date=today - timedelta(days=days_ago), category_primary="ENTERTAINMENT")
        result = infer_recurring_obligations(self.user)
        self.assertEqual(result["created"], 1)
        obligation = FinanceObligation.objects.get(user=self.user, provider_stream_id__startswith="SYNC-INFERRED:")
        self.assertEqual(obligation.cadence, "MONTHLY")
        self.assertEqual(obligation.expected_amount, Decimal("19.99"))
        self.assertFalse(obligation.is_manual)

    def test_finance_decision_engine_returns_safe_spend_budgets_and_debt_order(self):
        checking = FinanceAccount.objects.create(user=self.user, name="Checking", kind=FinanceAccount.Kind.CHECKING, current_balance=Decimal("3000.00"))
        today = timezone.localdate()
        FinanceObligation.objects.create(user=self.user, linked_account=checking, name="Rent", category=FinanceObligation.Category.HOUSING, expected_amount=Decimal("1200.00"), next_due_date=today + timedelta(days=5))
        FinanceBudget.objects.create(user=self.user, name="Dining", category="FOOD_AND_DRINK", monthly_limit=Decimal("400.00"))
        FinanceTransaction.objects.create(user=self.user, account=checking, provider_transaction_id="food-1", merchant_name="Restaurant", amount=Decimal("125.00"), date=today, category_primary="FOOD_AND_DRINK")
        FinanceLiability.objects.create(user=self.user, name="Card A", kind=FinanceLiability.Kind.CREDIT_CARD, outstanding_balance=Decimal("2000.00"), apr=Decimal("24.99"), minimum_payment=Decimal("60.00"))
        FinanceLiability.objects.create(user=self.user, name="Card B", kind=FinanceLiability.Kind.CREDIT_CARD, outstanding_balance=Decimal("500.00"), apr=Decimal("12.00"), minimum_payment=Decimal("30.00"))

        response = self.client.get("/api/v1/personal-finance/automation/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Decimal(response.data["summary"]["safe_to_spend_now"]), Decimal("1800.00"))
        self.assertEqual(Decimal(response.data["budgets"][0]["remaining"]), Decimal("275.00"))
        self.assertEqual(response.data["debt_strategy"]["avalanche"][0]["name"], "Card A")
        self.assertEqual(response.data["debt_strategy"]["snowball"][0]["name"], "Card B")
        self.assertIn("actions", response.data)

    def test_plan_1_uses_small_high_interest_quick_win_then_avalanche(self):
        card_small = FinanceAccount.objects.create(
            user=self.user,
            name="Small High APR",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            current_balance=Decimal("360.00"),
            credit_limit=Decimal("3600.00"),
            is_manual=True,
        )
        FinanceLiability.objects.create(
            user=self.user,
            account=card_small,
            name="Small High APR",
            kind=FinanceLiability.Kind.CREDIT_CARD,
            outstanding_balance=Decimal("360.00"),
            apr=Decimal("29.74"),
            minimum_payment=Decimal("35.00"),
            is_manual=True,
        )
        card_large = FinanceAccount.objects.create(
            user=self.user,
            name="Large High APR",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            current_balance=Decimal("7800.00"),
            credit_limit=Decimal("10000.00"),
            is_manual=True,
        )
        FinanceLiability.objects.create(
            user=self.user,
            account=card_large,
            name="Large High APR",
            kind=FinanceLiability.Kind.CREDIT_CARD,
            outstanding_balance=Decimal("7800.00"),
            apr=Decimal("28.49"),
            minimum_payment=Decimal("240.00"),
            is_manual=True,
        )
        FinanceLiability.objects.create(
            user=self.user,
            name="Cash Flow Unlock",
            kind=FinanceLiability.Kind.PERSONAL_LOAN,
            outstanding_balance=Decimal("1103.69"),
            apr=Decimal("10.00"),
            minimum_payment=Decimal("538.00"),
            is_manual=True,
        )

        response = self.client.get("/api/v1/personal-finance/automation/?extra_monthly=500")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["plan_1"]["first_target"]["name"], "Small High APR")
        self.assertEqual(Decimal(str(response.data["plan_1"]["extra_monthly"])), Decimal("500"))
        self.assertEqual(Decimal(str(response.data["plan_1"]["known_minimum_payments"])), Decimal("813.00"))
        self.assertEqual(response.data["plan_1"]["priority"][1]["name"], "Cash Flow Unlock")
        self.assertEqual(response.data["plan_1"]["priority"][2]["name"], "Large High APR")

    def test_plan_1_preserves_disputed_closed_collection_balances_and_withholds_unverified_target(self):
        def debt(name, balance, apr=None, minimum=Decimal("25"), metadata=None, account=None):
            return FinanceLiability.objects.create(
                user=self.user, name=name, kind=FinanceLiability.Kind.CREDIT_CARD,
                account=account, outstanding_balance=balance, apr=apr,
                minimum_payment=minimum, metadata=metadata or {}, is_manual=True,
            )
        closed_account = FinanceAccount.objects.create(
            user=self.user, name="Closed fixture", kind=FinanceAccount.Kind.CREDIT_CARD,
            metadata={"account_status": "CLOSED"}, is_manual=True,
        )
        closed = debt("Closed fixture", Decimal("900"), Decimal("29"), account=closed_account)
        disputed = debt("Card (disputed)", Decimal("700"), Decimal("35"))
        collection = debt("Collection fixture", Decimal("600"), Decimal("19"), metadata={"account_status": "COLLECTION"})
        unknown_apr = debt("Unverified APR", Decimal("500"), None)
        unknown_minimum = debt("Unverified minimum", Decimal("400"), Decimal("30"), minimum=None)
        unknown_balance = debt("Unverified balance", None, Decimal("20"))
        known = debt("Documented card", Decimal("1000"), Decimal("23"))
        response = self.client.get("/api/v1/personal-finance/automation/?extra_monthly=100")
        self.assertEqual(response.status_code, 200)
        plan = response.data["plan_1"]
        self.assertEqual(Decimal(str(plan["total_debt"])), Decimal("4100"))
        self.assertTrue(plan["comparison_incomplete"])
        self.assertIsNone(plan["first_target"])
        self.assertIsNone(plan["target_monthly_payment"])
        self.assertEqual({row["id"] for row in plan["priority"]}, {known.id})
        self.assertEqual({row["id"] for row in plan["review_only"]},
                         {closed.id, disputed.id, collection.id, unknown_apr.id, unknown_minimum.id, unknown_balance.id})
        self.assertEqual({row["id"] for row in plan["missing_data"]},
                         {unknown_apr.id, unknown_minimum.id, unknown_balance.id, known.id})
        self.assertEqual([row["id"] for row in response.data["debt_strategy"]["avalanche"]], [known.id])
        self.assertNotIn("EXTRA_DEBT_PAYMENT", [row["code"] for row in response.data["actions"]])
        self.assertNotIn("REVIEW_DEBT_PLAN", [row["code"] for row in response.data["actions"]])

    def test_plan_1_excludes_review_only_accounts_even_with_complete_open_rates(self):
        for name, metadata, apr in (
            ("Closed fixture", {"account_status": "CLOSED"}, Decimal("30")),
            ("Disputed fixture", {"disputed": True}, Decimal("35")),
            ("Review open", {"account_status": "OPEN"}, Decimal("22")),
        ):
            FinanceLiability.objects.create(user=self.user, name=name, outstanding_balance=Decimal("1200"),
                                           apr=apr, minimum_payment=Decimal("50"), metadata=metadata)
        response = self.client.get("/api/v1/personal-finance/automation/")
        self.assertEqual(response.status_code, 200)
        plan = response.data["plan_1"]
        self.assertEqual([row["name"] for row in plan["priority"]], ["Review open"])
        self.assertEqual(plan["first_target"]["name"], "Review open")
        self.assertEqual({row["name"] for row in plan["review_only"]}, {"Closed fixture", "Disputed fixture"})
        self.assertEqual(Decimal(str(plan["total_debt"])), Decimal("3600"))

    def test_manual_card_endpoint_creates_account_and_liability_together(self):
        response = self.client.post(
            "/api/v1/personal-finance/automation/manual-card/",
            {
                "name": "Promo Card",
                "balance": "11434.98",
                "credit_limit": "12000.00",
                "minimum_payment": "64.00",
                "next_payment_date": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "apr": "0",
                "promo_apr": "0",
                "promo_apr_end_date": (timezone.localdate() + timedelta(days=365)).isoformat(),
                "account_status": "OPEN",
                "paid_this_cycle": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        account = FinanceAccount.objects.get(user=self.user, name="Promo Card")
        liability = FinanceLiability.objects.get(user=self.user, name="Promo Card")
        self.assertEqual(liability.account_id, account.id)
        self.assertEqual(account.credit_limit, Decimal("12000.00"))
        self.assertEqual(liability.metadata["account_status"], "OPEN")
        self.assertTrue(liability.metadata["paid_this_cycle"])
        self.assertIn("promo_apr_end_date", liability.metadata)

        updated = self.client.post(
            "/api/v1/personal-finance/automation/manual-card/",
            {
                "name": "Promo Card",
                "balance": "11000.00",
                "credit_limit": "12000.00",
                "minimum_payment": "80.00",
                "apr": "0",
                "account_status": "OPEN",
            },
            format="json",
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(FinanceAccount.objects.filter(user=self.user, name="Promo Card").count(), 1)
        self.assertEqual(FinanceLiability.objects.filter(user=self.user, name="Promo Card").count(), 1)
        liability.refresh_from_db()
        self.assertEqual(liability.outstanding_balance, Decimal("11000.00"))
        self.assertEqual(liability.minimum_payment, Decimal("80.00"))

    def test_link_connected_account_merges_into_existing_manual_record(self):
        manual = FinanceAccount.objects.create(
            user=self.user,
            name="Discover",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            current_balance=Decimal("1000.00"),
            credit_limit=Decimal("1500.00"),
            is_manual=True,
        )
        manual_liability = FinanceLiability.objects.create(
            user=self.user,
            account=manual,
            name="Discover",
            kind=FinanceLiability.Kind.CREDIT_CARD,
            outstanding_balance=Decimal("1000.00"),
            minimum_payment=Decimal("40.00"),
            apr=Decimal("24.99"),
            is_manual=True,
            metadata={"promo_apr_end_date": "2027-01-01"},
        )
        connection = FinanceConnection.objects.create(
            user=self.user,
            provider=FinanceConnection.Provider.PLAID,
            provider_item_id="item-test",
            institution_name="Discover",
        )
        connected = FinanceAccount.objects.create(
            user=self.user,
            connection=connection,
            provider_account_id="provider-discover",
            name="Discover it",
            official_name="Discover it Card",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            mask="1234",
            current_balance=Decimal("900.00"),
            credit_limit=Decimal("2000.00"),
            is_manual=False,
        )
        FinanceLiability.objects.create(
            user=self.user,
            account=connected,
            name="Discover it",
            kind=FinanceLiability.Kind.CREDIT_CARD,
            outstanding_balance=Decimal("900.00"),
            minimum_payment=Decimal("32.00"),
            apr=Decimal("26.49"),
            is_manual=False,
            metadata={"provider": "plaid"},
        )
        FinanceTransaction.objects.create(
            user=self.user,
            account=connected,
            provider_transaction_id="tx-link-test",
            merchant_name="Store",
            amount=Decimal("10.00"),
            date=timezone.localdate(),
        )

        response = self.client.post(
            "/api/v1/personal-finance/automation/link-connected-account/",
            {"manual_account_id": manual.id, "connected_account_id": connected.id},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        manual.refresh_from_db()
        manual_liability.refresh_from_db()
        self.assertFalse(manual.is_manual)
        self.assertEqual(manual.provider_account_id, "provider-discover")
        self.assertEqual(manual.current_balance, Decimal("900.00"))
        self.assertEqual(manual.credit_limit, Decimal("2000.00"))
        self.assertEqual(manual_liability.outstanding_balance, Decimal("900.00"))
        self.assertEqual(manual_liability.minimum_payment, Decimal("32.00"))
        self.assertEqual(manual_liability.apr, Decimal("26.49"))
        self.assertEqual(manual_liability.metadata["promo_apr_end_date"], "2027-01-01")
        self.assertFalse(FinanceAccount.objects.filter(id=connected.id).exists())
        self.assertEqual(FinanceTransaction.objects.get(provider_transaction_id="tx-link-test").account_id, manual.id)

    def test_account_match_candidates_are_user_scoped(self):
        FinanceAccount.objects.create(
            user=self.user,
            name="Manual Card",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            is_manual=True,
        )
        connection = FinanceConnection.objects.create(
            user=self.user,
            provider=FinanceConnection.Provider.PLAID,
            provider_item_id="match-item",
        )
        FinanceAccount.objects.create(
            user=self.user,
            connection=connection,
            provider_account_id="connected-card",
            name="Connected Card",
            kind=FinanceAccount.Kind.CREDIT_CARD,
            is_manual=False,
        )
        response = self.client.get("/api/v1/personal-finance/automation/account-match-candidates/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["manual"]), 1)
        self.assertEqual(len(response.data["connected"]), 1)

    def test_budget_api_is_user_scoped(self):
        FinanceBudget.objects.create(user=self.user, name="Dining", category="FOOD_AND_DRINK", monthly_limit=Decimal("500.00"))
        other = User.objects.create_user(username="budget-other", email="budget-other@example.com", password="test-password-123")
        FinanceBudget.objects.create(user=other, name="Private", category="PRIVATE", monthly_limit=Decimal("999.00"))
        response = self.client.get("/api/v1/personal-finance/budgets/")
        self.assertEqual(response.status_code, 200)
        payload = response.data
        budgets = payload.get("results", []) if isinstance(payload, dict) else payload
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0]["name"], "Dining")

    def test_connection_scope_and_safe_status_do_not_expose_provider_secrets(self):
        other = User.objects.create_user(username="private-link", password="test-password-123")
        hidden = FinanceConnection.objects.create(user=other, provider_item_id="private-item", encrypted_access_token="secret", cursor="private-cursor")
        owned = FinanceConnection.objects.create(user=self.user, provider_item_id="owned-item", encrypted_access_token="secret", cursor="owned-cursor", status=FinanceConnection.Status.NEEDS_ATTENTION, last_error="unredacted provider payload")
        prefix = "/api/v1/personal-finance/connections/"
        response = self.client.get(prefix + str(owned.pk) + "/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["last_error"], "Bank connection needs attention.")
        for field in ["encrypted_access_token", "provider_item_id", "cursor", "metadata"]:
            self.assertNotIn(field, response.data)
        from unittest.mock import patch
        with patch("user_accounts.services.plaid_finance.plaid_post") as provider:
            for action in ["sync", "reconnect-token", "disconnect"]:
                self.assertEqual(self.client.post(prefix + str(hidden.pk) + "/" + action + "/", {"confirmed": True}, format="json").status_code, 404)
            provider.assert_not_called()

    def test_failed_sync_rolls_back_partial_snapshot_but_retains_attention_receipt(self):
        from unittest.mock import patch
        connection = FinanceConnection.objects.create(user=self.user, provider_item_id="synthetic-item", encrypted_access_token="opaque", cursor="previous")
        def import_partial(row):
            FinanceAccount.objects.create(user=self.user, connection=row, name="Partial")
            row.cursor = "uncommitted"
            row.save(update_fields=["cursor"])
        with patch("user_accounts.services.plaid_finance.plaid_is_configured", return_value=True), patch("user_accounts.services.plaid_finance.sync_transactions", side_effect=import_partial), patch("user_accounts.services.plaid_finance.sync_liabilities", side_effect=RuntimeError("secret provider payload")):
            response = self.client.post(f"/api/v1/personal-finance/connections/{connection.pk}/sync/", {}, format="json")
        self.assertEqual(response.status_code, 502)
        connection.refresh_from_db()
        self.assertEqual(connection.status, FinanceConnection.Status.NEEDS_ATTENTION)
        self.assertEqual(connection.cursor, "previous")
        self.assertFalse(FinanceAccount.objects.filter(user=self.user, name="Partial").exists())
        self.assertNotIn("secret", connection.last_error)

    def test_update_token_and_disconnect_require_owner_and_confirmation_preserve_history(self):
        from unittest.mock import patch
        from user_accounts.services.plaid_finance import encrypt_token
        connection = FinanceConnection.objects.create(user=self.user, provider_item_id="synthetic-item", encrypted_access_token=encrypt_token("synthetic-access"))
        snapshot = FinanceAccount.objects.create(user=self.user, connection=connection, name="Existing history")
        prefix=f"/api/v1/personal-finance/connections/{connection.pk}/"
        with patch("user_accounts.services.plaid_finance.plaid_is_configured", return_value=True), patch("user_accounts.services.plaid_finance.plaid_post") as provider:
            provider.return_value={"link_token":"synthetic-link"}
            self.assertEqual(self.client.post(prefix+"reconnect-token/", {}, format="json").status_code, 200)
            args=provider.call_args.args
            self.assertEqual(args[0], "/link/token/create")
            self.assertEqual(args[1]["access_token"], "synthetic-access")
            self.assertNotIn("products", args[1])
            provider.reset_mock()
            self.assertEqual(self.client.post(prefix+"disconnect/", {}, format="json").status_code, 400)
            provider.assert_not_called()
            provider.return_value={"removed":False}
            self.assertEqual(self.client.post(prefix+"disconnect/", {"confirmed":True}, format="json").status_code, 502)
            connection.refresh_from_db()
            self.assertEqual(connection.status, FinanceConnection.Status.ACTIVE)
            provider.return_value={"removed":True}
            self.assertEqual(self.client.post(prefix+"disconnect/", {"confirmed":True}, format="json").status_code, 200)
            connection.refresh_from_db()
            self.assertEqual(connection.status, FinanceConnection.Status.DISCONNECTED)
            self.assertEqual(connection.encrypted_access_token,"")
            self.assertTrue(FinanceAccount.objects.filter(pk=snapshot.pk).exists())
            provider.reset_mock()
            self.assertEqual(self.client.post(prefix+"sync/", {}, format="json").status_code, 502)
            self.assertEqual(self.client.post(prefix+"disconnect/", {"confirmed":True}, format="json").status_code, 200)
            provider.assert_not_called()

    def test_manual_finance_relationships_reject_other_owner_ids(self):
        other = User.objects.create_user(username="foreign-finance", password="test-password-123")
        connection = FinanceConnection.objects.create(user=other, provider_item_id="foreign")
        account = FinanceAccount.objects.create(user=other, name="Private account", kind=FinanceAccount.Kind.CHECKING)
        own = FinanceAccount.objects.create(user=self.user, name="Own account", kind=FinanceAccount.Kind.CHECKING)
        base="/api/v1/personal-finance/"
        attempts=[
            ("accounts", {"name":"Foreign link","kind":"CHECKING","connection":connection.pk}),
            ("liabilities", {"name":"Foreign debt","kind":"PERSONAL_LOAN","account":account.pk}),
            ("obligations", {"name":"Foreign bill","category":"UTILITIES","linked_account":account.pk}),
            ("transactions", {"account":account.pk,"amount":"10.00","date":"2026-12-01"}),
        ]
        for route, payload in attempts:
            self.assertEqual(self.client.post(base+route+"/", payload, format="json").status_code, 400, route)
        self.assertEqual(self.client.patch(base+f"accounts/{own.pk}/", {"connection":connection.pk}, format="json").status_code, 400)
        own.refresh_from_db()
        self.assertIsNone(own.connection)
        response=self.client.post(base+"accounts/",{"name":"Manual","kind":"CHECKING","provider_account_id":"forged-provider-id"},format="json")
        self.assertEqual(response.status_code,201)
        self.assertEqual(response.data["provider_account_id"],"")
