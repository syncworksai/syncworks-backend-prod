"""Regression checks for founder-only, no-spend freelance triage."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

ROOT = "/api/v1/sync-ai/freelance/pilot/operations-intelligence/"


class FreelanceOperationsIntelligenceTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.founder = User.objects.create_user(username="ops-founder", email="jacoblord7@outlook.com", password="x")
        self.founder.email_verified = True
        self.founder.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(username="ops-other", email="other@example.com", password="x")
        self.settings = override_settings(FREELANCE_PILOT_USER_ID=str(self.founder.pk))
        self.settings.enable()
        self.addCleanup(self.settings.disable)
        self.client = APIClient()

    def test_access_is_private_and_reports_zero_model_spend(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.client.force_authenticate(user=self.founder)
        response = self.client.get(ROOT)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["upwork_authenticated"])
        self.assertEqual(response.data["model_calls"], 0)
        self.assertFalse(response.data["auto_apply"])

    def test_prioritizes_low_competition_verified_research_over_human_voice(self):
        self.client.force_authenticate(user=self.founder)
        r = self.client.post(ROOT, {"jobs": [
            {"job_id": "voice1", "title": "Voice recording", "category": "VOICE", "payment_verified": True,
             "proposal_competition": "fewer_than_5", "scope_clear": True, "human_performance_required": True},
            {"job_id": "research1", "title": "Grant research", "category": "RESEARCH", "payment_verified": True,
             "proposal_competition": "fewer_than_5", "scope_clear": True, "client_has_hires": True},
        ]}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["ranked"][0]["job_id"], "research1")
        self.assertEqual(r.data["ranked"][0]["verdict"], "PRIORITIZE_REVIEW")
        self.assertEqual(r.data["ranked"][1]["verdict"], "HUMAN_REQUIRED")
        self.assertEqual(r.data["external_actions"], 0)
        self.assertEqual(r.data["proposals_submitted"], 0)

    def test_rejects_invalid_inputs_without_writes(self):
        self.client.force_authenticate(user=self.founder)
        for rows in [
            [], [{"job_id": "one", "title": "x", "category": "NOPE"}],
            [{"job_id": "one", "title": "x", "category": "RESEARCH", "payment_verified": "true"}],
            [{"job_id": "one", "title": "x", "category": "RESEARCH", "budget_usd": "NaN"}],
            [{"job_id": "one", "title": "x", "category": "RESEARCH", "secret": "something"}],
            [{"job_id": "one", "title": "x", "category": "RESEARCH"}] * 2,
        ]:
            self.assertEqual(self.client.post(ROOT, {"jobs": rows}, format="json").status_code, 400)
        from user_accounts.models import AuditLog
        self.assertEqual(AuditLog.objects.filter(actor=self.founder).count(), 0)
