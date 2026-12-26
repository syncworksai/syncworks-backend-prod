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

    def test_approved_workout_append_is_atomic_and_does_not_touch_existing_calendar(self):
        from personal_calendar.models import PersonalCalendarEvent
        from .calendar_sync import sync_health_plan_to_calendar
        old = {"id":"old","ymd":"2027-01-04","time":"09:00","workout_name":"Existing workout","status":"Planned","exercises":[{"name":"Row"}]}
        profile = CustomerHealthProfile.objects.create(user=self.user, snapshot_json={"week_plan":[old],"_active_workout":{"session":{"id":"active"}}})
        sync_health_plan_to_calendar(profile)
        event = PersonalCalendarEvent.objects.get(owner=self.user,external_event_id="old")
        event.title = "Manually retained title"
        event.save(update_fields=["title"])
        new = {"id":"approved-a","ymd":"2027-01-05","time":"09:00","duration_minutes":30,"workout_name":"Reviewed strength","exercises":[{"id":"e","name":"Row","sets":2,"reps":"8-10","set_logs":[{"actual_reps":999}],"completed":True}]}
        payload={"approve_workout_plan":{"plan_id":"reviewed-a","workouts":[new]}}
        response=self.client.patch("/api/v1/customer-health/me/",payload,format="json")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data["execution_receipt"]["verified_workout_ids"],["approved-a"])
        profile.refresh_from_db()
        self.assertEqual(profile.snapshot_json["_active_workout"]["session"]["id"],"active")
        self.assertEqual(profile.snapshot_json["week_plan"][0],old)
        self.assertEqual(profile.snapshot_json["week_plan"][1]["exercises"][0]["set_logs"],[])
        event.refresh_from_db()
        self.assertEqual(event.title,"Manually retained title")
        replay=self.client.patch("/api/v1/customer-health/me/",payload,format="json")
        self.assertTrue(replay.data["execution_receipt"]["replayed"])
        conflict=self.client.patch("/api/v1/customer-health/me/",{"approve_workout_plan":{"plan_id":"reviewed-b","workouts":[{**new,"id":"conflict"}]}},format="json")
        self.assertEqual(conflict.status_code,409)
        # An already queued generic autosave lacking the new row cannot remove it.
        stale=self.client.patch("/api/v1/customer-health/me/",{"snapshot_json":{"week_plan":[old]}},format="json")
        self.assertEqual(stale.status_code,200)
        profile.refresh_from_db()
        self.assertEqual({r["id"] for r in profile.snapshot_json["week_plan"]},{"old","approved-a"})
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=self.user, external_event_id="approved-a",status="ACTIVE").count(),1)
    def test_approved_workout_scope_and_conflict_fail_closed(self):
        from personal_calendar.models import PersonalCalendarEvent
        other=get_user_model().objects.create_user(username="other-plan-user",email="other-plan@example.com")
        CustomerHealthProfile.objects.create(user=other,snapshot_json={"week_plan":[{"id":"other-plan","ymd":"2027-01-05","workout_name":"Private"}]})
        row={"id":"new-local","ymd":"2027-01-05","time":"09:00","duration_minutes":30,"workout_name":"My workout","exercises":[{"name":"Row"}]}
        bad=self.client.patch("/api/v1/customer-health/me/",{"approve_workout_plan":{"plan_id":"a","workouts":[{**row,"time":"not-a-time"}]}},format="json")
        self.assertEqual(bad.status_code,400)
        anon=APIClient().patch("/api/v1/customer-health/me/",{"approve_workout_plan":{"plan_id":"a","workouts":[row]}},format="json")
        self.assertEqual(anon.status_code,401)
        good=self.client.patch("/api/v1/customer-health/me/",{"approve_workout_plan":{"plan_id":"a","workouts":[row]}},format="json")
        self.assertEqual(good.status_code,200)
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=other).count(),0)
        self.assertEqual(CustomerHealthProfile.objects.get(user=other).snapshot_json["week_plan"][0]["id"],"other-plan")


class HealthUsageBudgetTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.user = get_user_model().objects.create_user(username="budget-user", email="budget@example.com")
        now = timezone.now()
        self.period = {"period_start": now - timedelta(days=1), "period_end": now + timedelta(days=29)}

    def reserve(self, channel, amount, request_id=None, **period):
        from uuid import uuid4
        from .usage_budget import reserve_usage
        return reserve_usage(user=self.user, request_id=request_id or uuid4(), channel=channel,
                             maximum_micros=amount, **(period or self.period))

    def test_combined_cap(self):
        from .usage_budget import UsageDenied
        self.reserve("ai", 1_500_000)
        self.reserve("speech", 500_000)
        with self.assertRaises(UsageDenied):
            self.reserve("speech", 1)

    def test_replay_and_settlement(self):
        from uuid import uuid4
        from .usage_budget import settle_usage, UsageDenied
        from .models import HealthUsagePeriod
        key = uuid4()
        self.assertTrue(self.reserve("speech", 500_000, key)[1])
        self.assertFalse(self.reserve("speech", 500_000, key)[1])
        settle_usage(user=self.user, request_id=key, actual_micros=200_000)
        settle_usage(user=self.user, request_id=key, actual_micros=200_000)
        self.assertEqual(HealthUsagePeriod.objects.get(user=self.user).speech_micros, 200_000)
        with self.assertRaises(UsageDenied):
            settle_usage(user=self.user, request_id=key, actual_micros=0)

    def test_invalid_price_and_overlapping_period(self):
        from datetime import timedelta
        from .usage_budget import UsageDenied
        with self.assertRaises(UsageDenied):
            self.reserve("ai", 0)
        self.reserve("ai", 1)
        with self.assertRaises(UsageDenied):
            self.reserve("ai", 1, period_start=self.period["period_start"]-timedelta(days=1),
                         period_end=self.period["period_end"])


    def test_usage_status_unknown_and_thresholds(self):
        from .usage_budget import usage_status
        self.assertIsNone(usage_status(self.user)["remaining_micros"])
        self.reserve("ai", 1_400_000)
        self.reserve("speech", 200_000)
        result = usage_status(self.user)
        self.assertEqual(result["warning_threshold"], 80)
        self.assertEqual(result["remaining_micros"], 400_000)
        self.assertFalse(result["enforcement_active"])
        self.reserve("speech", 200_000)
        self.assertEqual(usage_status(self.user)["warning_threshold"], 90)
        self.reserve("ai", 200_000)
        self.assertEqual(usage_status(self.user)["warning_threshold"], 100)
        other = get_user_model().objects.create_user(username="budget-other", email="budget-other@example.com")
        self.assertIsNone(usage_status(other)["remaining_micros"])


    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True)
    def test_provider_preflight_requires_verified_period(self):
        from .provider_budget import preflight
        from .usage_budget import UsageDenied
        with self.assertRaises(UsageDenied):
            preflight(self.user, "speech", model="test", text="hello")

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
                       HEALTH_SPEECH_MICROS_PER_UTF8_BYTE={"test": 100})
    def test_provider_preflight_reserves_speech_and_rejects_unknown_price(self):
        from .provider_budget import preflight
        from .usage_budget import UsageDenied
        profile, _ = CustomerHealthProfile.objects.get_or_create(user=self.user)
        profile.profile_json = {"health_ai_period_verified": True,
            "health_ai_period_start": self.period["period_start"].isoformat(),
            "health_ai_period_end": self.period["period_end"].isoformat()}
        profile.save(update_fields=["profile_json"])
        reservation = preflight(self.user, "speech", model="test", text="hello")
        self.assertEqual(reservation.reserved_micros, 500)
        with self.assertRaises(UsageDenied):
            preflight(self.user, "speech", model="unknown", text="hello")

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=False)
    def test_provider_preflight_migration_disabled(self):
        from .provider_budget import preflight
        self.assertIsNone(preflight(self.user, "speech", model="test", text="hello"))
