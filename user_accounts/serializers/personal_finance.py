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


class OwnerScopedFinanceSerializer(serializers.ModelSerializer):
    owner_relations = ()

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        user = getattr(request, "user", None)
        for name in self.owner_relations:
            field = fields.get(name)
            if field is not None and field.queryset is not None:
                field.queryset = field.queryset.filter(user=user) if getattr(user, "is_authenticated", False) else field.queryset.none()
        return fields


class FinanceAccountSerializer(OwnerScopedFinanceSerializer):
    owner_relations = ("connection",)
    class Meta:
        model = FinanceAccount
        fields = "__all__"
        read_only_fields = ["user", "provider_account_id", "created_at", "updated_at"]


class FinanceLiabilitySerializer(OwnerScopedFinanceSerializer):
    owner_relations = ("account",)
    class Meta:
        model = FinanceLiability
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceObligationSerializer(OwnerScopedFinanceSerializer):
    owner_relations = ("linked_account",)
    class Meta:
        model = FinanceObligation
        fields = "__all__"
        read_only_fields = ["user", "created_at", "updated_at"]


class FinanceTransactionSerializer(OwnerScopedFinanceSerializer):
    owner_relations = ("account",)
    class Meta:
        model = FinanceTransaction
        fields = "__all__"
        read_only_fields = ["user", "provider_transaction_id", "created_at", "updated_at"]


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
