from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from user_accounts.models import CustomerSettings


User = get_user_model()


class UserJarvisProductTests(APITestCase):
    def auth(self, email="assistant@example.com"):
        user = User.objects.create_user(username=email.split("@")[0], email=email, password="test-password-123")
        token = Token.objects.create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        return user

    def test_profile_requires_authentication(self):
        response = self.client.get("/api/v1/sync-ai/assistant/profile/")
        self.assertEqual(response.status_code, 401)

    def test_basic_profile_has_marketplace_first_and_sync_assistant_name(self):
        self.auth()
        response = self.client.get("/api/v1/sync-ai/assistant/profile/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["product_name"], "SYNC Assistant")
        self.assertEqual(response.data["plan"], "BASIC")
        self.assertEqual(response.data["module_catalog"][0]["id"], "marketplace")
        self.assertTrue(response.data["module_catalog"][0]["connected"])
        self.assertNotIn("live_addon", response.data)
        self.assertFalse(response.data["entitlements"]["weather_intelligence"])

    def test_legacy_jarvis_profile_route_still_works(self):
        self.auth()
        response = self.client.get("/api/v1/sync-ai/jarvis/profile/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["product_name"], "SYNC Assistant")

    def test_profile_updates_are_persisted_under_sync_assistant_key(self):
        user = self.auth()
        response = self.client.patch(
            "/api/v1/sync-ai/assistant/profile/",
            {
                "assistant_name": "SYNC",
                "goals": ["IMPORTANT_EMAIL", "BUSINESS"],
                "timezone": "America/Chicago",
                "live": {"news_topics": ["markets"], "sports": [{"league": "MLB", "team": "Atlanta Braves"}]},
                "onboarding_step": 3,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        settings = CustomerSettings.objects.get(user=user)
        stored = settings.finance_profile["sync_assistant"]
        self.assertEqual(stored["assistant_name"], "SYNC")
        self.assertEqual(stored["live"]["news_topics"], ["markets"])

    def test_founder_test_account_receives_full_and_live_entitlements(self):
        self.auth("jacoblord7@outlook.com")
        response = self.client.get("/api/v1/sync-ai/assistant/profile/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["plan"], "EXECUTIVE")
        self.assertTrue(response.data["entitlements"]["property_management"])
        self.assertTrue(response.data["entitlements"]["sync_assistant_live"])
        self.assertTrue(response.data["entitlements"]["weather_intelligence"])
        self.assertTrue(response.data["live"]["access"])
        self.assertNotIn("god", str(response.data).lower())

    def test_founder_live_checkout_never_requires_payment(self):
        self.auth("jacoblord7@outlook.com")
        response = self.client.post("/api/v1/sync-ai/assistant/billing/live/checkout/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["test_access"])
        self.assertTrue(response.data["activated"])
        self.assertTrue(response.data["included_with_plan"])

    def test_basic_live_checkout_requires_paid_assistant_plan(self):
        self.auth()
        response = self.client.post("/api/v1/sync-ai/assistant/billing/live/checkout/", {}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_check_in_and_check_out_are_available(self):
        self.auth()
        self.assertEqual(self.client.post("/api/v1/sync-ai/assistant/check-in/", {}, format="json").status_code, 200)
        self.assertEqual(self.client.post("/api/v1/sync-ai/assistant/check-out/", {"reason": "BEDTIME"}, format="json").status_code, 200)

    def test_checkout_requires_a_paid_plan(self):
        self.auth()
        response = self.client.post("/api/v1/sync-ai/assistant/billing/checkout/", {"plan": "BASIC"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_daily_state_is_authenticated_and_does_not_invent_email_or_news(self):
        self.auth()
        response = self.client.get("/api/v1/sync-ai/assistant/daily-state/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["product_name"], "SYNC Assistant")
        self.assertFalse(response.data["email"]["available"])
        self.assertFalse(response.data["news"]["available"])
        self.assertIn("recommended_next", response.data)
        self.assertIn("briefing_sections", response.data)

class SydneyBubbleAccessTests(APITestCase):
    url = "/api/v1/sync-ai/assistant/launcher-access/"

    def setUp(self):
        from user_accounts.models import AuditLog, UserBillingProfile
        self.owner = User.objects.create_user(username="bubble-owner", email="bubble-owner@example.com")
        self.other = User.objects.create_user(username="bubble-other", email="bubble-other@example.com")
        self.client.force_authenticate(self.owner)
        self.audit = AuditLog
        self.billing = UserBillingProfile

    def receipt(self, eid, *, user=None, status="active", period=None, created=None, product="ASSISTANT", price="price_sydney", livemode=True, processed=True, event_type="customer.subscription.updated"):
        from django.utils import timezone
        from sync_ai.sydney_bubble_access import record_subscription_evidence
        from user_accounts.models.stripe_webhook_event import StripeWebhookEvent
        user = user or self.owner
        now = int(timezone.now().timestamp())
        event = {"id": eid, "created": created or now-10, "type": event_type, "livemode": livemode, "data":{"object":{
            "id":"sub_"+str(user.pk), "status":status, "current_period_end":period if period is not None else now+3600,
            "metadata":{"sync_product":product,"user_id":str(user.pk),"jarvis_plan":"PERSONAL","price_id":"price_sydney"},
            "items":{"data":[{"price":{"id":price}}]},
        }}}
        StripeWebhookEvent.objects.get_or_create(stripe_event_id=eid,defaults={"endpoint":"sync_assistant","event_type":event_type,"livemode":livemode,"status":StripeWebhookEvent.Status.PROCESSED if processed else StripeWebhookEvent.Status.FAILED})
        record_subscription_evidence(event,user,"price_sydney")
        return event

    def test_anonymous_and_unknown_deny_without_writes(self):
        # Signup may provision settings automatically; remove test-only rows to prove this GET never creates them.
        CustomerSettings.objects.filter(user=self.owner).delete()
        self.billing.objects.filter(user=self.owner).delete()
        self.assertFalse(self.client.get(self.url).data["access"])
        self.assertFalse(CustomerSettings.objects.filter(user=self.owner).exists())
        self.assertFalse(self.billing.objects.filter(user=self.owner).exists())
        self.assertFalse(self.audit.objects.filter(actor=self.owner).exists())
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code,401)

    def test_configured_founder_access_and_no_billing_creation(self):
        from unittest.mock import patch
        billing_before=self.billing.objects.filter(user=self.owner).count()
        with patch.dict("os.environ", {"SYNC_ASSISTANT_TEST_EMAILS":self.owner.email}):
            self.assertEqual(self.client.get(self.url).data,{"user_id":self.owner.pk,"access":True})
        self.assertEqual(self.billing.objects.filter(user=self.owner).count(), billing_before)

    def test_generic_active_billing_and_forged_profile_cannot_enable_access(self):
        CustomerSettings.objects.update_or_create(user=self.owner,defaults={"finance_profile":{"sync_assistant":{"plan":"EXECUTIVE"}}})
        self.billing.objects.update_or_create(user=self.owner,defaults={"subscription_status":"active","stripe_subscription_id":"sub_other"})
        self.assertFalse(self.client.get(self.url).data["access"])

    def test_verified_live_paid_product_and_account_isolation(self):
        self.receipt("evt_access_owner")
        self.receipt("evt_access_owner")  # idempotency
        self.assertEqual(self.audit.objects.filter(actor=self.owner,action="sync_assistant.subscription.access").count(),1)
        self.assertTrue(self.client.get(self.url).data["access"])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.url).data,{"user_id":self.other.pk,"access":False})

    def test_unrelated_wrong_price_test_mode_failed_trial_and_expired_deny(self):
        from django.utils import timezone
        for idx,kw in enumerate([{"product":"SBO"},{"price":"price_other"},{"livemode":False},{"processed":False},{"status":"trialing"},{"period":int(timezone.now().timestamp())-1}]):
            self.receipt("evt_denied_"+str(idx),**kw)
            self.assertFalse(self.client.get(self.url).data["access"])

    def test_cancellation_and_out_of_order_replay_do_not_restore_access(self):
        from django.utils import timezone
        now=int(timezone.now().timestamp())
        self.receipt("evt_before_cancel",created=now-30)
        self.assertTrue(self.client.get(self.url).data["access"])
        self.receipt("evt_cancel",created=now-10,status="canceled",event_type="customer.subscription.deleted")
        self.receipt("evt_late_old",created=now-20)
        self.assertFalse(self.client.get(self.url).data["access"])

    def test_signed_webhook_sets_and_revokes_evidence_only_after_verification(self):
        from unittest.mock import patch
        from django.utils import timezone
        now=int(timezone.now().timestamp())
        endpoint="/api/v1/sync-ai/assistant/billing/webhook/"
        event={"id":"evt_verified_sydney_status","type":"customer.subscription.updated","livemode":True,"created":now-20,"data":{"object":{"id":"sub_verified_sydney","status":"active","current_period_end":now+3600,"metadata":{"user_id":str(self.owner.pk),"sync_product":"ASSISTANT","jarvis_plan":"PERSONAL","price_id":"price_verified"},"items":{"data":[{"price":{"id":"price_verified"}}]}}}}
        with patch.dict("os.environ",{"STRIPE_JARVIS_WEBHOOK_SECRET":"whsec_test","STRIPE_JARVIS_PERSONAL_PRICE_ID":"price_verified"}), patch("sync_ai.jarvis_product_views.stripe.Webhook.construct_event") as verify:
            verify.side_effect=ValueError("invalid signature")
            self.assertEqual(self.client.post(endpoint,data=b"{}",content_type="application/json",HTTP_STRIPE_SIGNATURE="invalid").status_code,400)
            self.assertFalse(self.client.get(self.url).data["access"])
            verify.side_effect=None;verify.return_value=event
            self.assertEqual(self.client.post(endpoint,data=b"{}",content_type="application/json",HTTP_STRIPE_SIGNATURE="verified").status_code,200)
            self.assertTrue(self.client.get(self.url).data["access"])
            self.assertTrue(self.client.post(endpoint,data=b"{}",content_type="application/json",HTTP_STRIPE_SIGNATURE="verified").data["duplicate"])
            self.assertEqual(self.audit.objects.filter(actor=self.owner,action="sync_assistant.subscription.access").count(),1)
            event["id"]="evt_verified_sydney_cancel";event["created"]=now-10;event["type"]="customer.subscription.deleted";event["data"]["object"]["status"]="canceled"
            self.assertEqual(self.client.post(endpoint,data=b"{}",content_type="application/json",HTTP_STRIPE_SIGNATURE="verified").status_code,200)
            self.assertFalse(self.client.get(self.url).data["access"])


class SydneyQuickChatBoundaryTests(APITestCase):
    url="/api/v1/sync-ai/assistant/quick-chat/"
    def test_admin_or_generic_user_cannot_send_and_authorized_test_is_metering_blocked(self):
        from unittest.mock import patch
        from user_accounts.models import AuditLog
        owner=User.objects.create_user(username="quick-chat-owner",email="quick-chat-owner@example.com")
        other=User.objects.create_user(username="quick-chat-other",email="quick-chat-other@example.com")
        for actor in (owner,other):
            self.client.force_authenticate(actor)
            self.assertFalse(self.client.get(self.url).data["access"])
            self.assertEqual(self.client.post(self.url,{"message":"Synthetic only"},format="json").status_code,403)
        self.client.force_authenticate(owner)
        before=AuditLog.objects.filter(actor=owner).count()
        with patch.dict("os.environ",{"SYNC_ASSISTANT_TEST_EMAILS":owner.email,"OPENAI_API_KEY":"synthetic-not-real"}),patch("sync_ai.views.create_sync_response") as provider:
            status=self.client.get(self.url).data
            self.assertTrue(status["access"]);self.assertFalse(status["chat_ready"]);self.assertFalse(status["history_available"])
            self.assertEqual(status["reason"],"PERSONAL_USAGE_METERING_NOT_READY")
            self.assertEqual(self.client.post(self.url,{"message":"Synthetic only"},format="json").status_code,503)
            provider.assert_not_called()
        self.assertEqual(AuditLog.objects.filter(actor=owner).count(),before)

    def test_recognized_today_tasks_are_read_only_exact_scope_and_no_provider(self):
        from datetime import timedelta
        from unittest.mock import patch
        from django.utils import timezone
        from personal_calendar.models import PersonalCalendarEvent
        from user_accounts.models import AuditLog
        from sync_ai.sydney_quick_read import quick_task_intent
        owner=User.objects.create_user(username="quick-tasks-owner",email="quick-tasks-owner@example.com")
        other=User.objects.create_user(username="quick-tasks-other",email="quick-tasks-other@example.com")
        now=timezone.now()
        def item(who,title,delta,**meta):
            return PersonalCalendarEvent.objects.create(owner=who,title=title,start_at=now+timedelta(days=delta),metadata={"entity_type":"TASK","task_deadline":(now+timedelta(days=delta)).isoformat(),**meta})
        item(owner,"Due today",0);item(owner,"Earlier saved task",-2);item(owner,"Not due yet",2)
        item(owner,"Finished",-1,task_status="DONE");item(owner,"Archived",-1,task_status="ARCHIVED")
        item(owner,"Unscheduled placeholder",-1,task_deadline="",task_unscheduled=True)
        item(other,"Foreign record",0)
        before=AuditLog.objects.count()
        self.client.force_authenticate(owner)
        self.assertTrue(quick_task_intent("What’s today’s tasks?"))
        self.assertFalse(quick_task_intent("What’s today’s tasks? Also delete them."))
        with patch.dict("os.environ",{"SYNC_ASSISTANT_TEST_EMAILS":owner.email,"OPENAI_API_KEY":"synthetic-not-real"}),patch("sync_ai.views.create_sync_response") as provider:
            self.assertTrue(self.client.get(self.url).data["quick_tasks_ready"])
            result=self.client.post(self.url,{"message":"What’s today’s tasks?","time_zone":"UTC","user_id":other.pk},format="json")
            self.assertEqual(result.status_code,200,result.data);self.assertEqual(result.data["user_id"],owner.pk);self.assertEqual(result.data["reply_kind"],"QUICK_TASKS");self.assertIn("2 saved tasks",result.data["message"]);self.assertIn("1 overdue",result.data["message"])
            for title in ("Due today","Earlier saved task"):self.assertIn(title,result.data["message"])
            for title in ("Not due yet","Finished","Archived","Unscheduled placeholder","Foreign record"):self.assertNotIn(title,result.data["message"])
            self.assertEqual(self.client.post(self.url,{"message":"What are my tasks today","time_zone":"invalid/timezone"},format="json").status_code,400)
            self.assertEqual(self.client.post(self.url,{"message":"What’s today’s tasks? Also delete them.","time_zone":"UTC"},format="json").status_code,503)
            provider.assert_not_called()
        self.assertEqual(AuditLog.objects.count(),before)
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=owner).count(),6)

    def test_daily_brief_verified_owner_local_day_due_dates_and_no_side_effects(self):
        from datetime import datetime, timezone as dt_timezone, timedelta
        from unittest.mock import patch
        from django.db import DatabaseError
        from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
        from feature_entitlements.models import PersonalAIBudget, PersonalAIRequest
        from user_accounts.models import AuditLog
        from sync_ai.sydney_quick_read import quick_brief_intent
        owner=User.objects.create_user(username="daily-brief-owner",email="daily-brief-owner@example.com")
        other=User.objects.create_user(username="daily-brief-other",email="daily-brief-other@example.com")
        now=datetime(2026,12,30,14,0,tzinfo=dt_timezone.utc)
        def event(who,title,stamp,*,metadata=None,**fields):
            return PersonalCalendarEvent.objects.create(owner=who,title=title,start_at=stamp,metadata=metadata or {},**fields)
        event(owner,"Morning appointment",now)
        event(owner,"All-day fixture",now,all_day=True)
        event(owner,"Previous local day",now.replace(hour=5,minute=59))
        event(owner,"Next local day",now+timedelta(hours=16))
        event(owner,"Cancelled event",now,status=PersonalCalendarEvent.Status.CANCELLED)
        event(owner,"Project marker",now,metadata={"entity_type":"PROJECT"})
        event(owner,"Due today",now,metadata={"entity_type":"TASK","task_deadline":"2026-12-30"})
        event(owner,"Earlier saved task",now,metadata={"entity_type":"TASK","task_deadline":"2026-12-29"})
        event(owner,"Future task",now,metadata={"entity_type":"TASK","task_deadline":"2026-12-31"})
        event(owner,"Undated placeholder",now,metadata={"entity_type":"TASK","task_unscheduled":True})
        event(owner,"Done task",now,metadata={"entity_type":"TASK","task_deadline":"2026-12-29","task_status":"DONE"})
        event(other,"Foreign calendar",now)
        event(other,"Foreign task",now,metadata={"entity_type":"TASK","task_deadline":"2026-12-30"})
        before=(PersonalCalendarEvent.objects.count(),PersonalCalendarEventAudit.objects.count(),AuditLog.objects.count(),PersonalAIBudget.objects.count(),PersonalAIRequest.objects.count())
        self.assertTrue(quick_brief_intent("Sydney, give me my daily brief!"))
        self.assertFalse(quick_brief_intent("Give me my daily brief and add a task."))
        with patch.dict("os.environ",{"SYNC_ASSISTANT_TEST_EMAILS":owner.email,"OPENAI_API_KEY":"synthetic-only","SYDNEY_PERSONAL_METER_ENABLED":"false","SYDNEY_PERSONAL_PILOT_ENABLED":"false"}),patch("sync_ai.sydney_quick_read.timezone.now",return_value=now),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            self.client.force_authenticate(other)
            self.assertFalse(self.client.get(self.url).data["quick_brief_ready"])
            self.assertEqual(self.client.post(self.url,{"message":"Daily brief","time_zone":"America/Chicago","user_id":owner.pk},format="json").status_code,403)
            self.client.force_authenticate(owner)
            self.assertTrue(self.client.get(self.url).data["quick_brief_ready"])
            result=self.client.post(self.url,{"message":"Give me my daily brief","time_zone":"America/Chicago","user_id":other.pk},format="json")
            self.assertEqual(result.status_code,200,result.data)
            self.assertEqual(result.data["reply_kind"],"QUICK_BRIEF")
            self.assertEqual(result.data["user_id"],owner.pk)
            self.assertTrue(result.data["complete"])
            self.assertEqual(result["Cache-Control"],"private, no-store")
            for text in ("Wednesday, December 30","8:00 AM: Morning appointment","All day: All-day fixture","Due today — due: 2026-12-30","Earlier saved task — overdue: 2026-12-29","2 due or overdue saved tasks","finance, email and external work are not verified"):
                self.assertIn(text,result.data["message"])
            for title in ("Previous local day","Next local day","Cancelled event","Project marker","Future task","Undated placeholder","Done task","Foreign calendar","Foreign task"):
                self.assertNotIn(title,result.data["message"])
            self.assertEqual(self.client.post(self.url,{"message":"Daily brief","time_zone":"invalid/timezone"},format="json").status_code,400)
            with patch("sync_ai.sydney_quick_read._calendar_starts_today",side_effect=DatabaseError("fixture")):
                partial=self.client.post(self.url,{"message":"Daily brief","time_zone":"America/Chicago"},format="json")
                self.assertEqual(partial.status_code,200)
                self.assertFalse(partial.data["complete"])
                self.assertIn("Calendar records unavailable",partial.data["message"])
                self.assertIn("Due today",partial.data["message"])
            provider.assert_not_called()
        self.assertEqual(before,(PersonalCalendarEvent.objects.count(),PersonalCalendarEventAudit.objects.count(),AuditLog.objects.count(),PersonalAIBudget.objects.count(),PersonalAIRequest.objects.count()))


class PersonalMeteredChatTests(APITestCase):
    url="/api/v1/sync-ai/assistant/quick-chat/"
    def setUp(self):
        self.owner=User.objects.create_user(username="metered-owner",email="metered-owner@example.com")
        self.other=User.objects.create_user(username="metered-other",email="metered-other@example.com")
        self.client.force_authenticate(self.owner)
        self.env={"SYNC_ASSISTANT_TEST_EMAILS":self.owner.email,"OPENAI_API_KEY":"synthetic-key","OPENAI_SYNC_MODEL":"synthetic-model","SYDNEY_PERSONAL_PRICE_MODEL":"synthetic-model","SYDNEY_PERSONAL_METER_ENABLED":"true","SYDNEY_PERSONAL_RATE_VERIFIED":"true","SYDNEY_PERSONAL_PROVIDER_VERIFIED":"true","SYDNEY_PERSONAL_DATABASE_VERIFIED":"true","RENDER_EXTERNAL_HOSTNAME":"synthetic-service.onrender.com","SYDNEY_PERSONAL_RENDER_HOST":"synthetic-service.onrender.com","SYDNEY_PERSONAL_CANONICAL_API_HOST":"testserver","SYDNEY_PERSONAL_PROVIDER_BUDGET_CENTS":"2","SYDNEY_PERSONAL_INPUT_USD_PER_MILLION":"0.25","SYDNEY_PERSONAL_OUTPUT_USD_PER_MILLION":"2"}
    def test_meter_is_disabled_without_verified_config_and_wrong_host(self):
        from unittest.mock import patch
        from feature_entitlements.models import PersonalAIBudget
        import uuid
        for patch_env in ({**self.env,"SYDNEY_PERSONAL_METER_ENABLED":"false"},{**self.env,"SYDNEY_PERSONAL_RATE_VERIFIED":"false"},{**self.env,"SYDNEY_PERSONAL_DATABASE_VERIFIED":"false"},{**self.env,"SYDNEY_PERSONAL_PROVIDER_VERIFIED":"false"},{**self.env,"SYDNEY_PERSONAL_CANONICAL_API_HOST":"other.example.com"},{**self.env,"SYDNEY_PERSONAL_INPUT_USD_PER_MILLION":"NaN"},{**self.env,"RENDER_EXTERNAL_HOSTNAME":"other-host"}):
            with patch.dict("os.environ",patch_env),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
                self.assertFalse(self.client.get(self.url).data["chat_ready"])
                self.assertEqual(self.client.post(self.url,{"message":"Hello","request_id":str(uuid.uuid4())},format="json").status_code,503)
                provider.assert_not_called()
        self.assertFalse(PersonalAIBudget.objects.exists())
    def test_serial_reservation_replay_continuity_and_account_scope(self):
        from unittest.mock import patch
        from feature_entitlements.models import PersonalAIBudget,PersonalAIRequest
        from sync_ai.service import SyncAIResult
        import uuid
        one,two,three=[str(uuid.uuid4()) for _ in range(3)]
        with patch.dict("os.environ",self.env),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            provider.return_value=SyncAIResult("Hello there","synthetic-model","response",10,10,20)
            self.assertTrue(self.client.get(self.url).data["chat_ready"])
            first=self.client.post(self.url,{"message":"Hello","request_id":one},format="json")
            self.assertEqual(first.status_code,200,first.data)
            self.assertEqual(first.data["reply_kind"],"METERED_PERSONAL")
            self.assertEqual(self.client.post(self.url,{"message":"Hello","request_id":one},format="json").status_code,200)
            self.assertEqual(provider.call_count,1)
            self.assertEqual(self.client.post(self.url,{"message":"Different","request_id":one},format="json").status_code,409)
            second=self.client.post("/api/v1/sync-ai/chat/",{"workspace":"personal","message":"Remember me?","request_id":two},format="json")
            self.assertEqual(second.status_code,200,second.data)
            self.assertIn("Hello there",provider.call_args.kwargs["message"])
            self.assertTrue(second.data["personal_usage"]["warning"]);self.assertEqual(second.data["personal_usage"]["remaining_cents"],0)
            self.assertEqual(self.client.post(self.url,{"message":"One more","request_id":three},format="json").status_code,409)
            self.assertEqual(provider.call_count,2)
            self.assertEqual(PersonalAIBudget.objects.get(user=self.owner).spent_cents,2)
            self.assertEqual(PersonalAIRequest.objects.filter(user=self.owner,state="COMPLETE").count(),2)
            self.client.force_authenticate(self.other)
            self.assertFalse(self.client.get(self.url).data["access"])
            self.assertNotIn("recent_text_turns",self.client.get(self.url).data)
            self.assertEqual(self.client.post(self.url,{"message":"Hello","request_id":one},format="json").status_code,403)
    def test_uncertain_response_holds_reservation_and_original_month(self):
        from unittest.mock import patch
        from datetime import datetime, timezone as dt_timezone
        from feature_entitlements.models import PersonalAIBudget,PersonalAIRequest
        from sync_ai.personal_metered_chat import PersonalConfig,reserve,finish
        from sync_ai.service import SyncAIResult
        from decimal import Decimal
        import uuid
        cfg=PersonalConfig(2,"synthetic-model",Decimal("0.25"),Decimal("2"))
        with patch("sync_ai.personal_metered_chat.timezone.now",return_value=datetime(2026,12,31,23,59,tzinfo=dt_timezone.utc)):
            row,_=reserve(self.owner,uuid.uuid4(),"Hello",cfg)
        with patch("sync_ai.personal_metered_chat.timezone.now",return_value=datetime(2027,1,1,0,1,tzinfo=dt_timezone.utc)):
            done=finish(row,SyncAIResult("Hi","synthetic-model","r",10,10,20),"Hello")
            self.assertEqual(done.state,"COMPLETE")
            pending,_=reserve(self.owner,uuid.uuid4(),"Next",cfg)
            self.assertIsNone(finish(pending,None,"Next"))
        self.assertEqual(PersonalAIBudget.objects.get(user=self.owner,period="2026-12").spent_cents,1)
        self.assertEqual(PersonalAIBudget.objects.get(user=self.owner,period="2027-01").reserved_cents,1)
        self.assertEqual(PersonalAIRequest.objects.get(pk=pending.pk).state,"UNCERTAIN")

    def test_missing_meter_storage_fails_closed_without_blocking_quick_tasks(self):
        from django.db import OperationalError
        from unittest.mock import patch
        import uuid
        with patch.dict("os.environ",self.env),patch("sync_ai.personal_metered_chat.PersonalAIRequest.objects.filter",side_effect=OperationalError("synthetic missing table")),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            response=self.client.get(self.url)
            self.assertEqual(response.status_code,200)
            self.assertFalse(response.data["chat_ready"]);self.assertFalse(response.data["meter_ready"])
            self.assertTrue(response.data["quick_tasks_ready"]);self.assertEqual(response.data["reason"],"PERSONAL_METER_STORAGE_UNAVAILABLE")
            quick=self.client.post(self.url,{"message":"What’s today’s tasks?","time_zone":"UTC"},format="json")
            self.assertEqual(quick.status_code,200);self.assertEqual(quick.data["reply_kind"],"QUICK_TASKS")
            provider.assert_not_called()
        with patch.dict("os.environ",self.env),patch("sync_ai.personal_metered_chat.reserve",side_effect=OperationalError("synthetic missing table")),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            reply=self.client.post(self.url,{"message":"Hello","request_id":str(uuid.uuid4())},format="json")
            self.assertEqual(reply.status_code,503);self.assertIn("No provider request was sent",reply.data["detail"])
            provider.assert_not_called()


class SydneyFounderOneShotPilotTests(APITestCase):
    url="/api/v1/sync-ai/assistant/quick-chat/"
    prompt="A customer reports a leaking sink. Outline the request-to-invoice workflow."

    def setUp(self):
        from django.utils import timezone
        from hashlib import sha256
        import uuid
        self.owner=User.objects.create_user(username="founder",email="jacoblord7@outlook.com",email_verified=True)
        self.other=User.objects.create_user(username="other",email="different@example.com",email_verified=True)
        self.client.force_authenticate(self.owner)
        self.expiry=int(timezone.now().timestamp())+600
        self.env={
            "SYNC_ASSISTANT_TEST_EMAILS":self.other.email,
            "OPENAI_API_KEY":"synthetic-key","OPENAI_AI_ENABLED":"true",
            "OPENAI_SYNC_MODEL":"unrelated-production-model",
            "SYDNEY_PERSONAL_METER_ENABLED":"false","SYDNEY_PERSONAL_PILOT_ENABLED":"true",
            "SYDNEY_PERSONAL_PILOT_TICKET":str(uuid.uuid4()),
            "SYDNEY_PERSONAL_PILOT_PROMPT_SHA256":sha256(self.prompt.encode()).hexdigest(),
            "SYDNEY_PERSONAL_PILOT_EXPIRES_UTC":str(self.expiry),
            "SYDNEY_PERSONAL_RATE_VERIFIED":"true","SYDNEY_PERSONAL_PROVIDER_VERIFIED":"true","SYDNEY_PERSONAL_DATABASE_VERIFIED":"true",
            "RENDER_EXTERNAL_HOSTNAME":"synthetic-service.onrender.com","SYDNEY_PERSONAL_RENDER_HOST":"synthetic-service.onrender.com",
            "SYDNEY_PERSONAL_CANONICAL_API_HOST":"testserver",
        }

    def send(self, rid, *, message=None, path=None):
        return self.client.post(path or self.url,{"message":message or self.prompt,"request_id":str(rid),"workspace":"personal"},format="json")

    def test_exact_owner_approved_message_pinned_model_and_single_ticket(self):
        from django.test import override_settings
        from unittest.mock import patch
        from feature_entitlements.models import PersonalAIBudget,PersonalAIRequest
        from user_accounts.models import AuditLog
        from sync_ai.personal_metered_chat import PILOT_ACTION,PILOT_MODEL
        from sync_ai.service import SyncAIResult
        import uuid
        rid=uuid.uuid4()
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)),patch.dict("os.environ",self.env),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            self.client.force_authenticate(self.other)
            self.assertTrue(self.client.get(self.url).data["access"])
            self.assertFalse(self.client.get(self.url).data["chat_ready"])
            self.assertEqual(self.send(rid).status_code,503)
            self.client.force_authenticate(self.owner)
            self.assertTrue(self.client.get(self.url).data["chat_ready"])
            self.assertEqual(self.send(rid,message="wrong prompt").status_code,409)
            provider.assert_not_called()
            provider.return_value=SyncAIResult("Confirm request and quote; invoice after work.",PILOT_MODEL,"mock",45,30,75)
            done=self.send(rid)
            self.assertEqual(done.status_code,200,done.data)
            self.assertEqual(done.data["request_id"],str(rid))
            self.assertEqual(done.data["personal_usage"]["remaining_cents"],0)
            self.assertEqual(provider.call_args.kwargs["model_override"],PILOT_MODEL)
            self.assertNotIn("recent_conversation",provider.call_args.kwargs["message"])
            self.assertEqual(provider.call_args.kwargs["max_output_tokens"],700)
            self.assertFalse(self.client.get(self.url).data["chat_ready"])
            self.assertEqual(self.send(rid).status_code,200)
            self.assertEqual(self.send(uuid.uuid4(),path="/api/v1/sync-ai/chat/").status_code,409)
            self.assertEqual(provider.call_count,1)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner,action=PILOT_ACTION).count(),1)
        self.assertEqual(PersonalAIRequest.objects.filter(user=self.owner).count(),1)
        self.assertEqual(PersonalAIBudget.objects.get(user=self.owner).spent_cents,1)

    def test_expiry_identity_and_mutually_exclusive_gate_fail_closed(self):
        from django.test import override_settings
        from unittest.mock import patch
        from feature_entitlements.models import PersonalAIRequest
        import uuid
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)),patch("sync_ai.personal_metered_chat.create_sync_response") as provider:
            for env in (
                {**self.env,"SYDNEY_PERSONAL_PILOT_ENABLED":"false"},
                {**self.env,"SYDNEY_PERSONAL_METER_ENABLED":"true"},
                {**self.env,"SYDNEY_PERSONAL_PILOT_EXPIRES_UTC":"0"},
                {**self.env,"SYDNEY_PERSONAL_PILOT_EXPIRES_UTC":str(self.expiry+10000)},
                {**self.env,"SYDNEY_PERSONAL_PILOT_PROMPT_SHA256":"bad"},
                {**self.env,"SYDNEY_PERSONAL_CANONICAL_API_HOST":"wrong.example"},
            ):
                with patch.dict("os.environ",env):
                    self.assertFalse(self.client.get(self.url).data["chat_ready"])
                    self.assertEqual(self.send(uuid.uuid4()).status_code,503)
            with patch.dict("os.environ",self.env),override_settings(FREELANCE_PILOT_USER_ID=str(self.other.pk)):
                self.assertEqual(self.send(uuid.uuid4()).status_code,503)
            self.owner.email_verified=False
            self.owner.save(update_fields=["email_verified"])
            self.client.force_authenticate(self.owner)
            with patch.dict("os.environ",self.env):
                self.assertEqual(self.send(uuid.uuid4()).status_code,503)
            provider.assert_not_called()
        self.assertFalse(PersonalAIRequest.objects.exists())

    def test_ambiguous_provider_response_consumes_ticket_across_months_no_retry(self):
        from django.test import override_settings
        from unittest.mock import patch
        from datetime import datetime,timezone as dt_timezone
        from feature_entitlements.models import PersonalAIBudget,PersonalAIRequest
        import uuid
        rid=uuid.uuid4()
        before=datetime(2026,12,31,23,59,tzinfo=dt_timezone.utc)
        after=datetime(2027,1,1,0,1,tzinfo=dt_timezone.utc)
        env={**self.env,"SYDNEY_PERSONAL_PILOT_EXPIRES_UTC":str(int(before.timestamp())+600)}
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)),patch.dict("os.environ",env),patch("sync_ai.personal_metered_chat.create_sync_response",side_effect=TimeoutError) as provider:
            with patch("sync_ai.personal_metered_chat.timezone.now",return_value=before):
                self.assertEqual(self.send(rid).status_code,503)
            with patch("sync_ai.personal_metered_chat.timezone.now",return_value=after):
                self.assertFalse(self.client.get(self.url).data["chat_ready"])
                self.assertEqual(self.send(rid).status_code,409)
                self.assertEqual(self.send(uuid.uuid4()).status_code,409)
            self.assertEqual(provider.call_count,1)
        self.assertEqual(PersonalAIRequest.objects.get(user=self.owner).state,"UNCERTAIN")
        self.assertEqual(PersonalAIBudget.objects.get(user=self.owner).reserved_cents,1)
        self.assertEqual(PersonalAIBudget.objects.count(),1)
