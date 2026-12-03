from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from sync_ai.jarvis_product_views import UserJarvisProfileView


class ProfileBillingBoundaryTests(TestCase):
    def test_profile_cannot_set_paid_plan(self):
        request = SimpleNamespace(data={"plan": "EXECUTIVE"}, user=object())
        with patch("sync_ai.jarvis_product_views.save_profile") as save:
            response = UserJarvisProfileView().patch(request)
        self.assertEqual(response.status_code, 400)
        save.assert_not_called()

    def test_normal_preferences_still_save(self):
        request = SimpleNamespace(data={"wake_time": "06:00"}, user=object())
        with patch("sync_ai.jarvis_product_views.save_profile") as save, patch("sync_ai.jarvis_product_views.AuditLog.objects.create"), patch("sync_ai.jarvis_product_views.product_payload", return_value={}):
            response = UserJarvisProfileView().patch(request)
        self.assertEqual(response.status_code, 200)
        save.assert_called_once_with(request.user, request.data)
