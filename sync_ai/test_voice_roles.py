"""Role voice routing tests; no network requests or paid synthesis."""
from unittest.mock import patch
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase
from .voice import configured_voice_id, SyncVoiceConfigurationError, synthesize_sync_voice

BASE = "/api/v1/sync-ai/voice/"

class VoiceRoleTests(APITestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user(username="voice-role-test", email="voicerole@example.com", password="pass12345")
        self.user.email_verified = False
        self.user.save(update_fields=["email_verified"])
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
        self.assertFalse(result.data["roles"]["female_assistant"]["configured"])
        self.assertNotIn("founder_chief", result.data["roles"])

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_unentitled_sydney_voice_denies_before_provider(self, synthesize):
        self.user.email_verified = True
        self.user.save(update_fields=["email_verified"])
        with patch.dict("os.environ", {
            "SYNC_ASSISTANT_TEST_EMAILS": "",
            "SYNC_JARVIS_TEST_EMAILS": "",
            "ELEVENLABS_API_KEY": "dummy",
            "ELEVENLABS_GEMMA_VOICE_ID": "gemma-test-id",
        }):
            status = self.client.get(BASE + "status/")
            self.assertFalse(status.data["roles"]["female_assistant"]["configured"])
            result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "female_assistant"}, format="json")
            self.assertEqual(result.status_code, 403)
        synthesize.assert_not_called()

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_verified_exemption_matches_sydney_voice_status_and_admission(self, synthesize):
        from .voice import SyncVoiceAudio
        synthesize.return_value = SyncVoiceAudio(b"fixture", "audio/mpeg", "gemma-test-id", "fixture-model", "fixture-receipt", "5")
        with patch.dict("os.environ", {
            "SYNC_ASSISTANT_TEST_EMAILS": self.user.email,
            "ELEVENLABS_API_KEY": "dummy",
            "ELEVENLABS_GEMMA_VOICE_ID": "gemma-test-id",
        }):
            self.assertEqual(self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "female_assistant"}, format="json").status_code, 403)
            synthesize.assert_not_called()
            self.user.email_verified = True
            self.user.save(update_fields=["email_verified"])
            status = self.client.get(BASE + "status/")
            self.assertTrue(status.data["roles"]["female_assistant"]["configured"])
            result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": "female_assistant"}, format="json")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.content, b"fixture")
            synthesize.assert_called_once_with("Hello", role="female_assistant")

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_founder_email_alone_does_not_enable_any_private_voice(self, synthesize):
        from .founder_access import PILOT_EMAIL
        self.user.email = PILOT_EMAIL
        self.user.email_verified = True
        self.user.save(update_fields=["email", "email_verified"])
        with override_settings(FREELANCE_PILOT_USER_ID="not-the-owner"):
            with patch.dict("os.environ", {"SYNC_ASSISTANT_TEST_EMAILS": PILOT_EMAIL, "ELEVENLABS_API_KEY": "dummy", "ELEVENLABS_GEMMA_VOICE_ID": "gemma-test-id"}):
                status = self.client.get(BASE + "status/")
                self.assertFalse(status.data["roles"]["female_assistant"]["configured"])
                self.assertNotIn("founder_chief", status.data["roles"])
                for role in ("female_assistant", "founder_chief", "founder_inbox", "founder_property", "founder_qa", "founder_finance", "founder_piper"):
                    result = self.client.post(BASE + "synthesize/", {"text": "Hello", "role": role}, format="json")
                    self.assertEqual(result.status_code, 403, role)
        synthesize.assert_not_called()

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_pinned_verified_active_founder_preserves_voice_access(self, synthesize):
        from .founder_access import PILOT_EMAIL
        from .voice import SyncVoiceAudio
        self.user.email = PILOT_EMAIL
        self.user.email_verified = True
        self.user.save(update_fields=["email", "email_verified"])
        synthesize.return_value = SyncVoiceAudio(b"fixture", "audio/mpeg", "founder-test-id", "fixture-model", "fixture-receipt", "5")
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.user.pk)):
            with patch.dict("os.environ", {"ELEVENLABS_API_KEY":"dummy", "ELEVENLABS_FOUNDER_CHIEF_VOICE_ID":"founder-test-id", "ELEVENLABS_GEMMA_VOICE_ID":"gemma-test-id"}):
                status = self.client.get(BASE + "status/")
                self.assertTrue(status.data["roles"]["founder_chief"]["configured"])
                self.assertTrue(status.data["roles"]["female_assistant"]["configured"])
                result = self.client.post(BASE + "synthesize/", {"text":"Hello","role":"founder_chief"}, format="json")
                self.assertEqual(result.status_code, 200)
                synthesize.assert_called_once_with("Hello", role="founder_chief")
                self.user.is_active = False
                self.user.save(update_fields=["is_active"])
                result = self.client.post(BASE + "synthesize/", {"text":"Hello","role":"founder_chief"}, format="json")
                self.assertEqual(result.status_code, 403)
                self.assertEqual(synthesize.call_count, 1)

    @patch("sync_ai.voice_views.synthesize_sync_voice")
    def test_live_verified_paid_evidence_admits_then_revocation_denies(self, synthesize):
        from django.utils import timezone
        from user_accounts.models.stripe_webhook_event import StripeWebhookEvent
        from .sydney_bubble_access import record_subscription_evidence
        from .voice import SyncVoiceAudio

        self.user.email_verified = True
        self.user.save(update_fields=["email_verified"])
        synthesize.return_value = SyncVoiceAudio(b"fixture", "audio/mpeg", "gemma-test-id", "fixture-model", "fixture-receipt", "5")
        now = int(timezone.now().timestamp())
        def receipt(eid, event_type, created, status):
            event = {"id":eid,"created":created,"type":event_type,"livemode":True,"data":{"object":{
                "id":"sub_voice_fixture","status":status,"current_period_end":now+3600,
                "metadata":{"sync_product":"ASSISTANT","user_id":str(self.user.pk),"jarvis_plan":"PERSONAL","price_id":"price_sydney_fixture"},
                "items":{"data":[{"price":{"id":"price_sydney_fixture"}}]},
            }}}
            StripeWebhookEvent.objects.create(stripe_event_id=eid,endpoint="sync_assistant",event_type=event_type,livemode=True,status=StripeWebhookEvent.Status.PROCESSED)
            record_subscription_evidence(event,self.user,"price_sydney_fixture")

        with patch.dict("os.environ", {"SYNC_ASSISTANT_TEST_EMAILS":"", "SYNC_JARVIS_TEST_EMAILS":"", "ELEVENLABS_API_KEY":"dummy", "ELEVENLABS_GEMMA_VOICE_ID":"gemma-test-id"}):
            receipt("evt_voice_fixture_active", "customer.subscription.updated", now-20, "active")
            self.assertTrue(self.client.get(BASE+"status/").data["roles"]["female_assistant"]["configured"])
            self.assertEqual(self.client.post(BASE+"synthesize/", {"text":"Hello","role":"female_assistant"}, format="json").status_code, 200)
            other = get_user_model().objects.create_user(username="voice-other", email="voice-other@example.com", password="pass12345")
            other.email_verified = True
            other.save(update_fields=["email_verified"])
            self.client.force_authenticate(other)
            self.assertEqual(self.client.post(BASE+"synthesize/", {"text":"Hello","role":"female_assistant"}, format="json").status_code, 403)
            self.client.force_authenticate(self.user)
            receipt("evt_voice_fixture_cancel", "customer.subscription.deleted", now-10, "canceled")
            self.assertFalse(self.client.get(BASE+"status/").data["roles"]["female_assistant"]["configured"])
            self.assertEqual(self.client.post(BASE+"synthesize/", {"text":"Hello","role":"female_assistant"}, format="json").status_code, 403)
        synthesize.assert_called_once_with("Hello", role="female_assistant")
