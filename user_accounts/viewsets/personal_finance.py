from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import os

from django.db.models import Sum
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models.finance_payments import FinanceDebtPayment
from user_accounts.models.personal_finance import (
    FinanceAccount,
    FinanceBudget,
    FinanceConnection,
    FinanceGoal,
    FinanceIncomeSource,
    FinanceLiability,
    FinanceObligation,
    FinanceTransaction,
)
from user_accounts.serializers.personal_finance import (
    FinanceAccountSerializer,
    FinanceBudgetSerializer,
    FinanceConnectionSerializer,
    FinanceGoalSerializer,
    FinanceIncomeSourceSerializer,
    FinanceLiabilitySerializer,
    FinanceObligationSerializer,
    FinanceTransactionSerializer,
)
from user_accounts.services.finance_spending import summarize_spending
from user_accounts.services.plaid_finance import create_link_token, exchange_public_token, plaid_is_configured, sync_connection, create_reconnect_token, disconnect_connection, FinanceConnectionUnavailable


ZERO = Decimal("0")


def _monthly_equivalent(amount, cadence: str) -> Decimal:
    amount = amount or ZERO
    cadence = (cadence or "MONTHLY").upper()
    factors = {
        "WEEKLY": Decimal("4.3333"),
        "BIWEEKLY": Decimal("2.1667"),
        "SEMIMONTHLY": Decimal("2"),
        "MONTHLY": Decimal("1"),
        "BIMONTHLY": Decimal("0.5"),
        "QUARTERLY": Decimal("0.3333"),
        "ANNUAL": Decimal("0.08333"),
        "YEARLY": Decimal("0.08333"),
    }
    return (amount * factors.get(cadence, Decimal("1"))).quantize(Decimal("0.01"))


class UserScopedModelViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class FinanceAccountViewSet(UserScopedModelViewSet):
    queryset = FinanceAccount.objects.all()
    serializer_class = FinanceAccountSerializer


class FinanceLiabilityViewSet(UserScopedModelViewSet):
    queryset = FinanceLiability.objects.all()
    serializer_class = FinanceLiabilitySerializer


class FinanceObligationViewSet(UserScopedModelViewSet):
    queryset = FinanceObligation.objects.all()
    serializer_class = FinanceObligationSerializer


class FinanceTransactionViewSet(UserScopedModelViewSet):
    queryset = FinanceTransaction.objects.select_related("account").all()
    serializer_class = FinanceTransactionSerializer

    def get_queryset(self):
        qs = super().get_queryset().filter(account__user=self.request.user)
        start = self.request.query_params.get("start")
        end = self.request.query_params.get("end")
        category = self.request.query_params.get("category")
        if start:
            qs = qs.filter(date__gte=start)
        if end:
            qs = qs.filter(date__lte=end)
        if category:
            qs = qs.filter(category_primary=category)
        return qs


    def perform_update(self, serializer):
        if serializer.instance.provider_transaction_id:
            raise ValidationError({"detail": "Linked provider transaction history is read-only."})
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        if instance.provider_transaction_id:
            raise ValidationError({"detail": "Linked provider transaction history is read-only."})
        super().perform_destroy(instance)

    @action(detail=False, methods=["get"], url_path="spending-summary")
    def spending_summary(self, request):
        days = request.query_params.get("days", "30")
        if days not in {"7", "30", "90"}:
            return Response({"detail": "Choose 7, 30 or 90 days."}, status=status.HTTP_400_BAD_REQUEST)
        end = timezone.localdate()
        start = end - timedelta(days=int(days) - 1)
        # No household parameter, account ids or user ids accepted. Existing
        # imported history and manual transactions are scoped to the owner.
        rows = FinanceTransaction.objects.filter(
            user=request.user, account__user=request.user, account__is_hidden=False,
            date__gte=start, date__lte=end,
        ).select_related("account").order_by("date", "id")
        summary = summarize_spending(rows.iterator(chunk_size=500), start, end)
        summary["last_successful_sync"] = FinanceConnection.objects.filter(
            user=request.user, last_synced_at__isnull=False,
        ).order_by("-last_synced_at").values_list("last_synced_at", flat=True).first()
        summary["scope"] = "personal_recorded_history"
        summary["coverage_verified"] = False
        return Response(summary)


class FinanceIncomeSourceViewSet(UserScopedModelViewSet):
    queryset = FinanceIncomeSource.objects.all()
    serializer_class = FinanceIncomeSourceSerializer


class FinanceGoalViewSet(UserScopedModelViewSet):
    queryset = FinanceGoal.objects.all()
    serializer_class = FinanceGoalSerializer


class FinanceBudgetViewSet(UserScopedModelViewSet):
    queryset = FinanceBudget.objects.all()
    serializer_class = FinanceBudgetSerializer


class FinanceConnectionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = FinanceConnectionSerializer

    def get_queryset(self):
        return FinanceConnection.objects.filter(user=self.request.user)

    @action(detail=False, methods=["get"], url_path="plaid/status")
    def plaid_status(self, request):
        return Response({
            "configured": plaid_is_configured(request.user),
            "provider": "PLAID",
            "environment": "sandbox",
            "sandbox_only": True,
            "read_only": True,
        })

    @action(detail=False, methods=["post"], url_path="plaid/link-token")
    def plaid_link_token(self, request):
        if request.data.get("confirmed") is not True:
            return Response({"detail": "Confirm read-only sandbox consent first."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            return Response(create_link_token(request.user), status=status.HTTP_200_OK)
        except Exception:
            return Response({"detail": "Bank connection unavailable."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    @action(detail=False, methods=["post"], url_path="plaid/exchange")
    def plaid_exchange(self, request):
        public_token = request.data.get("public_token")
        if not public_token:
            return Response({"detail": "public_token is required."}, status=status.HTTP_400_BAD_REQUEST)
        consent_intent = request.data.get("consent_intent")
        if not isinstance(consent_intent, str) or not consent_intent:
            return Response({"detail": "Link consent is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            connection = exchange_public_token(request.user, public_token, consent_intent=consent_intent)
        except Exception:
            return Response({"detail": "Bank connection could not be completed. Review connection status before retrying."}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(FinanceConnectionSerializer(connection).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="sync")
    def sync(self, request, pk=None):
        connection = self.get_object()
        try:
            connection = sync_connection(connection)
        except Exception:
            return Response({"detail": "Bank sync needs attention. Previous verified records were retained."}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(FinanceConnectionSerializer(connection).data)


    @action(detail=True, methods=["post"], url_path="reconnect-token")
    def reconnect_token(self, request, pk=None):
        connection = self.get_object()
        try:
            return Response(create_reconnect_token(connection))
        except Exception:
            return Response({"detail": "Bank reconnection is unavailable."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    @action(detail=True, methods=["post"], url_path="disconnect")
    def disconnect(self, request, pk=None):
        connection = self.get_object()
        if request.data.get("confirmed") is not True:
            return Response({"detail": "Explicit confirmation is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            connection = disconnect_connection(connection)
        except Exception:
            return Response({"detail": "Bank disconnection could not be confirmed. Existing records and connection status remain unchanged."}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(FinanceConnectionSerializer(connection).data)


class FinanceDashboardViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated]

    def list(self, request):
        user = request.user
        today = timezone.localdate()
        month_start = today.replace(day=1)
        next_30 = today + timedelta(days=30)

        accounts = FinanceAccount.objects.filter(user=user, is_hidden=False)
        liabilities = FinanceLiability.objects.filter(user=user)
        obligations = FinanceObligation.objects.filter(user=user, active=True)
        income_sources = FinanceIncomeSource.objects.filter(user=user, active=True)
        tx = FinanceTransaction.objects.filter(user=user, date__gte=month_start, date__lte=today)
        manual_payments = FinanceDebtPayment.objects.filter(
            user=user,
            source=FinanceDebtPayment.Source.MANUAL,
            status=FinanceDebtPayment.Status.POSTED,
            payment_date__gte=month_start,
            payment_date__lte=today,
        )

        cash = accounts.filter(currency="USD", kind__in=[FinanceAccount.Kind.CHECKING, FinanceAccount.Kind.SAVINGS]).aggregate(v=Sum("current_balance"))["v"] or ZERO
        debt = liabilities.aggregate(v=Sum("outstanding_balance"))["v"] or ZERO

        credit_accounts = list(accounts.filter(currency="USD", kind=FinanceAccount.Kind.CREDIT_CARD))
        active_credit_accounts = [
            item for item in credit_accounts
            if str((item.metadata or {}).get("account_status", "OPEN")).upper() != "CLOSED"
            and item.credit_limit is not None
            and item.credit_limit > 0
        ]
        credit_limit = sum((item.credit_limit or ZERO for item in active_credit_accounts), ZERO)
        credit_balance = sum((max(item.current_balance or ZERO, ZERO) for item in active_credit_accounts), ZERO)
        utilization = float((credit_balance / credit_limit) * 100) if credit_limit else None

        recorded = summarize_spending(tx.filter(account__user=user, account__is_hidden=False).select_related("account").iterator(chunk_size=500), month_start, today)
        spend = Decimal(recorded["gross_categorized_purchases"])
        income = Decimal(recorded["recorded_income"])
        manual_debt_paid = manual_payments.aggregate(v=Sum("amount"))["v"] or ZERO
        estimated_interest_saved = manual_payments.aggregate(v=Sum("estimated_interest_saved_next_30_days"))["v"] or ZERO

        payment_by_liability = {
            row["liability_id"]: row["total"] or ZERO
            for row in manual_payments.values("liability_id").annotate(total=Sum("amount"))
        }
        remaining_minimums_this_month = ZERO
        for liability in liabilities:
            minimum = (liability.minimum_payment if liability.minimum_payment is not None else liability.next_payment_amount) or ZERO
            paid = payment_by_liability.get(liability.id, ZERO)
            if liability.last_payment_date and liability.last_payment_date >= month_start and liability.last_payment_amount:
                paid = max(paid, liability.last_payment_amount)
            remaining_minimums_this_month += max(ZERO, minimum - paid)

        expected_income = sum((_monthly_equivalent(item.amount, item.cadence) for item in income_sources), ZERO)
        expected_bills = sum((_monthly_equivalent(item.expected_amount or item.minimum_amount or ZERO, item.cadence) for item in obligations), ZERO)
        known_debt_minimums = sum(((item.minimum_payment if item.minimum_payment is not None else item.next_payment_amount) or ZERO for item in liabilities), ZERO)
        planned_outflow = expected_bills + known_debt_minimums
        planned_cash_flow = expected_income - planned_outflow

        due = obligations.filter(next_due_date__gte=today, next_due_date__lte=next_30)
        due_total = due.aggregate(v=Sum("expected_amount"))["v"] or ZERO
        liability_due = liabilities.filter(next_payment_date__gte=today, next_payment_date__lte=next_30)
        liability_due_total = liability_due.aggregate(v=Sum("next_payment_amount"))["v"] or ZERO
        category_rows = [{"category_primary": row["category"], "total": row["amount"]} for row in recorded["categories"][:8]]
        connections = FinanceConnection.objects.filter(user=user)
        last_synced = connections.exclude(last_synced_at=None).order_by("-last_synced_at").values_list("last_synced_at", flat=True).first()

        return Response({
            "as_of": today,
            "last_synced_at": last_synced,
            "connections": FinanceConnectionSerializer(connections, many=True).data,
            "net_position": {"cash": cash, "debt": debt, "estimated_net_cash_less_debt": cash - debt},
            "credit": {
                "balance": credit_balance,
                "limit": credit_limit,
                "utilization_percent": round(utilization, 1) if utilization is not None else None,
                "active_revolving_accounts": len(active_credit_accounts),
            },
            "this_month": {
                "income": income,
                "spending": spend,
                "cash_flow": income - spend,
                "recorded_spending_only": True,
                "coverage_verified": False,
                "categorized_refunds": recorded["categorized_refunds"],
                "excluded_pending_count": recorded["excluded_pending_count"],
                "review_activity": recorded["review_activity"],
                "manual_debt_payments": manual_debt_paid,
                "estimated_interest_saved_next_30_days": estimated_interest_saved,
                "remaining_debt_minimums": remaining_minimums_this_month,
            },
            "planned_month": {
                "expected_income": expected_income,
                "expected_bills": expected_bills,
                "known_debt_minimums": known_debt_minimums,
                "expected_outflow": planned_outflow,
                "expected_cash_flow": planned_cash_flow,
            },
            "next_30_days": {
                "bills_due": due_total,
                "debt_payments_due": liability_due_total,
                "total_due": due_total + liability_due_total,
                "obligations": FinanceObligationSerializer(due.order_by("next_due_date"), many=True).data,
                "liabilities": FinanceLiabilitySerializer(liability_due.order_by("next_payment_date"), many=True).data,
            },
            "spending_by_category": list(category_rows),
            "accounts": FinanceAccountSerializer(accounts, many=True).data,
            "liabilities": FinanceLiabilitySerializer(liabilities, many=True).data,
            "obligations": FinanceObligationSerializer(obligations, many=True).data,
            "income_sources": FinanceIncomeSourceSerializer(income_sources, many=True).data,
            "goals": FinanceGoalSerializer(FinanceGoal.objects.filter(user=user, active=True), many=True).data,
            "budgets": FinanceBudgetSerializer(FinanceBudget.objects.filter(user=user, active=True), many=True).data,
        })
