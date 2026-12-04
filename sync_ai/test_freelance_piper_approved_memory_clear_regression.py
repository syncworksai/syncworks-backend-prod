"""Piper regression: clearing approved context removes it from future AI calls.

This is a sandbox/CI test only. No provider credentials or external calls.
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

BASE = "/api/v1/sync-ai/freelance/pilot/"


class PiperClearedBriefRegressionTests(TestCase):
    def setUp(self):
        cache.clear()
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(
            username="piper-clear-owner", email="jacoblord7@outlook.com", password="x"
        )
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        setting = override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk))
        setting.enable()
        self.addCleanup(setting.disable)
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(BASE + "piper-tasks/", {
            "client_label": "Synthetic Outlook Pilot",
            "title": "Prepare Outlook rule review",
            "kind": "PROPOSAL_DRAFT",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.task_id = response.data["task"]["id"]
        self.url = BASE + "piper-tasks/" + self.task_id + "/approved-brief/"

    @patch("sync_ai.freelance_piper_task_workroom.create_sync_response")
    def test_clear_prevents_previous_context_reaching_future_ai_request(self, model):
        model.return_value = SimpleNamespace(
            text="Draft only.", total_tokens=10, input_tokens=5, output_tokens=5
        )
        marker = "SYNTHETIC_APPROVED_BRIEF_DO_NOT_REUSE"
        self.assertEqual(
            self.client.put(self.url, {"brief": marker}, format="json").status_code, 200
        )
        with patch.dict("os.environ", {"PIPER_AI_ENABLED": "true"}):
            before = self.client.post(BASE + "piper-task-ask/", {
                "task_id": self.task_id, "message": "Summarize approved context"
            }, format="json")
        self.assertEqual(before.status_code, 200, before.data)
        self.assertIn(marker, model.call_args.kwargs["message"])

        cleared = self.client.put(self.url, {"brief": ""}, format="json")
        self.assertEqual(cleared.status_code, 200, cleared.data)
        self.assertEqual(self.client.get(self.url).data["brief"], "")
        with patch.dict("os.environ", {"PIPER_AI_ENABLED": "true"}):
            after = self.client.post(BASE + "piper-task-ask/", {
                "task_id": self.task_id, "message": "Summarize current context"
            }, format="json")
        self.assertEqual(after.status_code, 200, after.data)
        self.assertNotIn(marker, model.call_args.kwargs["message"])
        self.assertEqual(after.data["external_actions_taken"], 0)

    def test_reject_missing_task_and_unapproved_fields(self):
        missing_url = BASE + "piper-tasks/00000000-0000-4000-8000-000000000000/approved-brief/"
        self.assertEqual(self.client.get(missing_url).status_code, 404)
        self.assertEqual(
            self.client.put(missing_url, {"brief": "x"}, format="json").status_code, 404
        )
        self.assertEqual(
            self.client.put(self.url, {"brief": "safe", "persist_email": True}, format="json").status_code,
            400,
        )
