"""Read-only scheduling preview; no paid AI or calendar mutation."""
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from personal_calendar.models import PersonalCalendarEvent, SydneySchedulingPreference
from .scheduling_preferences_views import reply
from .calendar_planning_preview import build_preview, MAX_RECORDS


class SydneyCalendarPreviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        preference = SydneySchedulingPreference.objects.filter(owner=request.user).first()
        if preference is None:
            return reply({"detail": "Save scheduling preferences before previewing."}, 409)
        rows = list(PersonalCalendarEvent.objects.filter(
            owner=request.user, status=PersonalCalendarEvent.Status.ACTIVE
        ).order_by("id")[:MAX_RECORDS + 1])
        try:
            result = build_preview(preference.preferences, rows, timezone.now())
        except (ValueError, TypeError, OverflowError):
            return reply({"detail": "Scheduling inputs require review."}, 409)
        return reply(result)
