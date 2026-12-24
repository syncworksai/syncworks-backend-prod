from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

URL = "/api/v1/sync-ai/assist/pilot/daily/"

class DailyAssistantTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.pilot = U.objects.create_user(username="daily-pilot", email="jacoblord7@outlook.com", password="unit-test-password", email_verified=True)
        self.enterContext(self.settings(FREELANCE_PILOT_USER_ID=str(self.pilot.pk)))
        self.client = APIClient()
        self.client.force_authenticate(self.pilot)

    def test_daily_and_status(self):
        first = self.client.get(URL)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["connections"]["outlook_in_syncworks"], "not_connected")
        self.assertFalse(first.data["can_send"])
        created = self.client.post(URL, {"title": "Review property email", "priority": "HIGH", "category": "PROPERTY"}, format="json")
        self.assertEqual(created.status_code, 201)
        task = created.data["items"][0]
        self.assertEqual(task["status"], "OPEN")
        done = self.client.post(URL+"item/", {"id": task["id"], "status": "DONE"}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.data["summary"]["done"], 1)
        missing = self.client.post(URL+"item/", {"id": "manual:missing", "status": "DONE"}, format="json")
        self.assertEqual(missing.status_code, 404)


class RecurringWorkoutTaskTests(TestCase):
    def test_daily_identity_duplicate_archive_and_owner_scope(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
        from sync_ai.assist_chief_views import reconcile_sydney_daily_tasks
        U = get_user_model()
        user = U.objects.create_user(username="recurring-owner", email="recurring-owner@example.com")
        other = U.objects.create_user(username="recurring-other", email="recurring-other@example.com")
        today = datetime(2026, 12, 6, 15, tzinfo=timezone.utc)
        def generated(owner, day, status="OPEN"):
            return PersonalCalendarEvent.objects.create(
                owner=owner, title="Set today's workout plan", start_at=today,
                source="SYNC", created_by_sync=True, metadata={
                    "entity_type":"TASK", "task_status":status, "origin":"SYDNEY",
                    "sydney_action_key":"health:plan:"+day, "action_url":"/customer/health",
                    "due_date":day, "task_unscheduled":True,
                })
        stale = generated(user, "2026-12-04")
        current = generated(user, "2026-12-06")
        history = generated(user, "2026-12-03", "DONE")
        foreign = generated(other, "2026-12-05")
        manual = PersonalCalendarEvent.objects.create(owner=user, title=current.title, start_at=today,
            metadata={"entity_type":"TASK","task_status":"OPEN"})
        with patch("sync_ai.assistant_daily_state._finance_state", return_value={}), \
             patch("sync_ai.assistant_daily_state._health_state", return_value={}), \
             patch("sync_ai.assist_chief_views.timezone.now", return_value=today):
            first = reconcile_sydney_daily_tasks(user)
            second = reconcile_sydney_daily_tasks(user)
            self.assertEqual(first["created"], 0)
            self.assertEqual(second["created"], 0)
            current.refresh_from_db()
            stale.refresh_from_db()
            history.refresh_from_db()
            foreign.refresh_from_db()
            manual.refresh_from_db()
            self.assertEqual(current.metadata["sydney_action_key"], "health:plan:recurring")
            self.assertEqual(stale.metadata["task_status"], "ARCHIVED")
            self.assertEqual(stale.metadata["superseded_by_task_id"], current.pk)
            self.assertEqual(history.metadata["task_status"], "DONE")
            self.assertEqual(foreign.metadata["task_status"], "OPEN")
            self.assertEqual(manual.metadata["task_status"], "OPEN")
            self.assertTrue(PersonalCalendarEventAudit.objects.filter(event=stale).exists())
            reconcile_sydney_daily_tasks(user, [current.pk])
            reconcile_sydney_daily_tasks(user)
            current.refresh_from_db()
            self.assertEqual(current.metadata["task_status"], "DONE")
        tomorrow = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
        with patch("sync_ai.assistant_daily_state._finance_state", return_value={}), \
             patch("sync_ai.assistant_daily_state._health_state", return_value={}), \
             patch("sync_ai.assist_chief_views.timezone.now", return_value=tomorrow):
            self.assertEqual(reconcile_sydney_daily_tasks(user)["created"], 0)
            current.refresh_from_db()
            self.assertEqual(current.metadata["task_status"], "OPEN")
            self.assertEqual(current.metadata["due_date"], "2026-12-07")
            self.assertTrue(PersonalCalendarEventAudit.objects.filter(event=current, changes__previous_status="DONE").exists())
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=user).count(), 4)
