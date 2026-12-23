from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from customer_health.models import SyncCoachPractice
from .coaching_memory import CONSENT_VERSION


class CoachingCheckpointAPITests(TestCase):
    url = "/api/v1/sync-ai/coach/checkpoint/"

    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="checkpoint-owner-test", email="checkpoint-owner@example.test", password="test"
        )
        self.other = get_user_model().objects.create_user(
            username="checkpoint-other-test", email="checkpoint-other@example.test", password="test"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)
        guard = patch("sync_ai.coaching_memory._founder_authorized",
                      side_effect=lambda user: user.pk == self.owner.pk and user.is_active)
        guard.start()
        self.addCleanup(guard.stop)
        env = patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "true"})
        env.start()
        self.addCleanup(env.stop)

    def begin(self, **overrides):
        return self.client.post(self.url, {
            "action": "begin", "consent": CONSENT_VERSION, "category": "interview",
            "goal": "Synthetic goal", "question": "Synthetic question", **overrides
        }, format="json")

    def test_anonymous_and_other_account_denied(self):
        self.assertIn(APIClient().get(self.url).status_code, (401, 403))
        state = self.begin().data["practice"]
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.delete(self.url, {
            "practice_id": state["practice_id"], "revision": state["revision"]
        }, format="json").status_code, 403)
        self.assertEqual(SyncCoachPractice.objects.count(), 1)

    def test_disabled_and_consent_gates(self):
        with patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "false"}):
            response = self.client.get(self.url)
            self.assertFalse(response.data["memory_writes_enabled"])
            self.assertEqual(self.begin().status_code, 403)
        self.assertEqual(self.begin(consent=True).status_code, 403)
        self.assertEqual(SyncCoachPractice.objects.count(), 0)

    def test_save_resume_conflict_correct_delete_no_cache(self):
        response = self.begin()
        self.assertEqual(response.status_code, 201)
        self.assertIn("no-store", response["Cache-Control"])
        state = response.data["practice"]
        payload = {"action": "answer", "practice_id": state["practice_id"],
                   "revision": state["revision"], "answer": "Synthetic answer"}
        response = self.client.post(self.url, payload, format="json")
        self.assertEqual(response.status_code, 200)
        saved = response.data["practice"]
        self.assertIsNone(saved["attempts"][0]["assessment"])
        resumed = self.client.get(self.url)
        self.assertEqual(resumed.data["practice"], saved)
        self.assertFalse(resumed.data["evaluation_available"])
        self.assertIn("no-store", resumed["Cache-Control"])
        self.assertEqual(self.client.post(self.url, payload, format="json").status_code, 409)
        corrected = self.client.post(self.url, {
            "action": "correct", "practice_id": saved["practice_id"],
            "revision": saved["revision"], "attempt_id": saved["attempts"][0]["attempt_id"],
            "answer": "Corrected synthetic answer",
        }, format="json")
        self.assertEqual(corrected.status_code, 200)
        saved = corrected.data["practice"]
        self.assertEqual(saved["attempts"][0]["answer"], "Corrected synthetic answer")
        with patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "false"}):
            self.assertEqual(self.client.delete(self.url, {
                "practice_id": saved["practice_id"], "revision": saved["revision"]
            }, format="json").status_code, 200)
        self.assertIsNone(self.client.get(self.url).data["practice"])

    def test_client_cannot_inject_assessment_or_owner(self):
        self.assertEqual(self.begin(owner_id=self.other.pk).status_code, 400)
        self.assertEqual(self.client.post(self.url, {"action": "assess", "score": 100},
                                         format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url, {"action": []}, format="json").status_code, 400)
        self.assertFalse(SyncCoachPractice.objects.exists())
