from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import CustomerHealthProfile


class HealthWorkoutPersistenceTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username="workout-persistence-user",
            email="workout-persistence@example.com",
            password="testpass123",
        )
        token = Token.objects.create(user=self.user)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    def test_save_active_then_complete_workout(self):
        session = {
            "id": "session-1",
            "status": "active",
            "workout_name": "Push Day",
            "exercises": [],
        }

        active_response = self.client.put(
            "/api/v1/customer-health/workout-sessions/active/",
            {
                "session": session,
                "planner_item_id": "planner-1",
                "workout_id": "workout-1",
            },
            format="json",
        )
        self.assertEqual(active_response.status_code, 200)
        self.assertEqual(
            active_response.data["active_workout"]["session"]["id"],
            "session-1",
        )

        completed = {
            **session,
            "status": "completed",
            "finished_at": "2026-08-18T12:00:00Z",
        }
        complete_response = self.client.post(
            "/api/v1/customer-health/workout-sessions/",
            {"session": completed},
            format="json",
        )
        self.assertEqual(complete_response.status_code, 200)
        self.assertEqual(complete_response.data["count"], 1)

        profile = CustomerHealthProfile.objects.get(user=self.user)
        self.assertEqual(profile.history_json[0]["id"], "session-1")
        self.assertNotIn("_active_workout", profile.snapshot_json)

    def test_completed_session_is_upserted_not_duplicated(self):
        first = {
            "id": "session-upsert",
            "status": "completed",
            "workout_name": "Pull Day",
            "completed_sets": 10,
        }
        second = {
            **first,
            "completed_sets": 12,
        }

        response_one = self.client.post(
            "/api/v1/customer-health/workout-sessions/",
            {"session": first},
            format="json",
        )
        response_two = self.client.post(
            "/api/v1/customer-health/workout-sessions/",
            {"session": second},
            format="json",
        )

        self.assertEqual(response_one.status_code, 200)
        self.assertEqual(response_two.status_code, 200)
        self.assertEqual(response_two.data["count"], 1)

        profile = CustomerHealthProfile.objects.get(user=self.user)
        self.assertEqual(len(profile.history_json), 1)
        self.assertEqual(profile.history_json[0]["completed_sets"], 12)

    def test_get_and_clear_active_workout(self):
        session = {
            "id": "session-active",
            "status": "active",
            "workout_name": "Leg Day",
        }
        self.client.put(
            "/api/v1/customer-health/workout-sessions/active/",
            {"session": session},
            format="json",
        )

        get_response = self.client.get(
            "/api/v1/customer-health/workout-sessions/active/"
        )
        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(
            get_response.data["active_workout"]["session"]["id"],
            "session-active",
        )

        delete_response = self.client.delete(
            "/api/v1/customer-health/workout-sessions/active/"
        )
        self.assertEqual(delete_response.status_code, 200)
        self.assertTrue(delete_response.data["cleared"])

        get_after = self.client.get(
            "/api/v1/customer-health/workout-sessions/active/"
        )
        self.assertIsNone(get_after.data["active_workout"])

    def test_requires_authentication(self):
        anon = APIClient()
        self.assertEqual(
            anon.get("/api/v1/customer-health/workout-sessions/").status_code,
            401,
        )
        self.assertEqual(
            anon.get("/api/v1/customer-health/workout-sessions/active/").status_code,
            401,
        )


    def test_two_sessions_same_day_preserved_and_completed_not_resumed(self):
        active_url = "/api/v1/customer-health/workout-sessions/active/"
        history_url = "/api/v1/customer-health/workout-sessions/"
        morning = {"id": "morning", "status": "active", "ymd": "2026-12-07"}
        evening = {"id": "evening", "status": "active", "ymd": "2026-12-07"}
        self.assertEqual(self.client.put(active_url, {"session": morning}, format="json").status_code, 200)
        self.assertEqual(self.client.put(active_url, {"session": evening}, format="json").status_code, 409)
        self.assertEqual(self.client.post(history_url, {"session": {**morning, "status": "completed"}}, format="json").status_code, 200)
        self.assertEqual(self.client.put(active_url, {"session": evening}, format="json").status_code, 200)
        self.assertEqual(self.client.put(active_url, {"session": morning}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(active_url + "?session_id=morning").status_code, 409)
        self.assertEqual(self.client.get(active_url).data["active_workout"]["session"]["id"], "evening")
        self.assertEqual(self.client.post(history_url, {"session": {**evening, "status": "completed"}}, format="json").status_code, 200)
        self.assertEqual({row["id"] for row in self.client.get(history_url).data["results"]}, {"morning", "evening"})

    def test_active_and_completed_sessions_isolated_per_user(self):
        active_url = "/api/v1/customer-health/workout-sessions/active/"
        history_url = "/api/v1/customer-health/workout-sessions/"
        session = {"id": "shared-client-id", "status": "active"}
        self.client.post(history_url, {"session": {**session, "status": "completed"}}, format="json")
        other = get_user_model().objects.create_user(username="other-workout-user", email="other-workout@example.com")
        client = APIClient()
        client.force_authenticate(user=other)
        self.assertEqual(client.get(history_url).data["count"], 0)
        self.assertIsNone(client.get(active_url).data["active_workout"])
        self.assertEqual(client.put(active_url, {"session": session}, format="json").status_code, 200)
        self.assertIsNone(self.client.get(active_url).data["active_workout"])


    def test_generic_snapshot_cannot_clear_or_resurrect_active_session(self):
        active_url = "/api/v1/customer-health/workout-sessions/active/"
        history_url = "/api/v1/customer-health/workout-sessions/"
        profile_url = "/api/v1/customer-health/me/"
        session = {"id": "protected-active", "status": "active"}
        self.assertEqual(self.client.put(active_url, {"session": session}, format="json").status_code, 200)
        stale = {"snapshot_json": {"readiness": "Ready"}}
        self.assertEqual(self.client.patch(profile_url, stale, format="json").status_code, 200)
        self.assertEqual(self.client.get(active_url).data["active_workout"]["session"]["id"], session["id"])
        self.assertEqual(self.client.post(history_url, {"session": {**session, "status": "completed"}}, format="json").status_code, 200)
        stale["snapshot_json"]["_active_workout"] = {"session": session}
        self.assertEqual(self.client.patch(profile_url, stale, format="json").status_code, 200)
        self.assertIsNone(self.client.get(active_url).data["active_workout"])

    def test_generic_snapshot_rejects_non_object(self):
        response = self.client.patch("/api/v1/customer-health/me/", {"snapshot_json": []}, format="json")
        self.assertEqual(response.status_code, 400)


    def test_generic_history_cannot_overwrite_or_omit_confirmed_session(self):
        history_url = "/api/v1/customer-health/workout-sessions/"
        profile_url = "/api/v1/customer-health/me/"
        session = {"id": "confirmed-session", "status": "completed", "completed_sets": 3}
        saved = self.client.post(history_url, {"session": session}, format="json")
        self.assertEqual(saved.status_code, 200)
        for stale in ([], [{"id": "confirmed-session", "completed_sets": 0}],
                      [{"id": "wrapper", "session": {"id": "confirmed-session", "completed_sets": 0}}]):
            self.assertEqual(self.client.patch(profile_url, {"history_json": stale}, format="json").status_code, 200)
            rows = self.client.get(history_url).data["results"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["completed_sets"], 3)
            self.assertTrue(rows[0]["server_saved_at"])

    def test_generic_history_cannot_mint_receipt(self):
        profile_url = "/api/v1/customer-health/me/"
        row = {"id": "legacy", "session": {"id": "legacy", "server_saved_at": "fake"}, "server_saved_at": "fake"}
        result = self.client.patch(profile_url, {"history_json": [row]}, format="json")
        self.assertEqual(result.status_code, 200)
        stored = CustomerHealthProfile.objects.get(user=self.user).history_json[0]
        self.assertNotIn("server_saved_at", stored)
        self.assertNotIn("server_saved_at", stored["session"])


    def test_deleted_workout_cannot_be_resurrected_by_stale_writes(self):
        history_url = "/api/v1/customer-health/workout-sessions/"
        profile_url = "/api/v1/customer-health/me/"
        active_url = history_url + "active/"
        session = {"id": "remove-me", "status": "completed", "completed_sets": 3}
        self.assertEqual(self.client.post(history_url, {"session": session}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(history_url + "?session_id=remove-me").data["deleted"], True)
        self.assertEqual(self.client.patch(profile_url, {"history_json": [session], "snapshot_json": {}}, format="json").status_code, 200)
        self.assertEqual(self.client.get(history_url).data["results"], [])
        self.assertEqual(self.client.post(history_url, {"session": session}, format="json").status_code, 409)
        self.assertEqual(self.client.put(active_url, {"session": session}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(history_url + "?session_id=remove-me").status_code, 200)
        self.assertEqual(self.client.delete(history_url + "?session_id=unknown").status_code, 404)

    def test_manual_history_preserves_actual_date_and_unknown_duration_and_active_draft(self):
        from datetime import timedelta
        from django.utils import timezone
        day=(timezone.localdate()-timedelta(days=1)).isoformat()
        profile=CustomerHealthProfile.objects.create(user=self.user,snapshot_json={"_active_workout":{"session":{"id":"pending-active"}},"week_plan":[{"id":"planned","ymd":day,"status":"Planned","workout_name":"Scheduled"}]})
        payload={"manual_history":{"date":day,"duration_minutes":None,"notes":"Owner reported", "exercises":[{"name":"Synthetic cable exercise","sets":[{"reps":10,"weight":"40","unit":"lb","reps_basis":"each_side","weight_basis":"unspecified","set_type":"warmup"},{"reps":8,"weight":"45","unit":"lb","reps_basis":"each_side","weight_basis":"unspecified","set_type":"working"}]}]}}
        first=self.client.post("/api/v1/customer-health/workout-sessions/",payload,format="json")
        self.assertEqual(first.status_code,200)
        record=first.data["session"]
        self.assertEqual(record["actual_completion_date"],day)
        self.assertEqual(record["finished_at"],day)
        self.assertIsNone(record["total_seconds"])
        self.assertIsNone(record["rest_seconds"])
        self.assertTrue(record["completion_time_unknown"])
        self.assertEqual(record["exercises"][0]["set_logs"][0]["actual_reps"],"10")
        self.assertEqual(record["exercises"][0]["set_logs"][0]["reps_basis"],"each_side")
        self.assertEqual(record["working_sets"],1)
        self.assertEqual(record["warmup_sets"],1)
        self.assertFalse(record["scheduled_instance_completed"])
        self.assertIsNone(record["exercises"][0]["set_logs"][0]["set_duration_seconds"])
        again=self.client.post("/api/v1/customer-health/workout-sessions/",payload,format="json")
        self.assertTrue(again.data["replayed"])
        self.assertEqual(again.data["session"]["id"],record["id"])
        profile.refresh_from_db()
        self.assertEqual(len(profile.history_json),1)
        self.assertEqual(profile.snapshot_json["_active_workout"]["session"]["id"],"pending-active")
        self.assertEqual(profile.snapshot_json["week_plan"][0]["status"],"Planned")
    def test_manual_history_rejects_unknown_load_convention_and_is_owner_scoped(self):
        from datetime import timedelta
        from django.utils import timezone
        day=(timezone.localdate()-timedelta(days=1)).isoformat()
        other=get_user_model().objects.create_user(username="other-manual-workout",email="manual-other@example.com")
        CustomerHealthProfile.objects.create(user=other,history_json=[{"id":"private"}])
        payload={"manual_history":{"date":day,"duration_minutes":None,"exercises":[{"name":"Synthetic exercise","sets":[{"reps":9,"weight":"50","unit":"", "reps_basis":"total","weight_basis":"total","set_type":"working"}]}]}}
        response=self.client.post("/api/v1/customer-health/workout-sessions/",payload,format="json")
        self.assertEqual(response.status_code,400)
        payload["manual_history"]["exercises"][0]["sets"][0]["unit"]="kg"
        anon=APIClient().post("/api/v1/customer-health/workout-sessions/",payload,format="json")
        self.assertEqual(anon.status_code,401)
        ok=self.client.post("/api/v1/customer-health/workout-sessions/",payload,format="json")
        self.assertEqual(ok.status_code,200)
        self.assertEqual(CustomerHealthProfile.objects.get(user=other).history_json,[{"id":"private"}])

    def test_discard_exact_empty_open_workout_only_and_prevent_resurrection(self):
        active_url = "/api/v1/customer-health/workout-sessions/active/"
        history_url = "/api/v1/customer-health/workout-sessions/"
        draft = {"id":"empty-open", "status":"active", "source":"user_led_workout",
                 "pending_set_logging":True, "exercises":[{"id":"exercise", "set_logs":[]}]}
        self.assertEqual(self.client.put(active_url, {"session":draft}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(active_url+"?discard_empty=true").status_code, 400)
        self.assertEqual(self.client.delete(active_url+"?discard_empty=true&session_id=other").status_code, 409)
        self.assertEqual(self.client.get(active_url).data["active_workout"]["session"]["id"], "empty-open")
        with_set = {**draft, "exercises":[{"id":"exercise", "set_logs":[{"actual_reps":10}]}]}
        self.assertEqual(self.client.put(active_url, {"session":with_set}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(active_url+"?discard_empty=true&session_id=empty-open").status_code, 409)
        self.assertEqual(self.client.get(active_url).data["active_workout"]["session"]["exercises"][0]["set_logs"], [{"actual_reps":10}])
        # A different synthetic empty draft makes the positive test independent
        # of the protected recorded-set draft.
        self.client.delete(active_url+"?session_id=empty-open")
        draft = {**draft, "id":"empty-confirmed"}
        self.assertEqual(self.client.put(active_url, {"session":draft}, format="json").status_code, 200)
        receipt = self.client.delete(active_url+"?discard_empty=true&session_id=empty-confirmed")
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt.data, {"cleared":True,"discarded_session_id":"empty-confirmed","empty_only":True})
        self.assertIsNone(self.client.get(active_url).data["active_workout"])
        self.assertEqual(self.client.put(active_url, {"session":draft}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(active_url+"?discard_empty=true&session_id=empty-confirmed").status_code, 200)
        self.assertEqual(CustomerHealthProfile.objects.get(user=self.user).history_json or [], [])
        self.assertEqual(self.client.post(history_url, {"session":{**draft,"status":"completed"}}, format="json").status_code, 409)

    def test_empty_discard_cannot_target_another_account_or_saved_history(self):
        active_url = "/api/v1/customer-health/workout-sessions/active/"
        user = get_user_model().objects.create_user(username="other-discard",email="other-discard@example.com",password="testpass123")
        other = APIClient()
        other.credentials(HTTP_AUTHORIZATION="Token "+Token.objects.create(user=user).key)
        draft = {"id":"owner-only","status":"active","source":"user_led_workout",
                 "exercises":[{"id":"exercise","set_logs":[]}]}
        self.assertEqual(self.client.put(active_url,{"session":draft},format="json").status_code,200)
        self.assertEqual(other.delete(active_url+"?discard_empty=true&session_id=owner-only").status_code,404)
        self.assertEqual(self.client.get(active_url).data["active_workout"]["session"]["id"],"owner-only")
        profile=CustomerHealthProfile.objects.get(user=self.user)
        profile.history_json=[{**draft,"status":"completed"}]
        profile.save(update_fields=["history_json"])
        self.assertEqual(self.client.delete(active_url+"?discard_empty=true&session_id=owner-only").status_code,409)
        self.assertEqual(CustomerHealthProfile.objects.get(user=self.user).history_json[0]["id"],"owner-only")
