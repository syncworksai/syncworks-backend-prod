from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from user_accounts.models.customer_settings import CustomerSettings

from .models import CustomerHealthProfile


@override_settings(
    HEALTH_LIFETIME_ACCESS_CODE="SWFIT26"
)
class CustomerHealthProfileTests(TestCase):
    def setUp(self):
        User = get_user_model()

        self.user = User.objects.create_user(
            username="health-user",
            email="health-user@example.com",
            password="testpass123",
        )

        self.token = Token.objects.create(
            user=self.user
        )

        self.client = APIClient()

        self.client.credentials(
            HTTP_AUTHORIZATION=(
                f"Token {self.token.key}"
            )
        )

    def test_get_me_creates_profile(self):
        response = self.client.get(
            "/api/v1/customer-health/me/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            CustomerHealthProfile.objects.count(),
            1,
        )
        self.assertEqual(
            response.data["profile_json"],
            {},
        )
        self.assertEqual(
            response.data["workouts_json"],
            [],
        )

    def test_patch_me_updates_health_data(self):
        payload = {
            "profile_json": {
                "primary_goal": "Strength",
                "training_days": "4",
            },
            "snapshot_json": {
                "readiness": "Ready",
                "steps": "6500",
            },
            "workouts_json": [
                {
                    "id": "w-1",
                    "name": "Strength Day A",
                }
            ],
            "history_json": [
                {
                    "id": "h-1",
                    "workout_name": "Strength Day A",
                }
            ],
            "progress_json": [
                {
                    "id": "p-1",
                    "weight": "210",
                }
            ],
            "devices_json": [
                {
                    "id": "apple-health",
                    "status": "Manual tracking active",
                }
            ],
        }

        response = self.client.patch(
            "/api/v1/customer-health/me/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.data["profile_json"][
                "primary_goal"
            ],
            "Strength",
        )

        self.assertEqual(
            response.data["snapshot_json"][
                "readiness"
            ],
            "Ready",
        )

        self.assertEqual(
            response.data["workouts_json"][0][
                "name"
            ],
            "Strength Day A",
        )

    def test_requires_authentication(self):
        anon = APIClient()

        response = anon.get(
            "/api/v1/customer-health/me/"
        )

        self.assertEqual(response.status_code, 401)

    def test_redeem_health_access_code(self):
        response = self.client.post(
            (
                "/api/v1/customer-health/"
                "redeem-access-code/"
            ),
            {
                "code": "SWFIT26",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["valid"])
        self.assertTrue(
            response.data["health_access"]
        )
        self.assertTrue(
            response.data["lifetime_access"]
        )

        customer_settings = (
            CustomerSettings.objects.get(
                user=self.user
            )
        )

        self.assertTrue(
            customer_settings.health_access
        )
        self.assertTrue(
            customer_settings.health_fitness_enabled
        )
        self.assertIsNone(
            customer_settings.health_until
        )

        entitlements = (
            customer_settings.entitlements_payload()
        )

        self.assertTrue(
            entitlements["health_access"]
        )
        self.assertIsNone(
            entitlements["health_until"]
        )
        self.assertFalse(
            entitlements["finance_access"]
        )

    def test_invalid_health_access_code(self):
        response = self.client.post(
            (
                "/api/v1/customer-health/"
                "redeem-access-code/"
            ),
            {
                "code": "WRONG-CODE",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["valid"])

        customer_settings = (
            CustomerSettings.objects.filter(
                user=self.user
            ).first()
        )

        if customer_settings:
            self.assertFalse(
                customer_settings.health_access
            )

    def test_health_code_requires_authentication(self):
        anon = APIClient()

        response = anon.post(
            (
                "/api/v1/customer-health/"
                "redeem-access-code/"
            ),
            {
                "code": "SWFIT26",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 401)

    def test_profile_patch_cannot_grant_or_remove_ai_entitlements(self):
        profile = CustomerHealthProfile.objects.create(
            user=self.user, profile_json={"health_ai_subscription_active": False,
                                         "health_ai_complimentary_access": True}
        )
        response = self.client.patch("/api/v1/customer-health/me/", {
            "profile_json": {"primary_goal": "Strength",
                             "health_ai_subscription_active": True,
                             "health_ai_promo_redeemed": True}
        }, format="json")
        self.assertEqual(response.status_code, 200)
        profile.refresh_from_db()
        self.assertFalse(profile.profile_json["health_ai_subscription_active"])
        self.assertTrue(profile.profile_json["health_ai_complimentary_access"])
        self.assertNotIn("health_ai_promo_redeemed", profile.profile_json)
        self.assertEqual(profile.profile_json["primary_goal"], "Strength")

    def test_profile_patch_rejects_non_object_without_erasing_entitlements(self):
        profile = CustomerHealthProfile.objects.create(
            user=self.user, profile_json={"health_ai_subscription_active": True}
        )
        response = self.client.patch("/api/v1/customer-health/me/", {
            "profile_json": []
        }, format="json")
        self.assertEqual(response.status_code, 400)
        profile.refresh_from_db()
        self.assertTrue(profile.profile_json["health_ai_subscription_active"])


    def test_nutrition_ai_requires_entitlement_before_provider_call(self):
        from unittest.mock import patch
        with patch("customer_health.views.requests.post") as provider:
            response = self.client.post("/api/v1/customer-health/nutrition/analyze/",
                                        {"description": "Chicken and rice"}, format="json")
        self.assertEqual(response.status_code, 402)
        self.assertEqual(response.data["code"], "health_ai_upgrade_required")
        provider.assert_not_called()
