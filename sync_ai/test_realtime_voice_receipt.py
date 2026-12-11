from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from .realtime_voice import RealtimeVoiceUnavailable
from .realtime_voice_receipt import RECEIPT_URL, read_terminal_receipt


class TerminalReceiptTests(TestCase):
    env = {
        "SYNCVOICE_SANDBOX_ENABLED": "true",
        "ELEVENLABS_API_KEY": "synthetic-secret",
        "SYNCVOICE_SANDBOX_SYDNEY_AGENT_ID": "agent_test",
        "SYNCVOICE_SANDBOX_SYDNEY_BRANCH_ID": "branch_test",
        "SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID": "agtvrsn_test",
    }

    def payload(self, **overrides):
        return {
            "conversation_id": "conv_test", "agent_id": "agent_test",
            "branch_id": "branch_test", "version_id": "agtvrsn_test",
            "environment": "staging", "status": "done",
            "metadata": {"call_duration_secs": 120, "cost_fiat": Decimal("0.12")},
            "transcript": [{"message": "synthetic private transcript"}], **overrides,
        }

    @patch("sync_ai.realtime_voice_receipt.requests.get")
    def test_minimal_terminal_receipt_only(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = self.payload()
        with patch.dict("os.environ", self.env, clear=True):
            receipt = read_terminal_receipt("conv_test")
        self.assertEqual(receipt.duration_seconds, 120)
        self.assertEqual(receipt.reported_fiat, Decimal("0.12"))
        self.assertNotIn("transcript", repr(receipt))
        get.assert_called_once_with(RECEIPT_URL + "conv_test",
            headers={"xi-api-key": "synthetic-secret", "Accept": "application/json"},
            timeout=(3, 10), allow_redirects=False)
        get.return_value.json.assert_called_once_with(parse_float=Decimal)

    @patch("sync_ai.realtime_voice_receipt.requests.get")
    def test_default_off_invalid_binding_and_missing_config_make_no_call(self, get):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RealtimeVoiceUnavailable):
                read_terminal_receipt("conv_test")
        with patch.dict("os.environ", self.env, clear=True):
            for value in ("../private", "conv_/other", "", None):
                with self.assertRaises(RealtimeVoiceUnavailable):
                    read_terminal_receipt(value)
        with patch.dict("os.environ", {**self.env, "SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID": ""}, clear=True):
            with self.assertRaises(RealtimeVoiceUnavailable):
                read_terminal_receipt("conv_test")
        get.assert_not_called()

    @patch("sync_ai.realtime_voice_receipt.requests.get")
    def test_nonterminal_and_mismatched_receipts_rejected(self, get):
        get.return_value = Mock(status_code=200)
        with patch.dict("os.environ", self.env, clear=True):
            for change in (
                {"status": "processing"}, {"status": "in-progress"}, {"status": "initiated"},
                {"conversation_id": "conv_other"}, {"agent_id": "agent_other"},
                {"branch_id": "branch_other"}, {"version_id": "agtvrsn_other"},
                {"environment": "production"}, {"environment": None},
            ):
                get.return_value.json.return_value = self.payload(**change)
                with self.assertRaises(RealtimeVoiceUnavailable):
                    read_terminal_receipt("conv_test")

    @patch("sync_ai.realtime_voice_receipt.requests.get")
    def test_duration_cost_and_failure_metadata_must_be_valid(self, get):
        get.return_value = Mock(status_code=200)
        with patch.dict("os.environ", self.env, clear=True):
            for metadata in (None, {}, {"call_duration_secs": 181, "cost_fiat": 1},
                {"call_duration_secs": True, "cost_fiat": 1},
                {"call_duration_secs": 10, "cost_fiat": None},
                {"call_duration_secs": 10, "cost_fiat": True},
                {"call_duration_secs": 10, "cost_fiat": Decimal("NaN")},
                {"call_duration_secs": 10, "cost_fiat": -1}):
                get.return_value.json.return_value = self.payload(metadata=metadata)
                with self.assertRaises(RealtimeVoiceUnavailable):
                    read_terminal_receipt("conv_test")
            get.return_value.json.return_value = self.payload(status="failed",
                metadata={"call_duration_secs": 0, "cost_fiat": 0})
            self.assertEqual(read_terminal_receipt("conv_test").status, "failed")

    @patch("sync_ai.realtime_voice_receipt.requests.get")
    def test_missing_redirect_timeout_and_bad_json_fail_closed(self, get):
        with patch.dict("os.environ", self.env, clear=True):
            for status in (302, 404, 429, 500):
                get.return_value = Mock(status_code=status)
                with self.assertRaises(RealtimeVoiceUnavailable):
                    read_terminal_receipt("conv_test")
            get.return_value = Mock(status_code=200)
            get.return_value.json.side_effect = ValueError("synthetic-secret")
            with self.assertRaises(RealtimeVoiceUnavailable) as err:
                read_terminal_receipt("conv_test")
            self.assertNotIn("synthetic-secret", str(err.exception))
            get.side_effect = requests.Timeout("synthetic-secret")
            with self.assertRaises(RealtimeVoiceUnavailable):
                read_terminal_receipt("conv_test")
