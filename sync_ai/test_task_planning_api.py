from datetime import datetime, timedelta, timezone
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from personal_calendar.models import PersonalCalendarEvent, SydneySchedulingPreference
from sync_ai.scheduling_preferences import default_preferences
from sync_ai.task_planning_views import SydneyTaskPlanningView


class TaskPlanningApiTests(TestCase):
    def setUp(self):
        self.a = get_user_model().objects.create_user(username="task-plan-a", email="task-a@example.invalid")
        self.b = get_user_model().objects.create_user(username="task-plan-b", email="task-b@example.invalid")
        SydneySchedulingPreference.objects.create(owner=self.a, preferences=default_preferences())
        now = datetime(2026, 12, 7, 14, tzinfo=timezone.utc)
        self.task = PersonalCalendarEvent.objects.create(owner=self.a, title="Test task",
            start_at=now, end_at=now+timedelta(minutes=30),
            metadata={"entity_type":"TASK","task_status":"OPEN","task_unscheduled":True,"fixed":False,"project_id":42})
        self.data = {"updated_at": self.task.updated_at.isoformat(),
                     "plan":{"area":"work","minutes":45,"deadline":(now+timedelta(hours=3)).isoformat(),
                             "priority":"HIGH","mode":"focus","flexible":True,"dependencies_complete":True}}

    def call(self, user, data=None):
        request = APIRequestFactory().put("/task/planning/", self.data if data is None else data, format="json")
        if user is not None:
            force_authenticate(request,user=user)
        return SydneyTaskPlanningView.as_view()(request, task_id=self.task.pk)

    def test_scoped_save_preserves_task_and_rejects_stale(self):
        self.assertIn(self.call(None).status_code,(401,403))
        self.assertEqual(self.call(self.b).status_code,404)
        self.assertEqual(self.call(self.a).status_code,200)
        start,end=self.task.start_at,self.task.end_at
        self.task.refresh_from_db()
        self.assertEqual((self.task.start_at,self.task.end_at),(start,end))
        self.assertEqual(self.task.metadata["project_id"],42)
        self.assertEqual(self.task.metadata["planning_minutes"],45)
        self.assertEqual(self.call(self.a).status_code,409)
        self.assertEqual(self.task.audit_entries.count(),1)

    def test_invalid_or_fixed_task_denied(self):
        bad={**self.data,"plan":{**self.data["plan"],"minutes":True}}
        self.assertEqual(self.call(self.a,bad).status_code,400)
        self.task.metadata["fixed"]=True
        self.task.save(update_fields=["metadata","updated_at"])
        self.assertEqual(self.call(self.a).status_code,409)
