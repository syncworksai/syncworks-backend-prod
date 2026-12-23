from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from sync_ai.realtime_voice import (
    RealtimeVoiceUnavailable,
    TOKEN_URL,
    mint_sandbox_sydney_credential,
)


class RealtimeTransportTests(TestCase):
    env = {
        "SYNCVOICE_SANDBOX_ENABLED": "true",
        "ELEVENLABS_API_KEY": "synthetic-secret",
        "SYNCVOICE_SANDBOX_SYDNEY_AGENT_ID": "agent_test",
        "SYNCVOICE_SANDBOX_SYDNEY_BRANCH_ID": "branch_test",
        "SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID": "agtvrsn_test",
    }

    @patch("sync_ai.realtime_voice.requests.get")
    def test_default_off_and_missing_config_never_call_provider(self, get):
        for env in ({}, {"SYNCVOICE_SANDBOX_ENABLED": "true"},
                    {**self.env, "SYNCVOICE_SANDBOX_SYDNEY_BRANCH_ID": ""},
                    {**self.env, "SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID": ""}):
            with patch.dict("os.environ", env, clear=True):
                with self.assertRaises(RealtimeVoiceUnavailable):
                    mint_sandbox_sydney_credential()
        get.assert_not_called()

    @patch("sync_ai.realtime_voice.requests.get")
    def test_fixed_private_staging_target_and_secret_safe_repr(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {
            "token": "synthetic-session-token", "conversation_id": "conv_test",
            "unused": "synthetic-secret",
        }
        with patch.dict("os.environ", self.env, clear=True):
            result = mint_sandbox_sydney_credential()
        self.assertEqual(result.conversation_id, "conv_test")
        self.assertEqual(result.token, "synthetic-session-token")
        self.assertNotIn(result.token, repr(result))
        get.assert_called_once_with(
            TOKEN_URL,
            params={"agent_id": "agent_test", "branch_id": "branch_test", "version_id": "agtvrsn_test", "environment": "staging"},
            headers={"xi-api-key": "synthetic-secret", "Accept": "application/json"},
            timeout=(3, 10), allow_redirects=False,
        )

    @patch("sync_ai.realtime_voice.requests.get")
    def test_invalid_payload_and_upstream_errors_fail_closed(self, get):
        with patch.dict("os.environ", self.env, clear=True):
            for code, payload in ((302, {}), (429, {}), (200, []),
                                  (200, {"token": "x"}), (200, {"token": "", "conversation_id": "x"})):
                get.return_value = Mock(status_code=code)
                get.return_value.json.return_value = payload
                with self.assertRaises(RealtimeVoiceUnavailable):
                    mint_sandbox_sydney_credential()
            get.return_value = Mock(status_code=200)
            get.return_value.json.side_effect = ValueError("synthetic-secret")
            with self.assertRaises(RealtimeVoiceUnavailable) as error:
                mint_sandbox_sydney_credential()
            self.assertNotIn("synthetic-secret", str(error.exception))
            get.side_effect = requests.Timeout("synthetic-secret")
            with self.assertRaises(RealtimeVoiceUnavailable) as error:
                mint_sandbox_sydney_credential()
            self.assertNotIn("synthetic-secret", str(error.exception))
