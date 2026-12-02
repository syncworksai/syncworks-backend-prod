"""Owner-only Piper internal task lifecycle, reporting and AI safety tests."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from user_accounts.models import AuditLog

ROOT = "/api/v1/sync-ai/freelance/pilot/piper-tasks/"
ASK = "/api/v1/sync-ai/freelance/pilot/piper-task-ask/"


class PiperTaskTests(TestCase):
    def setUp(self):
        # Shared freelance pilot throttle counters from earlier suites must not
        # make independent API tests return 429 before reaching validation.
        cache.clear()
        User = get_user_model()
        self.owner = User.objects.create_user(username="piper-task-owner", email="jacoblord7@outlook.com", password="x")
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        self.stranger = User.objects.create_user(username="piper-task-stranger", email="stranger@example.com", password="x")
        self.pilot = override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk), PIPER_AI_ENABLED=False)
        self.pilot.enable()
        self.addCleanup(self.pilot.disable)
        self.client = APIClient()

    def _create(self):
        return self.client.post(ROOT, {
            "title": "Check recording payment terms",
            "client_label": "Muhammad", "kind": "CONTRACT_REVIEW"
        }, format="json")

    def test_founder_only(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.client.force_authenticate(user=self.owner)
        self.assertEqual(self.client.get(ROOT).status_code, 200)

    def test_task_must_be_owner_confirmed_before_sydney_completion(self):
        self.client.force_authenticate(user=self.owner)
        created = self._create()
        self.assertEqual(created.status_code, 201, created.data)
        task = created.data["task"]
        self.assertEqual(task["status"], "QUEUED")
        url = ROOT + task["id"] + "/"
        self.assertEqual(self.client.post(url, {"status":"COMPLETED","note":"done"}, format="json").status_code, 400)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action="freelance.piper.sydney_handoff").count(), 0)
        progress = self.client.post(url, {"status":"IN_PROGRESS"}, format="json")
        self.assertEqual(progress.status_code, 200, progress.data)
        confirmed = self.client.post(url, {
            "status":"COMPLETED", "note":"Personally reviewed the recording terms and recorded my decision."
        }, format="json")
        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        self.assertEqual(confirmed.data["tasks"][0]["status"], "COMPLETED")
        self.assertEqual(confirmed.data["sydney_handoffs"][0]["kind"], "TASK_COMPLETED")
        self.assertEqual(confirmed.data["sydney_handoffs"][0]["source"], "OWNER_CONFIRMED_INTERNAL_TASK")
        self.assertIn("Personally reviewed", confirmed.data["sydney_handoffs"][0]["completion_note"])
        self.assertEqual(confirmed.data["external_actions_taken"], 0)
        self.assertEqual(self.client.post(url, {"status":"COMPLETED","note":"Completion was already verified previously."}, format="json").status_code, 409)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action="freelance.piper.sydney_handoff").count(), 1)

    def test_ai_disabled_no_spend_and_reject_unknown_fields(self):
        self.client.force_authenticate(user=self.owner)
        task = self._create().data["task"]
        r = self.client.post(ASK, {"task_id":task["id"],"message":"Help me review these terms"}, format="json")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action="freelance.piper.ai_usage").count(), 0)
        self.assertEqual(self.client.post(ROOT, {"title":"x","client_label":"y","kind":"CLIENT_REPLY","token":"secret"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(ROOT, {"title":"x","client_label":"y","kind":[]}, format="json").status_code, 400)
        self.assertEqual(self.client.post(ASK, {"task_id":task["id"],"message":"hi","secret":"not allowed"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(ROOT + task["id"] + "/", {"status":"SEND"}, format="json").status_code, 400)
