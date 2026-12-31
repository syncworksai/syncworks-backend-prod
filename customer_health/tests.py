from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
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
    def test_provider_preflight_migration_disabled_fails_closed(self):
        from .provider_budget import preflight
        from .usage_budget import UsageDenied
        from .models import HealthUsageReservation
        with self.assertRaises(UsageDenied):
            preflight(self.user, "speech", model="test", text="hello")
        self.assertFalse(HealthUsageReservation.objects.exists())



@override_settings(OPENAI_API_KEY="synthetic-no-network", OPENAI_HEALTH_COACH_MODEL="test-health-model",
                   OPENAI_NUTRITION_MODEL="test-health-model", ELEVENLABS_API_KEY="synthetic-no-network",
                   ELEVENLABS_HEALTH_VOICE_ID="test-health-voice", ELEVENLABS_MODEL_ID="test-health-speech")
class HealthPaidProviderBoundaryTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.user = get_user_model().objects.create_user(username="paid-health-boundary", email="boundary@example.com")
        now = timezone.now()
        self.period = {"period_start": now - timedelta(days=1), "period_end": now + timedelta(days=29)}
        self.profile = CustomerHealthProfile.objects.create(user=self.user, profile_json={
            "health_ai_subscription_active": True,
            "health_ai_period_verified": True,
            "health_ai_period_start": self.period["period_start"].isoformat(),
            "health_ai_period_end": self.period["period_end"].isoformat(),
        })
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.requests = [
            ("/api/v1/customer-health/coach/chat/", {"user_text": "How should I warm up?"}),
            ("/api/v1/customer-health/nutrition/analyze/", {"description": "Chicken and rice"}),
            ("/api/v1/customer-health/voice/speak/", {"text": "A gentle cue.", "voice_key": "sync_fitness_coach", "event_type": "voice_preview", "energy": "balanced"}),
        ]

    def assert_all_provider_paths_blocked(self, expected_status=403):
        from unittest.mock import patch
        # Both Health views use this same requests module; every network attempt
        # on these paths is replaced by the mock and must remain uncalled.
        with patch("customer_health.views.requests.post") as provider:
            for url, payload in self.requests:
                response = self.client.post(url, payload, format="json")
                self.assertEqual(response.status_code, expected_status, response.data)
                if expected_status == 403:
                    self.assertEqual(response.data["code"], "health_usage_unavailable")
            provider.assert_not_called()

    def test_absent_off_and_non_boolean_flags_do_not_send(self):
        from .models import HealthUsageReservation
        # Production intentionally has no setting to authorize paid usage yet.
        self.assert_all_provider_paths_blocked()
        for flag in (False, None, "false", "true", 1):
            with override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=flag):
                self.assert_all_provider_paths_blocked()
        self.assertFalse(HealthUsageReservation.objects.exists())
        response = self.client.get("/api/v1/customer-health/ai/status/")
        self.assertFalse(response.data["fitness_ai_available"])
        self.assertFalse(response.data["nutrition_ai_available"])

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
        HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS=0,
        HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_SPEECH_MICROS_PER_UTF8_BYTE={"test-health-speech": 100})
    def test_founder_owner_access_cannot_bypass_unverified_period(self):
        founder=get_user_model().objects.create_user(username="health-budget-founder",
                                                      email="jacoblord7@outlook.com", email_verified=True)
        self.client.force_authenticate(founder)
        self.assert_all_provider_paths_blocked()

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True)
    def test_unknown_rates_do_not_send(self):
        from .models import HealthUsageReservation
        self.assert_all_provider_paths_blocked()
        self.assertFalse(HealthUsageReservation.objects.exists())

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
        HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS=0,
        HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN={"test-health-model": 0},
        HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_SPEECH_MICROS_PER_UTF8_BYTE={"test-health-speech": -1})
    def test_invalid_rates_do_not_send(self):
        self.assert_all_provider_paths_blocked()

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True)
    def test_invalid_entitlements_do_not_send(self):
        self.profile.profile_json.update(health_ai_subscription_active="false",
                                         health_ai_complimentary_access=1,
                                         health_ai_promo_redeemed="yes")
        self.profile.save(update_fields=["profile_json"])
        self.assert_all_provider_paths_blocked(expected_status=402)

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
        HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS=0,
        HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_SPEECH_MICROS_PER_UTF8_BYTE={"test-health-speech": 100})
    def test_absent_authoritative_period_blocks_all_provider_paths(self):
        self.profile.profile_json.pop("health_ai_period_verified")
        self.profile.save(update_fields=["profile_json"])
        self.assert_all_provider_paths_blocked()

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
        HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS=0,
        HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_SPEECH_MICROS_PER_UTF8_BYTE={"test-health-speech": 100})
    def test_owner_exhaustion_shuts_off_both_channels_before_provider(self):
        from uuid import uuid4
        from .usage_budget import reserve_usage, INCLUDED_MICROS
        reserve_usage(user=self.user, request_id=uuid4(), channel="ai",
                      maximum_micros=INCLUDED_MICROS, **self.period)
        self.assert_all_provider_paths_blocked()
        status = self.client.get("/api/v1/customer-health/ai/status/")
        self.assertFalse(status.data["fitness_ai_available"])
        self.assertFalse(status.data["nutrition_ai_available"])
        self.assertEqual(status.data["included_usage"]["remaining_micros"], 0)

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
        HEALTH_OPENAI_INPUT_OVERHEAD_TOKENS=100,
        HEALTH_OPENAI_INPUT_MICROS_PER_TOKEN={"test-health-model": 1},
        HEALTH_OPENAI_OUTPUT_MICROS_PER_TOKEN={"test-health-model": 4})
    def test_provider_error_retains_reservation_and_truthful_usage(self):
        from unittest.mock import patch
        import requests
        from .models import HealthUsagePeriod, HealthUsageReservation
        with patch("customer_health.views.requests.post", side_effect=requests.RequestException("synthetic")) as provider:
            response = self.client.post(*self.requests[0], format="json")
            self.assertEqual(response.status_code, 503)
            provider.assert_called_once()
        reservation = HealthUsageReservation.objects.get(period__user=self.user)
        self.assertGreater(reservation.reserved_micros, 0)
        self.assertIsNone(reservation.settled_micros)
        self.assertEqual(HealthUsagePeriod.objects.get(user=self.user).ai_micros, reservation.reserved_micros)
        self.assertTrue(self.client.get("/api/v1/customer-health/ai/status/").data["included_usage"]["enforcement_active"])

    @override_settings(HEALTH_PROVIDER_BUDGET_ENFORCEMENT=False)
    def test_reviewed_workout_calendar_brief_is_free_and_owner_scoped(self):
        from datetime import datetime, timezone as utc
        from unittest.mock import patch
        from personal_calendar.models import PersonalCalendarEvent
        from sync_ai.sydney_quick_read import saved_daily_brief
        from .models import HealthUsageReservation
        other = get_user_model().objects.create_user(username="other-brief", email="other-brief@example.com")
        self.profile.profile_json["timezone"] = "America/Chicago"
        self.profile.save(update_fields=["profile_json"])
        plan={"approve_workout_plan":{"plan_id":"reviewed-brief","workouts":[{
            "id":"approved-brief","ymd":"2027-01-02","time":"10:00",
            "workout_name":"Reviewed strength for Sydney","duration_minutes":30,"exercises":[{"name":"Row"}]}]}}
        instant=datetime(2027,1,2,13,0,tzinfo=utc.utc)
        with patch("django.utils.timezone.now", return_value=instant), patch("requests.post") as provider:
            self.assertEqual(self.client.patch("/api/v1/customer-health/me/", plan, format="json").status_code, 200)
            replay=self.client.patch("/api/v1/customer-health/me/", plan, format="json")
            self.assertTrue(replay.data["execution_receipt"]["replayed"])
            owner_brief=saved_daily_brief(self.user, "America/Chicago")
            other_brief=saved_daily_brief(other, "America/Chicago")
            self.assertIn("Reviewed strength for Sydney", owner_brief["message"])
            self.assertNotIn("Reviewed strength for Sydney", other_brief["message"])
            provider.assert_not_called()
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=self.user, source="HEALTH", external_event_id="approved-brief").count(), 1)
        self.assertFalse(HealthUsageReservation.objects.exists())


class HealthUsageConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_text_and_speech_share_one_cap(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import timedelta
        from threading import Barrier
        from uuid import uuid4
        from django.db import close_old_connections
        from django.utils import timezone
        from .models import HealthUsagePeriod, HealthUsageReservation
        from .usage_budget import UsageDenied, reserve_usage
        user = get_user_model().objects.create_user(username="parallel-health")
        CustomerHealthProfile.objects.create(user=user)
        now=timezone.now()
        bounds={"period_start": now-timedelta(days=1), "period_end":now+timedelta(days=29)}
        barrier=Barrier(2)

        def reserve(channel):
            close_old_connections()
            try:
                actor=get_user_model().objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                reserve_usage(user=actor, request_id=uuid4(), channel=channel,
                              maximum_micros=1_200_000, **bounds)
                return "reserved"
            except UsageDenied:
                return "blocked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(reserve, ("ai", "speech")))
        self.assertCountEqual(results, ["reserved", "blocked"])
        period=HealthUsagePeriod.objects.get(user=user)
        self.assertEqual(period.ai_micros + period.speech_micros, 1_200_000)
        self.assertEqual(HealthUsageReservation.objects.filter(period=period).count(), 1)


class HealthRealtimeVoicePilotTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.user = get_user_model().objects.create_user(
            username="live-coach-owner", email="jacoblord7@outlook.com",
            email_verified=True,
        )
        self.other = get_user_model().objects.create_user(
            username="live-coach-other", email="other@example.com",
            email_verified=True,
        )
        self.settings = override_settings(
            FREELANCE_PILOT_USER_ID=str(self.user.pk),
            HEALTH_REALTIME_PILOT_ENABLED=True,
            HEALTH_REALTIME_PROVIDER_CONTRACT_VERIFIED=True,
            HEALTH_PROVIDER_BUDGET_ENFORCEMENT=True,
            HEALTH_REALTIME_AGENT_ID="agent_mock",
            HEALTH_REALTIME_BRANCH_ID="agtbrch_mock",
            HEALTH_REALTIME_VERSION_ID="agtvrsn_mock",
            HEALTH_REALTIME_MAX_SESSION_MICROS=200000,
        )
        self.settings.enable()
        self.addCleanup(self.settings.disable)
        self.now = timezone.now()
        self.period = {"period_start": self.now-timedelta(days=1), "period_end": self.now+timedelta(days=29)}
        self.profile = CustomerHealthProfile.objects.create(user=self.user, profile_json={
            "health_ai_period_verified": True,
            "health_ai_period_start": self.period["period_start"].isoformat(),
            "health_ai_period_end": self.period["period_end"].isoformat(),
        }, snapshot_json={"_active_workout":{"session":{"id":"active-test","status":"active"}}})
        self.provider = {
            "agent_id":"agent_mock", "branch_id":"agtbrch_mock", "version_id":"agtvrsn_mock",
            "config":{
                "platform_settings.auth":{"enable_auth":True},
                "platform_settings.privacy":{"record_voice":False,"zero_retention_mode":True},
                "platform_settings.call_limits":{"agent_concurrency_limit":1,"daily_limit":2,"bursting_enabled":False},
                "conversation_config.conversation":{"max_duration_seconds":180,"file_input":{"enabled":False},
                    "persistent_sessions":{"enabled":False},"monitoring_enabled":False},
                "conversation_config.agent.prompt":{"tools":[],"tool_ids":[],"mcp_server_ids":[],"native_mcp_server_ids":[],"built_in_tools":{"end_call":{}}},
            },
        }

    def claim(self, **changes):
        from uuid import uuid4
        from .realtime_voice_pilot import CONSENT_VERSION, prepare_private_voice_claim
        values = dict(owner=self.user, session_id="active-test", request_id=str(uuid4()),
                      consent_version=CONSENT_VERSION, provider_snapshot=self.provider)
        values.update(changes)
        return prepare_private_voice_claim(**values)

    def test_readiness_is_authenticated_read_only_and_never_issues_token(self):
        from .models import HealthUsageReservation
        from user_accounts.models import AuditLog
        from .realtime_voice_pilot import CLAIM_ACTION
        url="/api/v1/customer-health/voice/live-readiness/"
        client=APIClient()
        self.assertEqual(client.get(url).status_code, 401)
        client.force_authenticate(user=self.user)
        response=client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["available"])
        self.assertEqual(response.data["status"],"private_pilot_not_activated")
        self.assertNotIn("token",response.data)
        self.assertEqual(response["Cache-Control"],"private, no-store")
        self.assertEqual(client.post(url,{},format="json").status_code,405)
        client.force_authenticate(user=self.other)
        self.assertEqual(client.get(url).data["status"],"not_available")
        self.assertFalse(CustomerHealthProfile.objects.filter(user=self.other).exists())
        self.assertFalse(HealthUsageReservation.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action=CLAIM_ACTION).exists())

    def test_disabled_unverified_and_cross_owner_requests_never_reserve(self):
        from .usage_budget import UsageDenied
        from .models import HealthUsageReservation
        for key in ("HEALTH_REALTIME_PILOT_ENABLED","HEALTH_REALTIME_PROVIDER_CONTRACT_VERIFIED","HEALTH_PROVIDER_BUDGET_ENFORCEMENT"):
            with override_settings(**{key:False}):
                with self.assertRaises(UsageDenied):
                    self.claim()
        for changes in ({"owner":self.other},{"session_id":"stale"},{"consent_version":"old"},{"request_id":"replay"}):
            with self.assertRaises(UsageDenied):
                self.claim(**changes)
        self.assertFalse(HealthUsageReservation.objects.exists())

    def test_current_unsafe_provider_profile_and_version_drift_denied(self):
        from copy import deepcopy
        from .usage_budget import UsageDenied
        from .models import HealthUsageReservation
        cases=[
            ("platform_settings.auth","enable_auth",False),
            ("platform_settings.privacy","record_voice",True),
            ("platform_settings.privacy","zero_retention_mode",False),
            ("platform_settings.call_limits","agent_concurrency_limit",-1),
            ("platform_settings.call_limits","daily_limit",100000),
            ("conversation_config.conversation","max_duration_seconds",600),
            ("conversation_config.conversation","file_input",{"enabled":True}),
            ("conversation_config.agent.prompt","tools",[{"type":"webhook"}]),
        ]
        for scope,key,value in cases:
            config=deepcopy(self.provider)
            config["config"][scope][key]=value
            with self.subTest(scope=scope,key=key):
                with self.assertRaises(UsageDenied):
                    self.claim(provider_snapshot=config)
        with self.assertRaises(UsageDenied):
            self.claim(provider_snapshot={**self.provider,"version_id":"agtvrsn_other"})
        self.assertFalse(HealthUsageReservation.objects.exists())

    def test_reservation_shares_existing_cap_and_ambiguous_claim_blocks_replay(self):
        from .models import HealthUsageReservation, HealthUsagePeriod
        from .usage_budget import reserve_usage, UsageDenied
        from uuid import uuid4
        from user_accounts.models import AuditLog
        from .realtime_voice_pilot import CLAIM_ACTION
        reserve_usage(user=self.user,request_id=uuid4(),channel="ai",maximum_micros=1800000,**self.period)
        key=str(uuid4())
        result=self.claim(request_id=key)
        self.assertEqual(result["state"],"reserved_not_connected")
        self.assertNotIn("token",result)
        self.assertEqual(HealthUsagePeriod.objects.get(user=self.user).speech_micros,200000)
        self.assertEqual(HealthUsageReservation.objects.count(),2)
        with self.assertRaises(UsageDenied):
            self.claim(request_id=key)
        with self.assertRaises(UsageDenied):
            self.claim()
        self.assertEqual(AuditLog.objects.filter(actor=self.user,action=CLAIM_ACTION).count(),1)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.snapshot_json["_active_workout"]["session"]["id"],"active-test")
        self.assertEqual(self.profile.history_json,[])

    def test_missing_period_and_combined_spending_cap_fail_closed(self):
        from .usage_budget import reserve_usage, UsageDenied
        from .models import HealthUsageReservation
        from uuid import uuid4
        original=self.profile.profile_json
        self.profile.profile_json={}
        self.profile.save(update_fields=["profile_json"])
        with self.assertRaises(UsageDenied):
            self.claim()
        self.profile.profile_json=original
        self.profile.save(update_fields=["profile_json"])
        reserve_usage(user=self.user,request_id=uuid4(),channel="ai",maximum_micros=1800001,**self.period)
        with self.assertRaises(UsageDenied):
            self.claim()
        self.assertEqual(HealthUsageReservation.objects.count(),1)


from django.test import TransactionTestCase


class HealthRealtimeVoiceBrokerTests(TransactionTestCase):
    # Existing synthetic private account/active workout and provider pin fixture.
    setUp = HealthRealtimeVoicePilotTests.setUp

    def adapter(self, *, fail_mint=False):
        from .realtime_voice_broker import EphemeralCredential, TerminalReceipt
        snapshot=self.provider
        class Adapter:
            reads=0
            mints=0
            receipts=0
            observed=None
            def read_config(self,pin):
                self.reads+=1
                return snapshot
            def mint_credential(self,pin):
                self.mints+=1
                if fail_mint:
                    raise RuntimeError("unknown provider attempt")
                return EphemeralCredential("conv_synthetic","synthetic-ephemeral-secret")
            def read_terminal_receipt(self,cid,pin):
                self.receipts+=1
                self.observed=(cid,pin)
                return TerminalReceipt(cid,pin,"done",90,100000)
        return Adapter()

    def issue(self,adapter,**changes):
        from uuid import uuid4
        from .realtime_voice_pilot import CONSENT_VERSION
        from .realtime_voice_broker import issue_private_credential
        values={"owner":self.user,"session_id":"active-test","request_id":str(uuid4()),
                "consent_version":CONSENT_VERSION,"provider":adapter}
        values.update(changes)
        return issue_private_credential(**values)

    def test_disabled_or_cross_owner_never_even_reads_provider(self):
        from .usage_budget import UsageDenied
        from .models import HealthUsageReservation
        adapter=self.adapter()
        with override_settings(HEALTH_REALTIME_PROVIDER_CONTRACT_VERIFIED=False):
            with self.assertRaises(UsageDenied):
                self.issue(adapter)
        with self.assertRaises(UsageDenied):
            self.issue(adapter,owner=self.other)
        self.assertEqual(adapter.reads,0)
        self.assertEqual(adapter.mints,0)
        self.assertFalse(HealthUsageReservation.objects.exists())

    def test_synthetic_issue_stop_receipt_bound_to_exact_claim_and_never_releases_budget(self):
        from .realtime_voice_broker import observe_terminal_receipt,ISSUE_ACTION,BIND_ACTION,TERMINAL_ACTION
        from .usage_budget import UsageDenied
        from .models import HealthUsagePeriod,HealthUsageReservation
        from user_accounts.models import AuditLog
        adapter=self.adapter()
        claim_id,credential=self.issue(adapter)
        self.assertEqual(adapter.mints,1)
        self.assertEqual(credential.conversation_id,"conv_synthetic")
        self.assertNotIn("synthetic-ephemeral-secret",repr(credential))
        rows=AuditLog.objects.filter(actor=self.user,action__in=[ISSUE_ACTION,BIND_ACTION])
        self.assertEqual(rows.count(),2)
        self.assertNotIn("synthetic-ephemeral-secret",str(list(rows.values_list("metadata",flat=True))))
        with self.assertRaises(UsageDenied):
            self.issue(adapter)
        self.assertEqual(adapter.mints,1)
        with self.assertRaises(UsageDenied):
            observe_terminal_receipt(self.other,claim_id=claim_id,provider=adapter)
        self.assertEqual(adapter.receipts,0)
        from unittest.mock import patch
        from .realtime_voice_broker import TerminalReceipt
        with patch.object(adapter, 'read_terminal_receipt', return_value=TerminalReceipt('conv_wrong',tuple(self.provider[k] for k in ('agent_id','branch_id','version_id')),'done',90,100000)):
            with self.assertRaises(UsageDenied):
                observe_terminal_receipt(self.user,claim_id=claim_id,provider=adapter)
        self.assertFalse(AuditLog.objects.filter(actor=self.user,action=TERMINAL_ACTION).exists())
        # Receipt remains accessible even when the athlete finishes workout.
        self.profile.snapshot_json={}
        self.profile.save(update_fields=["snapshot_json"])
        for _ in range(2):
            self.assertEqual(observe_terminal_receipt(self.user,claim_id=claim_id,provider=adapter),
                             {"state":"terminal_observed","budget_released":False})
        self.assertEqual(adapter.observed[0],"conv_synthetic")
        self.assertEqual(AuditLog.objects.filter(actor=self.user,action=TERMINAL_ACTION).count(),1)
        self.assertEqual(HealthUsagePeriod.objects.get(user=self.user).speech_micros,200000)
        self.assertIsNone(HealthUsageReservation.objects.get().settled_micros)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.history_json,[])

    def test_ambiguous_mint_retains_claim_and_fails_closed(self):
        from .usage_budget import UsageDenied
        from .models import HealthUsageReservation
        from .realtime_voice_broker import observe_terminal_receipt,ISSUE_ACTION,BIND_ACTION,TERMINAL_ACTION
        from user_accounts.models import AuditLog
        adapter=self.adapter(fail_mint=True)
        with self.assertRaises(UsageDenied):
            self.issue(adapter)
        self.assertEqual(adapter.mints,1)
        self.assertEqual(AuditLog.objects.filter(actor=self.user,action=ISSUE_ACTION).count(),1)
        self.assertFalse(AuditLog.objects.filter(actor=self.user,action=BIND_ACTION).exists())
        with self.assertRaises(UsageDenied):
            self.issue(adapter)
        self.assertEqual(adapter.mints,1)
        self.assertIsNone(HealthUsageReservation.objects.get().settled_micros)
        self.assertFalse(AuditLog.objects.filter(actor=self.user,action=TERMINAL_ACTION).exists())


class HealthRealtimeTerminalWebhookTests(TransactionTestCase):
    setUp = HealthRealtimeVoicePilotTests.setUp

    def sign(self,body,*,age=0,secret="synthetic-webhook-secret-32-characters-only"):
        import time,hashlib,hmac
        t=str(int(time.time())-age)
        return "t="+t+",v0="+hmac.new(secret.encode(),t.encode()+b"."+body,hashlib.sha256).hexdigest()

    def body(self,**changes):
        import json
        value={"type":"post_call_transcription","data":{
            "conversation_id":"conv_synthetic","agent_id":"agent_mock","branch_id":"agtbrch_mock","version_id":"agtvrsn_mock",
            "status":"done","metadata":{"call_duration_secs":90,"cost_fiat":0.1},
        }}
        value["data"].update(changes)
        return json.dumps(value).encode()

    def post(self,body,signature):
        return APIClient().post("/api/v1/customer-health/voice/live-terminal/",body,
            content_type="application/json",HTTP_ELEVENLABS_SIGNATURE=signature)

    def test_callback_disabled_or_rejects_unsigned_stale_and_unbound(self):
        from user_accounts.models import AuditLog
        from .realtime_voice_broker import TERMINAL_ACTION
        body=self.body()
        with override_settings(HEALTH_REALTIME_WEBHOOK_SECRET=""):
            self.assertEqual(self.post(body,self.sign(body)).status_code,503)
        with override_settings(HEALTH_REALTIME_WEBHOOK_SECRET="synthetic-webhook-secret-32-characters-only"):
            self.assertEqual(self.post(body,"bad").status_code,403)
            self.assertEqual(self.post(body,self.sign(body,age=400)).status_code,403)
            self.assertEqual(self.post(body,self.sign(body)).status_code,400)
        self.assertFalse(AuditLog.objects.filter(action=TERMINAL_ACTION).exists())

    @override_settings(HEALTH_REALTIME_WEBHOOK_SECRET="synthetic-webhook-secret-32-characters-only")
    def test_signed_bound_receipt_is_idempotent_and_rejects_transcript_or_drift(self):
        from .realtime_voice_broker import TERMINAL_ACTION
        from .models import HealthUsageReservation
        from user_accounts.models import AuditLog
        adapter=HealthRealtimeVoiceBrokerTests.adapter(self)
        claim_id,_=HealthRealtimeVoiceBrokerTests.issue(self,adapter)
        for body in (self.body(transcript=[{"message":"private"}]),self.body(version_id="agtvrsn_wrong"),self.body(metadata={"call_duration_secs":181,"cost_fiat":0.1})):
            self.assertEqual(self.post(body,self.sign(body)).status_code,400)
        self.assertFalse(AuditLog.objects.filter(action=TERMINAL_ACTION).exists())
        body=self.body()
        for _ in range(2):
            response=self.post(body,self.sign(body))
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json(),{"state":"terminal_observed","budget_released":False})
        row=AuditLog.objects.get(action=TERMINAL_ACTION)
        self.assertEqual(row.metadata["claim_id"],claim_id)
        self.assertEqual(row.metadata["actual_micros"],100000)
        self.assertFalse(row.metadata["budget_released"])
        self.assertIsNone(HealthUsageReservation.objects.get().settled_micros)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.history_json,[])


class HealthSingleUseSignedUrlContractTests(SimpleTestCase):
    pin=("agent_mock","agtbrch_mock","agtvrsn_mock")
    url="wss://api.elevenlabs.io/v1/convai/conversation?agent_id=agent_mock&conversation_signature=mock_secret"
    
    def test_exact_single_use_request_has_no_io(self):
        from .realtime_signed_url_contract import signed_url_request,SIGNED_URL_ADMISSION_SECONDS
        endpoint, params=signed_url_request(self.pin)
        self.assertEqual(endpoint,"https://api.elevenlabs.io/v1/convai/conversation/get-signed-url")
        self.assertEqual(params,{"agent_id":"agent_mock","branch_id":"agtbrch_mock",
            "version_id":"agtvrsn_mock","include_conversation_id":"true",
            "environment":"production","debug_events_request":"false"})
        self.assertEqual(SIGNED_URL_ADMISSION_SECONDS,900)

    def test_bound_metadata_returns_ephemeral_credential(self):
        from .realtime_signed_url_contract import validate_single_use_signed_url
        for payload in ({"signed_url":self.url,"conversation_id":"conv_mock"},
                        {"signed_url":self.url+"&conversation_id=conv_mock"}):
            result=validate_single_use_signed_url(payload,self.pin)
            self.assertEqual(result.conversation_id,"conv_mock")
            self.assertNotIn("mock_secret",repr(result))
            self.assertTrue(result.token.startswith("wss://api.elevenlabs.io/"))

    def test_rejects_unsafe_ambiguous_or_unbound_credentials(self):
        from .realtime_signed_url_contract import validate_single_use_signed_url
        from .usage_budget import UsageDenied
        for url,cid in (
            (self.url,None),
            (self.url+"&conversation_id=conv_other","conv_mock"),
            (self.url+"&conversation_signature=duplicate","conv_mock"),
            (self.url.replace("api.elevenlabs.io","api.elevenlabs.io.evil.test"),"conv_mock"),
            (self.url.replace("wss:","https:"),"conv_mock"),
            (self.url.replace("agent_mock","agent_wrong"),"conv_mock"),
            (self.url+"&branch_id=agtbrch_wrong","conv_mock"),
            (self.url+"&version_id=agtvrsn_wrong","conv_mock"),
            (self.url+"&debug_events_request=true","conv_mock"),
            (self.url+"#private","conv_mock"),
            (self.url,"not_conversation_id"),
        ):
            with self.subTest(url=url.replace("mock_secret","[redacted]")):
                with self.assertRaises(UsageDenied):
                    validate_single_use_signed_url({"signed_url":url,"conversation_id":cid},self.pin)
