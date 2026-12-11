from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from user_accounts.models import AuditLog

from .assist_pilot_budget import PilotBudgetExceeded, reserve_paid_tool, snapshot
from .realtime_voice_admission import (
    CLAIM_ACTION, SessionAdmissionDenied, prepare_sandbox_session,
)


class RealtimeVoiceAdmissionTests(TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner = model.objects.create_user(
            username="voice-sandbox-test", email="voice-sandbox@example.test", password="test-only"
        )
        self.other = model.objects.create_user(
            username="voice-sandbox-other", email="voice-other@example.test", password="test-only"
        )
        self.env = {
            "SYNCVOICE_SANDBOX_ENABLED": "true",
            "SYNCVOICE_SANDBOX_MAX_SESSION_USD": "0.25",
        }
        self.identity = patch(
            "sync_ai.realtime_voice_admission._founder_authorized",
            side_effect=lambda user: user.pk == self.owner.pk and user.is_active,
        )
        self.identity.start()
        self.addCleanup(self.identity.stop)

    def claim(self, owner=None, **kwargs):
        return prepare_sandbox_session(
            owner or self.owner, **{"consent": True, "request_id": str(uuid4()), **kwargs}
        )

    def test_disabled_denied_and_no_consent_do_not_reserve(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(SessionAdmissionDenied):
                self.claim()
        with patch.dict("os.environ", self.env, clear=True):
            for changes in ({"consent": False}, {"consent": "true"}, {"request_id": "bad"}, {"owner": self.other}):
                with self.assertRaises(SessionAdmissionDenied):
                    self.claim(**changes)
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.00")
        self.assertEqual(snapshot(self.other)["reserved_usd"], "0.00")
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())

    def test_one_durable_claim_and_no_token_or_second_reservation(self):
        key = str(uuid4())
        with patch.dict("os.environ", self.env, clear=True):
            result = self.claim(request_id=key)
            for retry_key in (key, str(uuid4())):
                with self.assertRaises(SessionAdmissionDenied):
                    self.claim(request_id=retry_key)
        self.assertEqual(set(result), {"claim_id", "state"})
        self.assertEqual(result["state"], "reserved_not_connected")
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action=CLAIM_ACTION).count(), 1)

    def test_existing_shared_budget_blocks_admission(self):
        reserve_paid_tool(self.owner, role="RESEARCH_ANALYST", provider="test",
                          operation_key="existing-budget", max_usd="10.00")
        with patch.dict("os.environ", self.env, clear=True):
            with self.assertRaises(PilotBudgetExceeded):
                self.claim()
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())

    def test_invalid_price_and_inactive_founder_block_admission(self):
        for value in ("0", "-1", "NaN", "Infinity", "0.001", "bad", ""):
            with patch.dict("os.environ", {**self.env, "SYNCVOICE_SANDBOX_MAX_SESSION_USD": value}, clear=True):
                with self.assertRaises(SessionAdmissionDenied):
                    self.claim()
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        with patch.dict("os.environ", self.env, clear=True):
            with self.assertRaises(SessionAdmissionDenied):
                self.claim()
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())

    def test_claim_failure_rolls_back_shared_reservation(self):
        with patch.dict("os.environ", self.env, clear=True):
            from sync_ai import realtime_voice_admission as admission
            original = AuditLog.objects.create

            def create(**kwargs):
                if kwargs.get("action") == CLAIM_ACTION:
                    raise RuntimeError("synthetic persistence failure")
                return original(**kwargs)

            with patch.object(admission.AuditLog.objects, "create", side_effect=create):
                with self.assertRaises(RuntimeError):
                    self.claim()
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.00")
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())
