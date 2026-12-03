"""Tests for opt-in persistent Piper context; no provider or external execution."""
from types import SimpleNamespace
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from user_accounts.models import AuditLog

BASE = "/api/v1/sync-ai/freelance/pilot/"
class PiperApprovedBriefTests(TestCase):
    def setUp(self):
        # Other sync_ai test modules exercise the same 30/hour pilot throttle.
        # Isolate this test case from their shared test-runner cache.
        cache.clear()
        User = get_user_model()
        self.owner = User.objects.create_user(username="piper-mem-owner", email="jacoblord7@outlook.com", password="x")
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(username="piper-mem-other", email="test-piper-other@example.com", password="x")
        guard = override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk))
        guard.enable()
        self.addCleanup(guard.disable)
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)
        result = self.client.post(BASE+"piper-tasks/", {
            "client_label": "Demo", "title": "Review a client proposal",
            "kind": "PROPOSAL_DRAFT"}, format="json")
        self.assertEqual(result.status_code, 201)
        self.task_id = result.data["task"]["id"]
        self.url = BASE+"piper-tasks/"+self.task_id+"/approved-brief/"

    def test_opt_in_persists_and_clear_or_retry_is_idempotent(self):
        self.assertEqual(self.client.get(self.url).data["brief"], "")
        self.assertEqual(self.client.put(self.url, {"brief":"Client requested review only."},format="json").status_code,200)
        self.assertEqual(self.client.get(self.url).data["brief"],"Client requested review only.")
        self.client.put(self.url, {"brief":"Client requested review only."},format="json")
        self.assertEqual(AuditLog.objects.filter(action="freelance.piper.approved_task_memory").count(),1)
        self.client.put(self.url, {"brief":""},format="json")
        self.assertEqual(self.client.get(self.url).data["brief"],"")
        self.assertEqual(AuditLog.objects.filter(action="freelance.piper.approved_task_memory").count(),2)

    def test_refuses_unapproved_shape_and_wrong_owner(self):
        self.assertEqual(self.client.put(self.url, {"brief":"x"*1001},format="json").status_code,400)
        self.assertEqual(self.client.put(self.url, {"brief":"fine","approved":False},format="json").status_code,400)
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertEqual(self.client.put(self.url,{"brief":"overwrite"},format="json").status_code,403)

    @patch("sync_ai.freelance_piper_task_workroom.create_sync_response")
    def test_only_approved_context_reaches_model(self, ai):
        ai.return_value=SimpleNamespace(text="Here is a draft.",total_tokens=30,input_tokens=20,output_tokens=10)
        with patch.dict("os.environ", {"PIPER_AI_ENABLED":"true"}):
            first=self.client.post(BASE+"piper-task-ask/",{"task_id":self.task_id,"message":"Help draft"},format="json")
        self.assertEqual(first.status_code,200,first.data)
        self.assertNotIn("Owner-approved task brief", ai.call_args.kwargs["message"])
        self.client.put(self.url,{"brief":"Confirm review scope before sending."},format="json")
        with patch.dict("os.environ", {"PIPER_AI_ENABLED":"true"}):
            second=self.client.post(BASE+"piper-task-ask/",{"task_id":self.task_id,"message":"Continue"},format="json")
        self.assertEqual(second.status_code,200,second.data)
        self.assertIn("Confirm review scope before sending.",ai.call_args.kwargs["message"])
        self.assertEqual(second.data["external_actions_taken"],0)
