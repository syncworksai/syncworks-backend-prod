from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from personal_calendar.models import PersonalCalendarEvent, SydneySchedulingPreference
from sync_ai.calendar_planning_preview_views import SydneyCalendarPreviewView
from sync_ai.scheduling_preferences import default_preferences


class CalendarPreviewApiTests(TestCase):
    def test_account_scope_and_no_mutation(self):
        a = get_user_model().objects.create_user(username="preview-a", email="a-preview@example.invalid")
        b = get_user_model().objects.create_user(username="preview-b", email="b-preview@example.invalid")
        now = datetime(2026, 12, 7, 14, tzinfo=timezone.utc)
        prefs = default_preferences()
        prefs["availability"]["mon"] = [{"start":480,"end":720,"mode":"focus"}]
        SydneySchedulingPreference.objects.create(owner=a, preferences=prefs)
        meta = dict(entity_type="TASK", task_status="OPEN", task_unscheduled=True,
                    fixed=False, planning_flexible=True, planning_dependencies_complete=True,
                    planning_mode="focus", planning_area="work", planning_minutes=30,
                    planning_deadline=(now+timedelta(hours=4)).isoformat(), task_priority="NORMAL")
        task = PersonalCalendarEvent.objects.create(owner=a, title="Own task", start_at=now, end_at=now+timedelta(minutes=30), metadata=meta)
        PersonalCalendarEvent.objects.create(owner=b, title="Other account private task", start_at=now, end_at=now+timedelta(hours=4), metadata=meta)
        before = list(PersonalCalendarEvent.objects.order_by("id").values())
        request = APIRequestFactory().get("/assistant/calendar-preview/")
        force_authenticate(request, user=a)
        with patch("sync_ai.calendar_planning_preview_views.timezone.now", return_value=now):
            response = SydneyCalendarPreviewView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([x["id"] for x in response.data["proposed"]], [str(task.pk)])
        self.assertEqual(response.data["proposed"][0]["start"], now)
        self.assertNotIn("Other account private task", str(response.data))
        self.assertEqual(before, list(PersonalCalendarEvent.objects.order_by("id").values()))
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_anonymous_and_missing_preferences(self):
        factory = APIRequestFactory()
        view = SydneyCalendarPreviewView.as_view()
        self.assertIn(view(factory.get("/assistant/calendar-preview/")).status_code, (401,403))
        a = get_user_model().objects.create_user(username="preview-no-prefs", email="no-preview@example.invalid")
        request = factory.get("/assistant/calendar-preview/")
        force_authenticate(request, user=a)
        self.assertEqual(view(request).status_code, 409)
