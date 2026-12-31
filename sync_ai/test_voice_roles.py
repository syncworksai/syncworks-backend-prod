"""Role voice routing tests; no network requests or paid synthesis."""
from unittest.mock import Mock, patch
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase
from .voice import configured_voice_id, SyncVoiceConfigurationError, synthesize_sync_voice

BASE = "/api/v1/sync-ai/voice/"

class VoiceRoleTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="voice-role-test", email="voicerole@example.com", password="pass12345")
        self.client.force_authenticate(self.user)

    def test_role_config_reads_from_environment(self):
        with patch.dict("os.environ", {
            "ELEVENLABS_SYNC_VOICE_ID": "sync-test-id",
            "ELEVENLABS_FORGE_VOICE_ID": "forge-test-id",
            "ELEVENLABS_GEMMA_VOICE_ID": "gemma-test-id",
            "ELEVENLABS_HEALTH_VOICE_ID": "health-test-id",
        }):
            self.assertEqual(configured_voice_id("forge"), "forge-test-id")
            self.assertEqual(configured_voice_id("female_assistant"), "gemma-test-id")
            self.assertEqual(configured_voice_id("health"), "health-test-id")

    def test_missing_specialist_voice_does_not_use_wrong_voice(self):
        with patch.dict("os.environ", {"ELEVENLABS_GEMMA_VOICE_ID": "", "ELEVENLABS_API_KEY": "dummy"}):
            self.assertEqual(configured_voice_id("female_assistant"), "")
            with self.assertRaises(SyncVoiceConfigurationError):
                synthesize_sync_voice("Hello", role="female_assistant")

    def test_invalid_role_rejected_without_provider_call(self):
        result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "unknown"}, format="json")
        self.assertEqual(result.status_code, 400)

    def test_status_reports_profiles_without_secret_key(self):
        result = self.client.get(BASE + "status/")
        self.assertEqual(result.status_code, 200)
        self.assertIn("forge", result.data["roles"])
        self.assertIn("female_assistant", result.data["roles"])
        self.assertIn("health", result.data["roles"])
        self.assertNotIn("api_key", result.data)

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_health_alias_cannot_generate_paid_voice_even_for_entitled_user(self, synthesize):
        from customer_health.models import CustomerHealthProfile
        CustomerHealthProfile.objects.create(user=self.user, profile_json={"health_ai_subscription_active": True})
        for configured in (False, True):
            with override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=configured):
                result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "health"}, format="json")
                self.assertEqual(result.status_code, 403)
                self.assertEqual(result.data["code"], "health_voice_requires_metered_route")
        synthesize.assert_not_called()

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_sydney_role_is_not_changed_by_health_boundary(self, synthesize):
        founder = get_user_model().objects.create_user(username="voice-founder", email="jacoblord7@outlook.com")
        self.client.force_authenticate(founder)
        synthesize.return_value = Mock(content=b"synthetic-audio", content_type="audio/mpeg",
                                      request_id="test", character_cost=1, voice_id="test", model_id="test")
        with override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=False):
            result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "founder_chief"}, format="json")
        self.assertEqual(result.status_code, 200)
        synthesize.assert_called_once_with("Hello", role="founder_chief")
