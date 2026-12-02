"""Security and prioritization tests for Sydney's metadata-only freelance action triage."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

ROOT = "/api/v1/sync-ai/freelance/pilot/sydney-action-triage/"


class FreelanceSydneyActionTriageTests(TestCase):
    def setUp(self):
        # Shared freelance pilot throttle counters from earlier suites must not
        # make independent API tests return 429 before reaching validation.
        cache.clear()
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="sydney-founder", email="jacoblord7@outlook.com", password="x"
        )
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(
            username="sydney-other", email="other@example.com", password="x"
        )
        self.settings = override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk))
        self.settings.enable()
        self.addCleanup(self.settings.disable)
        self.client = APIClient()

    def test_founder_only_and_no_provider_connection_claim(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.client.force_authenticate(user=self.owner)
        response = self.client.get(ROOT)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["upwork_authenticated"])
        self.assertFalse(response.data["automatic_messages"])

    def test_client_reply_contract_warning_beats_application_view(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(ROOT, {"events": [
            {"event_id": "view-1", "kind": "PROPOSAL_VIEWED"},
            {"event_id": "muhammad-reply", "kind": "CLIENT_REPLY",
             "needs_reply": True, "contract_active": False,
             "partner_payment_unverified": True, "qa_terms_undefined": True},
            {"event_id": "ops-screen", "kind": "SCREENING_REQUIRED",
             "proposal_connects_cost": 17},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data["ranked"]
        self.assertEqual([r["event_id"] for r in rows], [
            "muhammad-reply", "ops-screen", "view-1"
        ])
        self.assertEqual(rows[0]["priority"], 100)
        self.assertEqual(rows[0]["external_actions_taken"], 0)
        card = rows[0]["action_card"]
        self.assertEqual(card["prompt"], "Would you like me to respond?")
        self.assertIsNone(card["message_body"])
        self.assertFalse(card["send_enabled"])
        self.assertTrue(card["send_requires_approval"])
        self.assertEqual(card["message_source"], "PROVIDER_NOT_CONNECTED")
        self.assertIsNone(rows[1]["action_card"])
        self.assertTrue(any("17 Connects" in w for w in rows[1]["warnings"]))
        self.assertEqual(response.data["model_calls"], 0)

    def test_rejects_untrusted_message_text_bad_ids_and_duplicate_ids(self):
        self.client.force_authenticate(user=self.owner)
        bad = [
            [{"event_id": "r", "kind": "CLIENT_REPLY", "raw_text": "private"}],
            [{"event_id": "../bad", "kind": "CLIENT_REPLY"}],
            [{"event_id": "r", "kind": "BOGUS"}],
            [{"event_id": "r", "kind": "CLIENT_REPLY", "needs_reply": "yes"}],
            [{"event_id": "r", "kind": "SCREENING_REQUIRED", "proposal_connects_cost": True}],
            [{"event_id": "r", "kind": "CLIENT_REPLY"}] * 2,
        ]
        for events in bad:
            response = self.client.post(ROOT, {"events": events}, format="json")
            self.assertEqual(response.status_code, 400, (events, response.data))
