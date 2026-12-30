from datetime import timedelta
import hashlib
import base64
from unittest.mock import patch,Mock
from urllib.parse import urlparse,parse_qs,urlencode
from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from platform_growth.models import FounderBusinessMailbox
from platform_growth.services import business_mailbox as mail
from user_accounts.models import AuditLog,CustomerSettings

BASE="/api/v1/platform-growth/business-inbox/"
CLIENT="11111111-1111-4111-8111-111111111111"
TENANT="22222222-2222-4222-8222-222222222222"
OBJECT="33333333-3333-4333-8333-333333333333"


def response(body,status=200):
    result=Mock(status_code=status)
    result.json.return_value=body
    return result


class BusinessMailboxTests(TestCase):
    def setUp(self):
        self.owner=get_user_model().objects.create_user(username="fictional-founder",email="jacoblord7@outlook.com",password="fictional123!",email_verified=True)
        self.outsider=get_user_model().objects.create_user(username="fictional-admin",email="other@example.invalid",password="fictional123!",email_verified=True,is_platform_admin=True)
        pin=override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk));pin.enable();self.addCleanup(pin.disable)
        self.env={"SYNCWORKS_BUSINESS_MS_ENABLED":"true","SYNCWORKS_BUSINESS_MS_CLIENT_ID":CLIENT,
                  "SYNCWORKS_BUSINESS_MS_TENANT_ID":TENANT,"SYNCWORKS_BUSINESS_MS_OBJECT_ID":OBJECT,
                  "SYNCWORKS_BUSINESS_MS_TOKEN_KEY":Fernet.generate_key().decode(),
                  "SYNCWORKS_BUSINESS_MS_CLIENT_SECRET":"fictional-only-secret"}
        p=patch.dict("os.environ",self.env,clear=False);p.start();self.addCleanup(p.stop)
        p=patch("platform_growth.services.business_mailbox.requests.post");self.post=p.start();self.addCleanup(p.stop)
        p=patch("platform_growth.services.business_mailbox.requests.get");self.get=p.start();self.addCleanup(p.stop)
        self.post.return_value=response({"scope":"Mail.Read User.Read","token_type":"Bearer","access_token":"fictional-access",
                 "refresh_token":"fictional-refresh","expires_in":3600})
        self.get.return_value=response({"id":OBJECT,"mail":mail.MAILBOX,"userPrincipalName":mail.MAILBOX})
        self.owner_client=APIClient();self.owner_client.force_authenticate(self.owner)
        self.anon=APIClient();self.other=APIClient();self.other.force_authenticate(self.outsider)

    def state(self):
        r=self.owner_client.post(BASE+"oauth/start/",{},format="json")
        self.assertEqual(r.status_code,200)
        u=urlparse(r.data["authorization_url"])
        self.assertEqual(u.netloc,"login.microsoftonline.com")
        self.assertEqual(u.path,f"/{TENANT}/oauth2/v2.0/authorize")
        q=parse_qs(u.query)
        self.assertEqual(q["scope"],["offline_access User.Read Mail.Read"])
        self.assertEqual(q["redirect_uri"],[mail.CALLBACK])
        self.assertEqual(q["login_hint"],[mail.MAILBOX])
        self.assertEqual(q["code_challenge_method"],["S256"])
        self.assertEqual(q["response_mode"],["form_post"])
        row=FounderBusinessMailbox.objects.get(owner=self.owner)
        verifier=mail._decrypt(mail.configured(),row.pending_verifier)["verifier"]
        self.assertEqual(q["code_challenge"],[base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()])
        self.assertNotIn(verifier,row.pending_verifier)
        return q["state"][0]

    def callback(self,state):
        return self.anon.post(BASE+"oauth/callback/",urlencode({"state":state,"code":"fictional-code"}),content_type="application/x-www-form-urlencoded")

    def connected(self):
        state=self.state()
        result=self.callback(state)
        self.assertEqual(result.status_code,303)
        self.assertEqual(result["Cache-Control"],"no-store")
        self.assertEqual(result["Referrer-Policy"],"no-referrer")
        self.assertEqual(result["Location"],mail.RETURN+"complete")
        return state

    def test_default_off_and_founder_pin(self):
        with patch.dict("os.environ",{"SYNCWORKS_BUSINESS_MS_ENABLED":"false"}):
            self.assertFalse(self.owner_client.get(BASE+"status/").data["configured"])
            self.assertEqual(self.owner_client.post(BASE+"oauth/start/",{}).status_code,503)
        for endpoint,method in [("status/","get"),("oauth/start/","post"),("preview/","get"),("disconnect/","post")]:
            self.assertEqual(getattr(self.other,method)(BASE+endpoint).status_code,403)
            self.assertIn(getattr(self.anon,method)(BASE+endpoint).status_code,(401,403))
        self.post.assert_not_called();self.get.assert_not_called()
        self.assertFalse(FounderBusinessMailbox.objects.exists())

    def test_requires_distinct_app_and_key(self):
        with patch.dict("os.environ",{"SYNC_ASSIST_MS_CLIENT_ID":CLIENT}):
            self.assertIsNone(mail.configured())
        with patch.dict("os.environ",{"CALENDAR_TOKEN_ENCRYPTION_KEY":self.env["SYNCWORKS_BUSINESS_MS_TOKEN_KEY"]}):
            self.assertIsNone(mail.configured())
        with patch.dict("os.environ",{"SYNCWORKS_BUSINESS_MS_OBJECT_ID":""}):
            self.assertIsNone(mail.configured())

    def test_consent_callback_scope_pkce_and_no_personal_mutation(self):
        before=(AuditLog.objects.count(),CustomerSettings.objects.count())
        state=self.connected()
        row=FounderBusinessMailbox.objects.get(owner=self.owner)
        self.assertNotIn("fictional-access",row.encrypted_credentials)
        self.assertNotIn("fictional-refresh",row.encrypted_credentials)
        self.assertFalse(row.pending_verifier)
        call=self.post.call_args
        self.assertEqual(call.args[0],f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token")
        self.assertEqual(call.kwargs["data"]["scope"],mail.SCOPES)
        self.assertTrue(call.kwargs["data"]["code_verifier"])
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual(self.get.call_args.args[0],mail.GRAPH+"/me")
        status=self.owner_client.get(BASE+"status/")
        self.assertTrue(status.data["saved_authorization"])
        self.assertNotIn("credential",str(status.data))
        self.assertEqual(self.callback(state)["Location"],mail.RETURN+"failed")
        self.assertEqual(self.post.call_count,1)
        self.assertEqual((AuditLog.objects.count(),CustomerSettings.objects.count()),before)

    def test_wrong_account_and_alias_never_persist(self):
        for profile in [
            {"id":OBJECT,"mail":"jacoblord7@outlook.com","userPrincipalName":mail.MAILBOX},
            {"id":CLIENT,"mail":mail.MAILBOX},
            {"id":OBJECT,"mail":None,"userPrincipalName":mail.MAILBOX},
        ]:
            self.get.return_value=response(profile)
            self.assertEqual(self.callback(self.state())["Location"],mail.RETURN+"failed")
            self.assertFalse(FounderBusinessMailbox.objects.get(owner=self.owner).encrypted_credentials)
            self.assertEqual(self.get.call_args.args[0],mail.GRAPH+"/me")

    def test_excess_grants_rejected_before_graph(self):
        self.post.return_value=response({"scope":"Mail.Read User.Read Mail.Send","token_type":"Bearer",
                 "access_token":"fictional-access","refresh_token":"fictional-refresh","expires_in":3600})
        self.assertEqual(self.callback(self.state())["Location"],mail.RETURN+"failed")
        self.get.assert_not_called()
        self.assertFalse(FounderBusinessMailbox.objects.get(owner=self.owner).encrypted_credentials)

    def test_stale_tampered_cancelled_and_disconnect(self):
        first=self.state()
        second=self.state()
        self.assertEqual(self.callback(first)["Location"],mail.RETURN+"failed")
        self.assertEqual(self.callback(second+"tampered")["Location"],mail.RETURN+"failed")
        r=self.anon.post(BASE+"oauth/callback/",urlencode({"state":second,"error":"access_denied"}),content_type="application/x-www-form-urlencoded")
        self.assertEqual(r["Location"],mail.RETURN+"failed")
        self.assertEqual(self.callback(second)["Location"],mail.RETURN+"failed")
        third=self.state()
        FounderBusinessMailbox.objects.filter(owner=self.owner).update(pending_until=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.callback(third)["Location"],mail.RETURN+"failed")
        fourth=self.state()
        self.assertEqual(self.owner_client.post(BASE+"disconnect/",{}).status_code,200)
        self.assertEqual(self.callback(fourth)["Location"],mail.RETURN+"failed")
        self.post.assert_not_called();self.get.assert_not_called()

    def test_only_exact_inbox_metadata_read_and_no_persistence(self):
        self.connected();self.get.reset_mock();self.post.reset_mock()
        self.get.side_effect=[response({"id":OBJECT,"mail":mail.MAILBOX}),
            response({"value":[{"subject":"Fictional inquiry","from":{"emailAddress":{"address":"lead@example.invalid"}},"receivedDateTime":"2026-12-30","isRead":False,"body":{"content":"must not expose"},"attachments":["no"]}],"@odata.nextLink":"https://other.example.invalid"})]
        r=self.owner_client.get(BASE+"preview/")
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.data["rows"],[{"subject":"Fictional inquiry","sender":"lead@example.invalid","received_at":"2026-12-30","is_read":False}])
        paths=[x.args[0] for x in self.get.call_args_list]
        self.assertEqual(paths,[mail.GRAPH+"/me",mail.GRAPH+"/me/mailFolders/inbox/messages"])
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.get.call_args.kwargs["params"]["$top"],"10")
        token_data=mail._decrypt(mail.configured(),FounderBusinessMailbox.objects.get(owner=self.owner).encrypted_credentials)
        self.assertNotIn("Fictional inquiry",str(token_data))
        self.post.assert_not_called()
        self.assertEqual(r["Cache-Control"],"no-store")

    def test_refresh_mismatch_clears_without_mailbox_read(self):
        self.connected()
        row=FounderBusinessMailbox.objects.get(owner=self.owner)
        value=mail._decrypt(mail.configured(),row.encrypted_credentials);value["expires_at"]=0
        row.encrypted_credentials=mail._encrypt(mail.configured(),value);row.save()
        self.get.reset_mock();self.post.reset_mock()
        self.get.return_value=response({"id":OBJECT,"mail":"jacoblord7@outlook.com"})
        r=self.owner_client.get(BASE+"preview/")
        self.assertEqual(r.status_code,503)
        self.assertEqual(self.post.call_args.kwargs["data"]["grant_type"],"refresh_token")
        self.assertEqual(self.get.call_count,1)
        self.assertFalse(FounderBusinessMailbox.objects.get(owner=self.owner).encrypted_credentials)
        self.assertFalse(self.owner_client.get(BASE+"status/").data["saved_authorization"])

    def test_form_post_only_bounded_and_cross_site_without_csrf_cookie(self):
        state=self.state()
        endpoint=BASE+"oauth/callback/"
        get=self.anon.get(endpoint,{"state":state,"code":"fictional-code"})
        self.assertEqual(get.status_code,303)
        self.assertEqual(get["Location"],mail.RETURN+"failed")
        for r in (
            self.anon.post(endpoint+"?code=fictional",urlencode({"state":state,"code":"fictional-code"}),content_type="application/x-www-form-urlencoded"),
            self.anon.post(endpoint,{"state":state,"code":"fictional-code"},format="json"),
            self.anon.post(endpoint,"state="+state+"&code=a&code=b",content_type="application/x-www-form-urlencoded"),
            self.anon.post(endpoint,"state="+state+"&code="+"x"*17000,content_type="application/x-www-form-urlencoded"),
            self.anon.post(endpoint,urlencode({"state":state,"code":"x"*8193}),content_type="application/x-www-form-urlencoded"),
        ):
            self.assertEqual(r.status_code,303)
            self.assertEqual(r["Location"],mail.RETURN+"failed")
            self.assertEqual(r["Cache-Control"],"no-store")
            self.assertEqual(r["Referrer-Policy"],"no-referrer")
        self.post.assert_not_called();self.get.assert_not_called()
        strict=APIClient(enforce_csrf_checks=True)
        result=strict.post(endpoint,urlencode({"state":state,"code":"fictional-code"}),content_type="application/x-www-form-urlencoded",
                          HTTP_ORIGIN="https://login.microsoftonline.com")
        self.assertEqual(result.status_code,303);self.assertEqual(result["Location"],mail.RETURN+"complete")
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.callback(state)["Location"],mail.RETURN+"failed")
