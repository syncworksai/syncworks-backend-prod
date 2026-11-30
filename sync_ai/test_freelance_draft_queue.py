from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from user_accounts.models import AuditLog

ROOT = "/api/v1/sync-ai/freelance/pilot/draft-requests/"


class FreelanceDraftQueueTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.founder = User.objects.create_user(username="queue-founder", email="jacoblord7@outlook.com", password="x")
        self.founder.email_verified = True
        self.founder.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(username="queue-other", email="other@example.org", password="x")
        self.config = override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk))
        self.config.enable()
        self.addCleanup(self.config.disable)
        self.client = APIClient()

    def tearDown(self):
        # Throttling uses the shared cache across otherwise isolated Django test DBs.
        # Clear this test class\'s request history so it cannot 429 unrelated suites.
        from django.core.cache import cache
        cache.clear()
        super().tearDown()

    def test_owner_only_and_no_external_submission(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.client.force_authenticate(self.founder)
        result = self.client.get(ROOT)
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.data["external_submission_enabled"])

    def test_durable_deduplicated_and_archive_only(self):
        self.client.force_authenticate(self.founder)
        payload = {"job_id":"2115003587062862132","title":"Voice recording opportunity"}
        first = self.client.post(ROOT, payload, format="json")
        self.assertEqual(first.status_code, 201, first.data)
        key = first.data["request"]["id"]
        self.assertEqual(first.data["request"]["status"], "DRAFT_REQUESTED")
        self.assertFalse(first.data["request"]["external_execution_allowed"])
        second = self.client.post(ROOT, payload, format="json")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data["request"]["id"], second.data["request"]["id"])
        self.assertEqual(len(self.client.get(ROOT).data["requests"]), 1)
        self.assertEqual(self.client.post(ROOT+key+"/", {"decision":"submit"}, format="json").status_code, 400)
        done = self.client.post(ROOT+key+"/", {"decision":"archive"}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.data["requests"][0]["status"], "ARCHIVED")
        self.assertEqual(self.client.post(ROOT+key+"/", {"decision":"archive"}, format="json").data["changed"], False)
        self.assertEqual(AuditLog.objects.filter(actor=self.founder, action="freelance.ops.draft_requested").count(), 1)

    def test_rejects_invalid_data_and_other_user_cannot_archive(self):
        self.client.force_authenticate(self.founder)
        for data in [
            {}, {"job_id":"x","title":""},
            {"job_id":"!!","title":"test"},
            {"job_id":"x","title":"test","bid":99},
            {"job_id":123,"title":"test"}
        ]:
            self.assertEqual(self.client.post(ROOT, data, format="json").status_code, 400)
        created = self.client.post(ROOT, {"job_id":"x","title":"Valid"}, format="json")
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(ROOT+created.data["request"]["id"]+"/", {"decision":"archive"}, format="json").status_code, 403)

    def test_background_worker_prepares_internal_checklist_once(self):
        from sync_ai.management.commands.freelance_ops_internal_worker import run_batch
        self.client.force_authenticate(self.founder)
        response = self.client.post(ROOT, {"job_id":"job42","title":"Etsy store listing cleanup"}, format="json")
        self.assertEqual(response.status_code, 201)
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk)):
            self.assertEqual(run_batch(3), 1)
            self.assertEqual(run_batch(3), 0)
        result = self.client.get(ROOT).data["requests"][0]
        self.assertEqual(result["status"], "CHECKLIST_PREPARED")
        self.assertGreaterEqual(len(result["checklist"]), 4)
        self.assertFalse(result["external_execution_allowed"])
        self.assertEqual(AuditLog.objects.filter(actor=self.founder, action="freelance.ops.internal_checklist_prepared").count(), 1)
        self.assertEqual(self.client.post(ROOT+result["id"]+"/", {"decision":"archive"}, format="json").status_code, 200)
