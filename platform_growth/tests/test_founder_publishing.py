from datetime import date,datetime,time,timedelta
import uuid
from zoneinfo import ZoneInfo
from unittest.mock import patch
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase,override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from platform_growth.models import FounderPublishBatch,FounderPublishEntry,GrowthChannelConnection,GrowthOAuthToken,GrowthContentDraft,GrowthContentQueueItem,GrowthScheduledPostJob
from platform_growth.services import founder_publishing as pub
from platform_growth.services.founder_social_adapter import dispatch as real_dispatch

BASE="/api/v1/platform-growth/founder-publishing/"
LEGACY="/api/v1/platform-growth/growth/"
CT=ZoneInfo("America/Chicago")


@override_settings(META_GRAPH_API_VERSION="v24.0",META_APP_ID="fictional-app")
class FounderPublishTests(TestCase):
    def setUp(self):
        self.owner=get_user_model().objects.create_user(username="founder-publish",email="jacoblord7@outlook.com",password="fictional123!",email_verified=True)
        self.other=get_user_model().objects.create_user(username="other-publish",email="other@example.invalid",password="fictional123!",email_verified=True,role="SBO")
        pin=override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk));pin.enable();self.addCleanup(pin.disable)
        self.key=Fernet.generate_key()
        p=patch.dict("os.environ",{"GROWTH_FOUNDER_PUBLISH_ENABLED":"true","GROWTH_FOUNDER_PAGE_ID":"12345","GROWTH_FOUNDER_IG_ID":"67890",
                   "GROWTH_FOUNDER_ASSET_ORIGIN":"https://marketing.example.invalid","GROWTH_FOUNDER_PUBLISH_KEY":self.key.decode()});p.start();self.addCleanup(p.stop)
        self.conn=GrowthChannelConnection.objects.create(provider="META",external_account_id="12345",created_by=self.owner,status="CONNECTED",
                   metadata={"account_kind":"facebook_page","selected_account":{"id":"12345","instagram_business_account":{"id":"67890"}}})
        self.client=APIClient();self.client.force_authenticate(self.owner)
        self.out=APIClient();self.out.force_authenticate(self.other)
        self.first=datetime.combine(max(date(2027,1,6),timezone.now().astimezone(CT).date()+timedelta(days=1)),time(9),CT)
        p=patch("platform_growth.services.founder_social_adapter.dispatch",return_value="synthetic_post_123");self.dispatch=p.start();self.addCleanup(p.stop)

    def rows(self,days=7):
        return [{"platform":target,"scheduled_at":(self.first+timedelta(days=i)).isoformat(),"caption":f"Fictional day {i+1}",
                 "asset_sha256":f"{i+1:064x}","asset_url":f"https://marketing.example.invalid/sha256/{i+1:064x}.jpg",
                 "manual":False,"ai_generated":True} for i in range(days) for target in ("facebook","instagram")]

    def preview(self,rows=None,simulation=False):
        return self.client.post(BASE+"preview/",{"simulation":simulation,"rows":rows or self.rows()},format="json")

    def approve(self,batch,**changes):
        data={"manifest_hash":batch["manifest_hash"],"confirmed":True,"external_schedule_reviewed":True,**changes}
        return self.client.post(BASE+f"batches/{batch['batch_id']}/approve/",data,format="json")

    def grant(self,at):
        return GrowthOAuthToken.objects.create(connection=self.conn,provider="META",created_by=self.owner,is_active=True,expires_at=at+timedelta(days=10),
               encrypted_publishing_token=Fernet(self.key).encrypt(b"fictional-token").decode(),
               publishing_grant={"app_id":"fictional-app","page_id":"12345","instagram_id":"67890","verified_at":at.isoformat(),
                                  "page_tasks":["CREATE_CONTENT"],"granted_scopes":["pages_show_list","pages_read_engagement","pages_manage_posts","instagram_basic","instagram_content_publish"]})

    def test_default_off_simulation_and_founder_only(self):
        with patch.dict("os.environ",{"GROWTH_FOUNDER_PUBLISH_ENABLED":"false"}):
            r=self.preview(simulation=True)
            self.assertEqual(r.status_code,200)
            self.assertEqual(len(r.data["rows"]),14);self.assertFalse(r.data["persisted"])
            self.assertEqual(self.preview().status_code,409)
            self.assertEqual(pub.prepare_due(now=self.first)["ready"],0)
        self.assertEqual(self.out.post(BASE+"preview/",{"simulation":True,"rows":self.rows()},format="json").status_code,403)
        self.assertFalse(FounderPublishBatch.objects.exists());self.dispatch.assert_not_called()

    def test_week_exact_approval_future_and_once(self):
        b=self.preview();self.assertEqual(b.status_code,200)
        self.assertEqual(self.approve(b.data,external_schedule_reviewed=False).status_code,409)
        self.assertEqual(self.approve(b.data,manifest_hash="0"*64).status_code,409)
        r=self.approve(b.data);self.assertEqual(r.status_code,200);self.assertEqual(r.data["queued"],14)
        self.assertEqual(self.approve(b.data).status_code,409)
        self.assertEqual(GrowthScheduledPostJob.objects.count(),14)
        self.grant(self.first)
        self.assertEqual(pub.prepare_due(now=self.first-timedelta(minutes=1))["ready"],0)
        self.assertEqual(pub.prepare_due(now=self.first)["ready"],2)
        self.assertEqual(pub.publish_due(now=self.first)["published"],2)
        self.assertEqual(pub.publish_due(now=self.first)["published"],0);self.assertEqual(self.dispatch.call_count,2)
        self.assertEqual(FounderPublishEntry.objects.filter(status="PUBLISHED").count(),2)
        self.assertEqual(FounderPublishEntry.objects.filter(status="PENDING").count(),12)
        stop=self.client.post(BASE+f"batches/{b.data['batch_id']}/revoke/",{},format="json")
        self.assertEqual(stop.data["canceled_unattempted"],12)
        self.assertEqual(stop.data["preserved_attempted_or_manual"],2)
        self.assertEqual(pub.prepare_due(now=self.first+timedelta(days=7))["ready"],0)
        self.assertEqual(self.dispatch.call_count,2)

    def test_revoked_and_edit_invalidates_approval(self):
        b=self.preview();self.assertEqual(self.approve(b.data).status_code,200)
        self.assertEqual(self.client.post(BASE+f"batches/{b.data['batch_id']}/revoke/",{},format="json").status_code,200)
        self.assertEqual(pub.prepare_due(now=self.first)["ready"],0)
        b=self.preview();self.assertEqual(b.status_code,200);self.assertEqual(self.approve(b.data).status_code,200)
        row=FounderPublishEntry.objects.filter(batch_id=b.data["batch_id"]).first()
        GrowthContentDraft.objects.filter(pk=row.job.queue_item.draft_id).update(body="Tampered after approval")
        pub.prepare_due(now=self.first)
        row.refresh_from_db();self.assertEqual(row.status,"HELD")
        self.dispatch.assert_not_called()

    def test_manual_receipt_holds_duplicate_and_preexisting_dates(self):
        rows=self.rows(1);rows[0].update(manual=True,manual_receipt="external-reported-123")
        b=self.preview(rows);self.assertEqual(self.approve(b.data).data["manual"],1)
        self.assertEqual(FounderPublishEntry.objects.filter(status="MANUAL_REPORTED").count(),1)
        self.assertEqual(self.preview([self.rows(1)[0]]).status_code,409)
        self.assertEqual(self.client.post(BASE+f"batches/{b.data['batch_id']}/revoke/",{},format="json").status_code,200)
        self.assertEqual(self.preview([self.rows(1)[0]]).status_code,409)
        past=self.rows(1)[0];past["scheduled_at"]="2027-01-05T09:00:00-06:00"
        self.assertEqual(self.preview([past]).status_code,409)
        self.dispatch.assert_not_called()

    def test_ambiguous_and_crash_never_retry_reconcile_manual(self):
        b=self.preview(self.rows(1));self.approve(b.data);self.grant(self.first);pub.prepare_due(now=self.first)
        self.dispatch.side_effect=TimeoutError("fictional provider reply lost")
        self.assertEqual(pub.publish_due(now=self.first)["failed"],2)
        rows=list(FounderPublishEntry.objects.filter(status="UNKNOWN"))
        self.assertEqual(len(rows),2);self.assertTrue(all(row.attempt_id for row in rows))
        self.assertEqual(pub.publish_due(now=self.first)["failed"],0);self.assertEqual(self.dispatch.call_count,2)
        response=self.client.post(BASE+f"entries/{rows[0].pk}/reconcile/",{"confirmed_manual":True,"receipt":"external-found-123"},format="json")
        self.assertEqual(response.status_code,200);self.assertFalse(response.data["provider_verified"])
        self.assertFalse(response.data["retry_enabled"])
        self.assertEqual(self.preview([self.rows(1)[0]]).status_code,409)

    def test_missing_or_legacy_grant_held(self):
        b=self.preview(self.rows(1));self.approve(b.data);pub.prepare_due(now=self.first)
        GrowthOAuthToken.objects.create(connection=self.conn,provider="META",created_by=self.owner,is_active=True,access_token="legacy-plaintext")
        self.assertEqual(pub.publish_due(now=self.first)["failed"],2);self.dispatch.assert_not_called()
        self.assertEqual(FounderPublishEntry.objects.filter(status="HELD").count(),2)

    def test_reject_wrong_pin_and_generic_status_and_cross_owner_fk(self):
        own=GrowthContentDraft.objects.create(title="Own",body="Fictional",created_by=self.owner)
        cross=GrowthChannelConnection.objects.create(provider="META",external_account_id="999",created_by=self.other,status="CONNECTED")
        r=self.client.post(LEGACY+"drafts/",{"title":"Test","body":"x","status":"APPROVED","source":"FOUNDER_BATCH"},format="json")
        self.assertEqual(r.status_code,201);self.assertEqual(r.data["status"],"DRAFT");self.assertEqual(r.data["source"],"MANUAL")
        self.assertEqual(self.client.post(LEGACY+"queue/",{"draft":own.pk,"channel_connection":cross.pk,"status":"POSTED"},format="json").status_code,400)
        self.assertEqual(self.client.post(LEGACY+"scheduled-jobs/",{},format="json").status_code,405)
        with patch.dict("os.environ",{"GROWTH_FOUNDER_PAGE_ID":"999"}):
            self.assertEqual(self.preview().status_code,409)
        self.dispatch.assert_not_called()

    def test_instagram_container_persisted_before_publish_and_in_progress_held(self):
        b=self.preview([self.rows(1)[1]]);self.approve(b.data)
        row=FounderPublishEntry.objects.get(batch_id=b.data["batch_id"])
        row.status="CLAIMED";row.attempt_id=uuid.uuid4();row.save()
        calls=[]
        def provider(method,path,access,version,**kwargs):
            calls.append((method,path,kwargs))
            if path.endswith("/media"):return {"id":"123456"}
            if method=="GET":
                self.assertEqual(FounderPublishEntry.objects.get(pk=row.pk).container_id,"123456")
                return {"status_code":"FINISHED"}
            self.assertEqual(FounderPublishEntry.objects.get(pk=row.pk).container_id,"123456")
            return {"id":"456789"}
        with patch("platform_growth.services.founder_social_adapter._asset"),patch("platform_growth.services.founder_social_adapter._request",side_effect=provider),patch.object(pub,"_check",return_value=self.conn),patch.object(pub,"_grant",return_value=("v24.0","fictional")):
            self.assertEqual(real_dispatch(row,"v24.0","fictional"),"456789")
        self.assertEqual([x[:2] for x in calls],[("POST","67890/media"),("GET","123456"),("POST","67890/media_publish")])
        with patch("platform_growth.services.founder_social_adapter._asset"),patch("platform_growth.services.founder_social_adapter._request",side_effect=[{"id":"123456"},{"status_code":"IN_PROGRESS"}]) as provider,patch.object(pub,"_check",return_value=self.conn),patch.object(pub,"_grant",return_value=("v24.0","fictional")):
            with self.assertRaises(pub.PublishGateError):real_dispatch(row,"v24.0","fictional")
            self.assertEqual(provider.call_count,2)

    def test_future_ready_and_unsupported_version_no_provider(self):
        b=self.preview(self.rows(1));self.approve(b.data);self.grant(self.first)
        FounderPublishEntry.objects.filter(batch_id=b.data["batch_id"]).update(status="READY")
        GrowthScheduledPostJob.objects.all().update(status="READY")
        self.assertEqual(pub.publish_due(now=self.first-timedelta(minutes=1))["published"],0)
        with override_settings(META_GRAPH_API_VERSION="v20.0"):
            self.assertEqual(pub.publish_due(now=self.first)["failed"],2)
        self.dispatch.assert_not_called()
