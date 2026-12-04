"""Authenticated scheduling preferences with isolated persistence and optimistic locking."""
from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog
from personal_calendar.models import SydneySchedulingPreference
from .scheduling_preferences import default_preferences, validate_preferences


def reply(body, status=200):
    return Response(body, status=status, headers={"Cache-Control": "private, no-store"})


class SydneySchedulingPreferencesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        row = SydneySchedulingPreference.objects.filter(owner=request.user).first()
        try:
            preferences = validate_preferences(row.preferences) if row else default_preferences()
        except ValueError:
            return reply({"detail": "Stored scheduling preferences require review."}, 409)
        return reply({"preferences": preferences, "configured": row is not None,
                      "revision": row.revision if row else 0, "automation_active": False})

    def put(self, request):
        if not isinstance(request.data, dict) or set(request.data) != {"preferences", "revision"}:
            return reply({"detail": "Provide preferences and revision."}, 400)
        revision = request.data["revision"]
        if type(revision) is not int or revision < 0:
            return reply({"detail": "Invalid revision."}, 400)
        try:
            preferences = validate_preferences(request.data["preferences"])
        except ValueError as exc:
            return reply({"detail": str(exc)}, 400)
        with transaction.atomic():
            owner = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            row = SydneySchedulingPreference.objects.select_for_update().filter(owner=owner).first()
            if revision != (row.revision if row else 0):
                return reply({"detail": "Preferences changed elsewhere. Reload before saving."}, 409)
            if row is None:
                row = SydneySchedulingPreference.objects.create(owner=owner, preferences=preferences)
            else:
                row.preferences = preferences
                row.revision += 1
                row.save(update_fields=["preferences", "revision", "updated_at"])
            AuditLog.objects.create(actor=owner, action="sydney.schedule_preferences.updated",
                                    metadata={"schema_version": 1, "revision": row.revision})
        return reply({"preferences": preferences, "configured": True,
                      "revision": row.revision, "automation_active": False})
