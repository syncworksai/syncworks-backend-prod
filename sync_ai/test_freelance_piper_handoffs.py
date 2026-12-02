"""Regression coverage for founder-only Piper-to-Sydney handoff lifecycle."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from user_accounts.models import AuditLog

ROOT = "/api/v1/sync-ai/freelance/pilot/piper-handoffs/"


class PiperSydneyHandoffTests(TestCase):
    def setUp(self):
        # Shared freelance pilot throttle counters from earlier suites must not
        # make independent API tests return 429 before reaching validation.
        cache.clear()
        User = get_user_model()
        self.founder = User.objects.create_user(
            username="piper-founder", email="jacoblord7@outlook.com", password="x"
        )
        self.founder.email_verified = True
        self.founder.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(
            username="piper-nonfounder", email="other@example.com", password="x"
        )
        self.settings = override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk))
        self.settings.enable()
        self.addCleanup(self.settings.disable)
        self.client = APIClient()

    def test_founder_only(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.client.force_authenticate(user=self.founder)
        self.assertEqual(self.client.get(ROOT).status_code, 200)

    def test_handoff_read_and_decide_without_external_execution(self):
        self.client.force_authenticate(user=self.founder)
        response = self.client.post(ROOT, {
            "client_label": "Muhammad", "kind": "CLIENT_REPLY"
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        row = response.data["handoff"]
        self.assertEqual(row["reports_from"], "Piper")
        self.assertEqual(row["reports_to"], "Sydney")
        self.assertEqual(row["source"], "USER_SUPPLIED_METADATA")
        self.assertEqual(row["status"], "NEEDS_REVIEW")
        self.assertEqual(response.data["external_actions_taken"], 0)
        self.assertEqual(self.client.get(ROOT).data["handoffs"][0]["id"], row["id"])
        url = ROOT + row["id"] + "/"
        done = self.client.post(url, {"decision": "REVIEWED"}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.data["handoffs"][0]["status"], "REVIEWED")
        duplicate = self.client.post(url, {"decision": "REVIEWED"}, format="json")
        self.assertFalse(duplicate.data["changed"])
        self.assertEqual(
            AuditLog.objects.filter(actor=self.founder, action="freelance.piper.handoff_decided").count(), 1
        )

    def test_refuse_private_message_text_and_invalid_decisions(self):
        self.client.force_authenticate(user=self.founder)
        for data in [
            {"client_label": "Muhammad", "kind": "CLIENT_REPLY", "message": "private"},
            {"client_label": "Muhammad", "kind": "UNKNOWN"},
            {"client_label": "<script>", "kind": "CLIENT_REPLY", "secret": 1},
            {"client_label": "", "kind": "CLIENT_REPLY"},
        ]:
            result = self.client.post(ROOT, data, format="json")
            self.assertEqual(result.status_code, 400)
        result = self.client.post(ROOT, {"client_label": "Client", "kind": "INVITATION"}, format="json")
        id = result.data["handoff"]["id"]
        self.assertEqual(
            self.client.post(ROOT + id + "/", {"decision": "SEND"}, format="json").status_code, 400
        )
        self.assertEqual(
            self.client.post(ROOT + "00000000-0000-0000-0000-000000000001/", {"decision": "REVIEWED"}, format="json").status_code, 404
        )
