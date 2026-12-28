from rest_framework import serializers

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


class FinanceConnectionSerializer(serializers.ModelSerializer):
    last_error = serializers.SerializerMethodField()

    def get_last_error(self, obj):
        return "Bank connection needs attention." if obj.status == FinanceConnection.Status.NEEDS_ATTENTION else ""

    class Meta:
        model = FinanceConnection
        fields = ["id", "provider", "institution_name", "institution_id", "status", "last_synced_at", "last_error", "created_at", "updated_at"]
        read_only_fields = fields


class FinanceAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceAccount
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceLiabilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceLiability
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceObligationSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceObligation
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceTransaction
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceIncomeSourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceIncomeSource
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceGoalSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceGoal
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinanceBudget
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]
