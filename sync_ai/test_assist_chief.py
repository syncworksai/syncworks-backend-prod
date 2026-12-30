from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from unittest.mock import patch

BASE="/api/v1/sync-ai/assist/pilot/chief/"
class ChiefOfStaffTests(TestCase):
    def setUp(self):
        U=get_user_model()
        self.pilot=U.objects.create_user(username="chiefpilot",email="jacoblord7@outlook.com",password="testpassword", email_verified=True)
        self.enterContext(self.settings(FREELANCE_PILOT_USER_ID=str(self.pilot.pk)))
        self.other=U.objects.create_user(username="chiefother",email="different@example.org",password="testpassword")
        self.client=APIClient()

    def test_private_pilot_only(self):
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(BASE+"brief/").status_code,403)
        self.assertEqual(self.client.get(BASE+"cases/").status_code,403)
        self.assertEqual(self.client.post(BASE+"cases/",{},format="json").status_code,403)
        self.assertEqual(self.client.post(BASE+"cases/anything/decision/",{},format="json").status_code,403)

    def test_open_case_persists_and_requires_explicit_resolution(self):
        self.client.force_authenticate(self.pilot)
        created=self.client.post(BASE+"cases/",{
            "title":"MHA / Adair reconciliation",
            "details":"Owner-entered allegation pending verification.",
            "next_step":"Review the latest correspondence",
            "category":"PROPERTY","priority":"HIGH"
        },format="json")
        self.assertEqual(created.status_code,201)
        cid=created.data["case_id"]
        first=self.client.get(BASE+"cases/")
        self.assertEqual(first.data["cases"][0]["status"],"OPEN")
        self.assertEqual(first.data["cases"][0]["source"],"owner_entered")
        waiting=self.client.post(BASE+f"cases/{cid}/decision/",{"status":"WAITING"},format="json")
        self.assertEqual(waiting.status_code,200)
        self.assertEqual(waiting.data["cases"][0]["status"],"WAITING")
        bad=self.client.post(BASE+f"cases/{cid}/decision/",{"status":"RESOLVED","resolution_note":""},format="json")
        self.assertEqual(bad.status_code,400)
        self.assertEqual(self.client.get(BASE+"cases/").data["cases"][0]["status"],"WAITING")
        resolved=self.client.post(BASE+f"cases/{cid}/decision/",{"status":"RESOLVED","resolution_note":"Confirmed by owner following reconciliation."},format="json")
        self.assertEqual(resolved.status_code,200)
        self.assertEqual(resolved.data["cases"][0]["status"],"RESOLVED")

    def test_snapshot_is_on_demand_and_does_not_claim_external_coverage(self):
        self.client.force_authenticate(self.pilot)
        result=self.client.get(BASE+"brief/")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["mode"],"on_demand")
        self.assertFalse(result.data["auto_send"])
        self.assertFalse(result.data["scheduled_delivery"])
        self.assertFalse(result.data["verified_health_monitoring"])
        self.assertGreaterEqual(len(result.data["sections"]),5)
        self.assertTrue(any(section["key"] == "delegation" for section in result.data["sections"]))

    def test_case_not_accessible_from_other_account(self):
        self.client.force_authenticate(self.pilot)
        r=self.client.post(BASE+"cases/",{
            "title":"Test","details":"","next_step":"","category":"BUSINESS","priority":"LOW"
        },format="json")
        cid=r.data["case_id"]
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(BASE+f"cases/{cid}/decision/",{"status":"WAITING"},format="json").status_code,403)

    def test_legacy_brief_uses_saved_calendar_travel_and_never_calls_providers(self):
        from datetime import timedelta
        from django.utils import timezone
        from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
        from user_accounts.models import CustomerSettings, AuditLog
        self.client.force_authenticate(self.pilot)
        CustomerSettings.objects.update_or_create(user=self.pilot,defaults={"finance_profile":{"sync_assistant":{
            "timezone":"UTC","home_location":{"latitude":32.3,"longitude":-86.3,"label":"Fixture saved home"},
            "live":{"enabled":True,"weather_enabled":True},
        }}})
        now=timezone.now()
        with patch("sync_ai.assistant_daily_state.timezone.now",return_value=now):
            event=PersonalCalendarEvent.objects.create(owner=self.pilot,title="Uncached travel fixture",start_at=now,latitude=32.4,longitude=-86.4)
            cached=PersonalCalendarEvent.objects.create(owner=self.pilot,title="Recorded travel fixture",start_at=now,latitude=32.5,longitude=-86.5,metadata={"traffic_travel_minutes":17})
            before=(PersonalCalendarEvent.objects.filter(owner=self.pilot).count(),PersonalCalendarEventAudit.objects.count(),AuditLog.objects.filter(actor=self.pilot).count())
            with patch("sync_ai.assistant_daily_state.route_minutes") as routes,patch("sync_ai.assistant_daily_state.weather_for_location") as weather:
                result=self.client.get(BASE+"brief/")
                self.assertEqual(result.status_code,200,result.data)
                context=result.data["executive_context"]
                self.assertEqual(context["provider_scope"],"SAVED_RECORDS_ONLY")
                self.assertEqual(context["weather"]["reason"],"SAVED_FORECAST_REFRESH_REQUIRED")
                rows={row["id"]:row for row in context["calendar"]["events"]}
                self.assertFalse(rows[event.pk]["travel"]["available"])
                self.assertEqual(rows[event.pk]["travel"]["reason"],"SAVED_TRAVEL_TIME_REQUIRED")
                self.assertEqual(rows[cached.pk]["travel"]["provider"],"EVENT_METADATA")
                self.assertEqual(rows[cached.pk]["travel"]["minutes"],17)
                routes.assert_not_called();weather.assert_not_called()
            self.assertEqual(before,(PersonalCalendarEvent.objects.filter(owner=self.pilot).count(),PersonalCalendarEventAudit.objects.count(),AuditLog.objects.filter(actor=self.pilot).count()))

    def test_read_only_profile_and_travel_context_do_not_create_settings(self):
        from user_accounts.models import CustomerSettings
        from sync_ai.assistant_daily_state import build_daily_state
        CustomerSettings.objects.filter(user=self.pilot).delete()
        with patch("sync_ai.assistant_daily_state.route_minutes") as routes,patch("sync_ai.assistant_daily_state.weather_for_location") as weather:
            result=build_daily_state(self.pilot,allow_external_providers=False)
            self.assertTrue(result["calendar"]["available"])
            self.assertFalse(CustomerSettings.objects.filter(user=self.pilot).exists())
            routes.assert_not_called();weather.assert_not_called()

    def test_explicit_live_context_keeps_existing_route_adapter(self):
        from datetime import timedelta
        from django.utils import timezone
        from personal_calendar.models import PersonalCalendarEvent
        from sync_ai.assistant_daily_state import _calendar_state
        now=timezone.now()
        PersonalCalendarEvent.objects.create(owner=self.pilot,title="Travel fixture",start_at=now,latitude=32.4,longitude=-86.4)
        profile={"home_location":{"latitude":32.3,"longitude":-86.3,"label":"Fixture"},"live":{}}
        with patch("sync_ai.assistant_daily_state.route_minutes",return_value={"available":True,"minutes":12,"provider":"fixture"}) as routes:
            result=_calendar_state(self.pilot,profile,now,True,allow_external_providers=True)
            self.assertEqual(result["events"][0]["travel"]["minutes"],12)
            routes.assert_called_once()
