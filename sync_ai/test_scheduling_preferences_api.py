from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate
from personal_calendar.models import SydneySchedulingPreference
from user_accounts.models import AuditLog
from sync_ai.scheduling_preferences import default_preferences
from sync_ai.scheduling_preferences_views import SydneySchedulingPreferencesView


class SchedulingPreferencesApiTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = SydneySchedulingPreferencesView.as_view()
        self.a = get_user_model().objects.create_user(username="sydney-test-a", email="a@example.invalid")
        self.b = get_user_model().objects.create_user(username="sydney-test-b", email="b@example.invalid")

    def call(self, user, method="get", data=None):
        request = getattr(self.factory, method)("/assistant/scheduling-preferences/", data=data, format="json")
        if user is not None:
            force_authenticate(request, user=user)
        return self.view(request)

    def test_owner_scope_revision_and_audit(self):
        data = default_preferences()
        data["weights"] = {"work": 70, "personal": 30}
        self.assertEqual(self.call(self.a).data["revision"], 0)
        result = self.call(self.a, "put", {"preferences": data, "revision": 0})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data["revision"], 1)
        self.assertFalse(result.data["automation_active"])
        self.assertEqual(self.call(self.b).data["revision"], 0)
        self.assertEqual(self.call(self.a).data["preferences"], data)
        self.assertEqual(self.call(self.a, "put", {"preferences": data, "revision": 0}).status_code, 409)
        self.assertEqual(SydneySchedulingPreference.objects.count(), 1)
        event = AuditLog.objects.filter(actor=self.a, action="sydney.schedule_preferences.updated").get()
        self.assertEqual(event.metadata, {"schema_version": 1, "revision": 1})

    def test_anonymous_and_extra_fields_denied(self):
        self.assertIn(self.call(None).status_code, (401, 403))
        data = default_preferences()
        data["owner"] = self.b.pk
        self.assertEqual(self.call(self.a, "put", {"preferences": data, "revision": 0}).status_code, 400)
        self.assertFalse(SydneySchedulingPreference.objects.exists())
