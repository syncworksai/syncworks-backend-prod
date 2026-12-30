from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TransactionTestCase
from user_accounts.models import AuditLog

from .assist_pilot_budget import snapshot
from .realtime_voice import RealtimeCredential, RealtimeVoiceUnavailable
from .realtime_voice_admission import CLAIM_ACTION, SessionAdmissionDenied
from .realtime_voice_broker import (
    ISSUANCE_ACTION, BINDING_ACTION, TERMINAL_ACTION,
    issue_reserved_credential, observe_terminal_session,
)
from .realtime_voice_receipt import TerminalReceipt


class VoiceBrokerTests(TransactionTestCase):
    def setUp(self):
        model = get_user_model()
        self.owner = model.objects.create_user(username="broker-owner-test",
            email="broker-owner@example.test", password="test")
        self.other = model.objects.create_user(username="broker-other-test",
            email="broker-other@example.test", password="test")
        self.env = {
            "SYNCVOICE_SANDBOX_ENABLED": "true",
            "SYNCVOICE_SANDBOX_BROKER_ENABLED": "true",
            "SYNCVOICE_SANDBOX_MAX_SESSION_USD": "0.25",
        }
        for target in ("sync_ai.realtime_voice_admission._founder_authorized",
                       "sync_ai.realtime_voice_broker._founder_authorized"):
            guard = patch(target, side_effect=lambda user: user.pk == self.owner.pk and user.is_active)
            guard.start()
            self.addCleanup(guard.stop)
        self.config = patch.dict("os.environ", self.env)
        self.config.start()
        self.addCleanup(self.config.stop)

    def issue(self, **overrides):
        return issue_reserved_credential(self.owner, **{
            "consent": True, "request_id": str(uuid4()), **overrides
        })

    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_durable_reservation_precedes_provider_and_no_token_saved(self, mint):
        def provider():
            self.assertFalse(transaction.get_connection().in_atomic_block)
            self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
            self.assertEqual(AuditLog.objects.filter(action=ISSUANCE_ACTION).count(), 1)
            return RealtimeCredential("conv_test", "synthetic-bearer-secret")
        mint.side_effect = provider
        claim_id, credential = self.issue()
        self.assertEqual(credential.conversation_id, "conv_test")
        binding = AuditLog.objects.get(action=BINDING_ACTION, actor=self.owner)
        self.assertEqual(binding.metadata, {"claim_id": claim_id, "conversation_id": "conv_test"})
        for event in AuditLog.objects.filter(actor=self.owner):
            self.assertNotIn("synthetic-bearer-secret", str(event.metadata))
        with self.assertRaises(SessionAdmissionDenied):
            self.issue()
        mint.assert_called_once()

    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_default_off_no_consent_and_nested_transaction_block_provider(self, mint):
        with patch.dict("os.environ", {"SYNCVOICE_SANDBOX_BROKER_ENABLED": "false"}):
            with self.assertRaises(SessionAdmissionDenied):
                self.issue()
        with self.assertRaises(SessionAdmissionDenied):
            self.issue(consent=False)
        with transaction.atomic():
            with self.assertRaises(SessionAdmissionDenied):
                self.issue()
        mint.assert_not_called()
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())

    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_ambiguous_provider_failure_keeps_claim_and_blocks_retry(self, mint):
        mint.side_effect = RealtimeVoiceUnavailable("Provider unavailable.")
        with self.assertRaises(RealtimeVoiceUnavailable):
            self.issue()
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
        self.assertTrue(AuditLog.objects.filter(action=ISSUANCE_ACTION).exists())
        self.assertFalse(AuditLog.objects.filter(action=BINDING_ACTION).exists())
        with self.assertRaises(SessionAdmissionDenied):
            self.issue()
        mint.assert_called_once()

    @patch("sync_ai.realtime_voice_broker.read_terminal_receipt")
    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_terminal_receipt_idempotent_and_budget_not_released(self, mint, read):
        mint.return_value = RealtimeCredential("conv_test", "synthetic-token")
        claim_id, _ = self.issue()
        with self.assertRaises(SessionAdmissionDenied):
            observe_terminal_session(self.other, claim_id=claim_id)
        read.assert_not_called()
        read.return_value = TerminalReceipt("conv_test", "done", 90, Decimal("0.10"))
        for _ in range(2):
            self.assertEqual(observe_terminal_session(self.owner, claim_id=claim_id),
                             {"state": "terminal_observed", "budget_released": False})
        self.assertEqual(AuditLog.objects.filter(action=TERMINAL_ACTION).count(), 1)
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")
        with self.assertRaises(SessionAdmissionDenied):
            self.issue()
        mint.assert_called_once()

    @patch("sync_ai.realtime_voice_broker.read_terminal_receipt")
    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_wrong_receipt_and_unconfirmed_binding_do_not_close_claim(self, mint, read):
        mint.return_value = RealtimeCredential("conv_test", "synthetic-token")
        claim_id, _ = self.issue()
        read.return_value = TerminalReceipt("conv_other", "done", 90, Decimal("0.10"))
        with self.assertRaises(RealtimeVoiceUnavailable):
            observe_terminal_session(self.owner, claim_id=claim_id)
        self.assertFalse(AuditLog.objects.filter(action=TERMINAL_ACTION).exists())
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")

    @patch("sync_ai.realtime_voice_broker.mint_sandbox_sydney_credential")
    def test_binding_failure_never_returns_token_or_allows_retry(self, mint):
        mint.return_value = RealtimeCredential("invalid", "synthetic-token")
        with self.assertRaises(RealtimeVoiceUnavailable):
            self.issue()
        self.assertTrue(AuditLog.objects.filter(action=ISSUANCE_ACTION).exists())
        self.assertFalse(AuditLog.objects.filter(action=BINDING_ACTION).exists())
        with self.assertRaises(SessionAdmissionDenied):
            self.issue()
        mint.assert_called_once()
