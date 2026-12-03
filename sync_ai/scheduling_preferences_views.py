"""Account-scoped sandbox preference endpoint; never grants premium access."""
from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog, CustomerSettings
from .scheduling_preferences import default_preferences, validate_preferences


KEY = "sydney_schedule_preferences_v1"


class SydneySchedulingPreferencesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        row = CustomerSettings.objects.filter(user=request.user).first()
        root = row.finance_profile or {} if row else {}
        stored = root.get(KEY)
        try:
            preferences = validate_preferences(stored) if stored is not None else default_preferences()
        except ValueError:
            return Response({"detail": "Stored scheduling preferences require review."}, status=409)
        return Response({"preferences": preferences, "configured": stored is not None,
                         "automation_active": False})

    def put(self, request):
        try:
            preferences = validate_preferences(request.data)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            row, _ = CustomerSettings.objects.select_for_update().get_or_create(user=request.user)
            root = dict(row.finance_profile or {})
            root[KEY] = preferences
            row.finance_profile = root
            row.save(update_fields=["finance_profile", "updated_at"])
            AuditLog.objects.create(actor=request.user, action="sydney.schedule_preferences.updated",
                                    metadata={"schema_version": 1})
        return Response({"preferences": preferences, "configured": True, "automation_active": False})
