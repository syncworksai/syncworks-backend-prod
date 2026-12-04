"""Read/write only explicitly selected personal task planning fields."""
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit, SydneySchedulingPreference
from .scheduling_preferences_views import reply
from .scheduling_preferences import validate_preferences
from .task_planning_preferences import validate_task_plan


class SydneyTaskPlanningView(APIView):
    permission_classes = [IsAuthenticated]

    def put(self, request, task_id):
        if not isinstance(request.data, dict) or set(request.data) != {"plan", "updated_at"}:
            return reply({"detail": "Provide plan and last observed update timestamp."}, 400)
        with transaction.atomic():
            row = PersonalCalendarEvent.objects.select_for_update().filter(
                pk=task_id, owner=request.user, status=PersonalCalendarEvent.Status.ACTIVE,
                source=PersonalCalendarEvent.Source.MANUAL, external_event_id="",
                external_calendar_id="", recurrence_rule="", created_by_sync=False
            ).first()
            if row is None:
                return reply({"detail": "Task not found."}, 404)
            meta = row.metadata if isinstance(row.metadata, dict) else {}
            if (meta.get("entity_type") != "TASK" or meta.get("task_status") != "OPEN"
                    or meta.get("task_unscheduled") is not True or meta.get("fixed") is not False):
                return reply({"detail": "Only open unscheduled personal tasks can be configured."}, 409)
            if request.data["updated_at"] != row.updated_at.isoformat():
                # DRF ISO serialization commonly emits Z instead of +00:00.
                from django.utils.dateparse import parse_datetime
                try:
                    value = parse_datetime(request.data["updated_at"]) if isinstance(request.data["updated_at"], str) else None
                except (ValueError, TypeError, OverflowError):
                    value = None
                if value != row.updated_at:
                    return reply({"detail": "Task changed. Reload before saving."}, 409)
            pref = SydneySchedulingPreference.objects.filter(owner=request.user).first()
            if pref is None:
                return reply({"detail": "Save Sydney scheduling preferences first."}, 409)
            try:
                weights = validate_preferences(pref.preferences)["weights"]
                changes = validate_task_plan(request.data["plan"], weights)
            except ValueError as exc:
                return reply({"detail": str(exc)}, 400)
            row.metadata = {**meta, **changes}
            row.save(update_fields=["metadata", "updated_at"])
            PersonalCalendarEventAudit.objects.create(event=row, actor=request.user,
                action=PersonalCalendarEventAudit.Action.UPDATED,
                changes={"fields": sorted(changes), "operation": "sydney_task_planning"})
        return reply({"id": row.pk, "metadata": row.metadata, "updated_at": row.updated_at.isoformat(),
                      "calendar_changed": False, "automation_active": False})
