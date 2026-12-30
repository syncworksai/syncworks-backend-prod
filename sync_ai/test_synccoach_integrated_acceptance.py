"""Synthetic combined acceptance; no paid services, real accounts or audio.

Exercise the actual checkpoint HTTP API, adaptive policy, memory database,
voice broker and preparation preview together. The provider and evaluator
are deliberately synthetic, so passing this test is not live acceptance.
"""
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from .assist_pilot_budget import snapshot
from .coaching_memory import CONSENT_VERSION, record_assessment
from .coaching_policy import RUBRIC
from .coaching_preparation_policy import select_preparation
from .realtime_voice import RealtimeCredential, RealtimeVoiceUnavailable
from .realtime_voice_admission import SessionAdmissionDenied
from .realtime_voice_broker import issue_reserved_credential, observe_terminal_session
from .realtime_voice_receipt import TerminalReceipt


class IntegratedSyntheticAcceptance(TransactionTestCase):
    url = "/api/v1/sync-ai/coach/checkpoint/"

    def setUp(self):
        model = get_user_model()
        self.owner = model.objects.create_user(username="combined-sandbox",
            email="combined-sandbox@example.test", password="synthetic-only")
        self.other = model.objects.create_user(username="combined-other",
            email="combined-other@example.test", password="synthetic-only")
        for module in ("coaching_memory", "realtime_voice_admission", "realtime_voice_broker"):
            guard = patch("sync_ai." + module + "._founder_authorized",
                          side_effect=lambda user: user.pk == self.owner.pk and user.is_active)
            guard.start()
            self.addCleanup(guard.stop)
        config = patch.dict("os.environ", {
            "SYNCCOACH_MEMORY_ENABLED": "true",
            "SYNCVOICE_SANDBOX_ENABLED": "true",
            "SYNCVOICE_SANDBOX_BROKER_ENABLED": "true",
            "SYNCVOICE_SANDBOX_MAX_SESSION_USD": "0.25",
        })
        config.start()
        self.addCleanup(config.stop)
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def begin(self):
        response = self.client.post(self.url, {
            "action": "begin", "category": "interview", "consent": CONSENT_VERSION,
            "goal": "Synthetic leadership practice", "question": "How would you lead a fictional team?",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["practice"]

    def save(self, state, answer):
        response = self.client.post(self.url, {
            "action": "answer", "practice_id": state["practice_id"],
            "revision": state["revision"], "answer": answer,
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["practice"]

    def evaluate(self, state, assisted):
        return record_assessment(self.owner, practice_id=state["practice_id"],
            revision=state["revision"], attempt_id=state["attempts"][-1]["attempt_id"],
            criteria={name: {"mark": 4, "evidence": "Synthetic evaluator evidence"}
                      for name in RUBRIC}, evaluator_id="synthetic-only", assisted=assisted)

    def test_practice_resume_preparation_and_voice_lifecycle(self):
        state = self.begin()
        for expected, assisted in (("partial_hint", True), ("independent", True),
                                   ("independent", True), ("complete", False)):
            state = self.evaluate(self.save(state, "Fictional answer " + expected), assisted)
            self.assertEqual(state["stage"], expected)
        # Separate HTTP client simulates a subsequent authenticated device.
        resumed_client = APIClient()
        resumed_client.force_authenticate(user=self.owner)
        self.assertEqual(resumed_client.get(self.url).data["practice"], state)
        now = datetime(2026, 12, 12, 16, tzinfo=timezone.utc)
        event = {"key": "synthetic-interview", "category": "interview",
                 "active": True, "start_at": now + timedelta(days=1)}
        preview = select_preparation(now=now, opted_in=True, timezone_name="America/Chicago",
            quiet_start=time(21), quiet_end=time(7), cadence="daily", candidates=[event])
        self.assertTrue(preview["requires_user_action"])
        self.assertFalse(preview["calendar_write"])
        self.assertFalse(preview["microphone_activation"])
        with patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential",
                   return_value=RealtimeCredential("conv_synthetic", "synthetic-only")):
            claim, _ = issue_reserved_credential(self.owner, consent=True, request_id=str(uuid4()))
        with patch("sync_ai.realtime_voice_broker.read_terminal_receipt",
                   return_value=TerminalReceipt("conv_synthetic", "done", 60, Decimal("0.10"))):
            self.assertEqual(observe_terminal_session(self.owner, claim_id=claim)["budget_released"], False)
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
        self.assertEqual(resumed_client.get(self.url).data["practice"], state)
        resumed_client.force_authenticate(user=self.other)
        self.assertEqual(resumed_client.get(self.url).status_code, 403)
        self.assertEqual(self.client.delete(self.url, {
            "practice_id": state["practice_id"], "revision": state["revision"]
        }, format="json").status_code, 200)
        self.assertIsNone(self.client.get(self.url).data["practice"])

    def test_failed_voice_does_not_destroy_saved_text_progress(self):
        state = self.save(self.begin(), "Fictional answer to preserve.")
        with patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential",
                   side_effect=RealtimeVoiceUnavailable("Synthetic failure")) as mint:
            with self.assertRaises(RealtimeVoiceUnavailable):
                issue_reserved_credential(self.owner, consent=True, request_id=str(uuid4()))
            with self.assertRaises(SessionAdmissionDenied):
                issue_reserved_credential(self.owner, consent=True, request_id=str(uuid4()))
            mint.assert_called_once()
        self.assertEqual(self.client.get(self.url).data["practice"], state)
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
