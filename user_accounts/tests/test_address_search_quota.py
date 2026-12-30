from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
import hashlib
import time

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from user_accounts.models.address_search import AddressSearchQuotaScope, AddressSearchAttempt
from user_accounts.services import address_search_quota as quota
from user_accounts.services import address_search_adapter as adapter

ENV = {"GEOAPIFY_ADDRESS_ACTIVATION":"approved-v1","RENDER":"true","IS_PULL_REQUEST":"false",
       "RENDER_SERVICE_TYPE":"web","RENDER_SERVICE_ID":"srv-fixture12345",
       "GEOAPIFY_CANONICAL_SERVICE_ID":"srv-fixture12345",
       "GEOAPIFY_DATABASE_BINDING":"a"*64,"GEOAPIFY_SCOPE_SECRET":"b"*64,
       "GEOAPIFY_API_KEY":"synthetic_fixture_not_a_key"}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fixture_payload(request_id=None):
    return {"query":"100 Fictional", "city":"Montgomery","state":"AL","postal_code":"36117",
            "consent":True,"request_id":str(request_id or uuid4())}


def mock_payload():
    return {"results":[{"country_code":"us","result_type":"building","housenumber":"100","street":"Fictional Road",
                        "city":"Montgomery","state_code":"AL","postcode":"36117","datasource":{"sourcename":"openstreetmap"}}]}


class AdapterPureTests(SimpleTestCase):
    def test_fixed_parameters_and_mock_transport_only_after_reservation(self):
        req = fixture_payload()
        issued = SimpleNamespace(runtime=SimpleNamespace(credential="synthetic-not-a-key"),deadline=time.monotonic()+5)
        transport = Mock(return_value=mock_payload())
        with patch.object(adapter,"reserve",return_value=issued) as reserve:
            receipt=adapter.lookup(object(),req,transport=transport)
            self.assertEqual(receipt["request_id"],req["request_id"])
            self.assertEqual(receipt["results"][0]["address_line1"],"100 Fictional Road")
            self.assertEqual(transport.call_args.args[0],{"text":"100 Fictional, Montgomery, AL, 36117","filter":"countrycode:us","format":"json","limit":"5","lang":"en","apiKey":"synthetic-not-a-key"})
            reserve.assert_called_once()
        with patch.object(adapter,"reserve",side_effect=quota.LookupUnavailable):
            transport.reset_mock()
            with self.assertRaises(quota.LookupUnavailable):
                adapter.lookup(object(),req,transport=transport)
            transport.assert_not_called()

    def test_transport_fixed_host_no_redirect_and_redacted_errors(self):
        response = Mock(status=302)
        conn = Mock()
        conn.getresponse.return_value=response
        with patch.object(adapter.http.client,"HTTPSConnection",return_value=conn) as connect:
            with self.assertRaises(quota.LookupUnavailable) as err:
                adapter._transport({"text":"fictional private","apiKey":"synthetic-key"},time.monotonic()+5)
            self.assertNotIn("synthetic-key",str(err.exception))
            self.assertNotIn("fictional private",str(err.exception))
            connect.assert_called_once_with("api.geoapify.com",port=443,timeout=5)
            conn.request.assert_called_once()
            conn.close.assert_called_once()
        with patch.object(adapter.http.client,"HTTPSConnection",side_effect=AssertionError("not allowed")):
            with self.assertRaises(quota.LookupUnavailable):
                adapter._transport({},time.monotonic()-1)


@override_settings(DEBUG=False)
@skipUnlessDBFeature("has_select_for_update")
class AddressQuotaPostgresTests(TransactionTestCase):
    def setUp(self):
        self.env=patch.dict("os.environ",ENV)
        self.env.start();self.addCleanup(self.env.stop)
        self.transport=patch.object(adapter,"_transport",return_value=mock_payload())
        self.send=self.transport.start();self.addCleanup(self.transport.stop)
        self.user,self.token=self.account("address-quota-rider")
        self.client=APIClient()
        self.client.force_authenticate(user=self.user,token=self.token)
        self.scope=AddressSearchQuotaScope.objects.create(
            scope=quota.SCOPE, enabled=True, canonical_service_id=ENV["RENDER_SERVICE_ID"],
            database_binding_hash=digest(ENV["GEOAPIFY_DATABASE_BINDING"]),
            credential_hash=digest(ENV["GEOAPIFY_API_KEY"]),
            scope_secret_hash=digest(ENV["GEOAPIFY_SCOPE_SECRET"]),
            verified_plan="FREE",verified_free_daily_credits=3000,isolated_account_verified=True,
            verified_at=timezone.now()-timedelta(minutes=1),approval_expires_at=timezone.now()+timedelta(days=1),max_attempts=500)
        self.url="/api/v1/identity/address-search/"
        self.cfg=self.url+"config/"

    def account(self,name):
        user=get_user_model().objects.create_user(username=name)
        return user,Token.objects.create(user=user)

    def request(self,user=None,token=None):
        return SimpleNamespace(user=user or self.user,auth=token or self.token)

    def clear_spacing(self):
        AddressSearchAttempt.objects.update(reserved_at=timezone.now()-timedelta(minutes=1))

    def test_gate_default_off_and_wrong_service_binding_or_key(self):
        self.assertTrue(self.client.get(self.cfg).data["enabled"])
        for changes in ({"GEOAPIFY_ADDRESS_ACTIVATION":"off"},{"RENDER_SERVICE_ID":"srv-second123456"},
                        {"IS_PULL_REQUEST":"true"},{"GEOAPIFY_DATABASE_BINDING":"c"*64},
                        {"GEOAPIFY_API_KEY":"different_synthetic_key"},{"GEOAPIFY_SCOPE_SECRET":"d"*64}):
            with patch.dict("os.environ",changes):
                self.assertFalse(self.client.get(self.cfg).data["enabled"])
                r=self.client.post(self.url,fixture_payload(),format="json",HTTP_X_RENDER_SERVICE_ID=ENV["RENDER_SERVICE_ID"])
                self.assertEqual(r.status_code,503)
        self.scope.enabled=False;self.scope.save(update_fields=["enabled"])
        self.assertFalse(self.client.get(self.cfg).data["enabled"])
        self.assertEqual(self.client.post(self.url,fixture_payload(),format="json").status_code,503)
        self.assertFalse(AddressSearchAttempt.objects.exists())
        self.send.assert_not_called()

    def test_hold_invalid_and_no_auth_token(self):
        bad=fixture_payload();bad["consent"]=False
        self.assertEqual(self.client.post(self.url,bad,format="json").status_code,400)
        no_token=APIClient();no_token.force_authenticate(self.user)
        self.assertEqual(no_token.post(self.url,fixture_payload(),format="json").status_code,503)
        self.assertFalse(AddressSearchAttempt.objects.exists());self.send.assert_not_called()

    def test_success_commit_before_transport_and_replay(self):
        data=fixture_payload()
        def send(*args):
            self.assertFalse(connection.in_atomic_block)
            self.assertTrue(AddressSearchAttempt.objects.filter(request_id=data["request_id"]).exists())
            return mock_payload()
        self.send.side_effect=send
        receipt=self.client.post(self.url,data,format="json")
        self.assertEqual(receipt.status_code,200,receipt.data)
        self.assertEqual(receipt.data["request_id"],data["request_id"])
        self.assertEqual(self.client.post(self.url,data,format="json").status_code,409)
        self.send.assert_called_once()
        self.assertEqual(AddressSearchAttempt.objects.count(),1)
        self.assertEqual(set(AddressSearchAttempt.objects.values().first()),{"id","scope_id","request_id","account_digest","session_digest","reserved_at"})

    def test_different_user_duplicate_stays_held_and_deletion_does_not_refund(self):
        data=fixture_payload();self.assertEqual(self.client.post(self.url,data,format="json").status_code,200)
        other,token=self.account("address-other-replay")
        another=APIClient();another.force_authenticate(other,token)
        self.assertEqual(another.post(self.url,data,format="json").status_code,409)
        self.send.assert_called_once()
        self.user.delete()
        self.assertEqual(AddressSearchAttempt.objects.count(),1)

    def test_refused_uncertain_stays_charged_and_never_retries(self):
        data=fixture_payload()
        self.send.side_effect=TimeoutError("fixture secret or request URL")
        r=self.client.post(self.url,data,format="json")
        self.assertEqual(r.status_code,503)
        self.assertNotIn("secret",str(r.data))
        self.assertEqual(self.client.post(self.url,data,format="json").status_code,409)
        self.send.assert_called_once()
        self.assertEqual(AddressSearchAttempt.objects.count(),1)

    def test_global_one_slot_competing_accounts_only_one_attempt(self):
        self.scope.max_attempts=1;self.scope.save(update_fields=["max_attempts"])
        other,token=self.account("address-quota-other")
        barrier=Barrier(2)
        def run(user_id):
            close_old_connections()
            try:
                user=get_user_model().objects.get(pk=user_id)
                tok=Token.objects.get(user=user)
                req=SimpleNamespace(user=user,auth=tok)
                barrier.wait(10)
                try:
                    quota.reserve(req,uuid4())
                    return "reserved"
                except quota.LookupLimit:
                    return "held"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(run,self.user.pk);second=pool.submit(run,other.pk)
            self.assertEqual(sorted([first.result(timeout=20),second.result(timeout=20)]),["held","reserved"])
        self.assertEqual(AddressSearchAttempt.objects.count(),1)

    def test_global_and_session_caps_count_only_recent_rolling_window(self):
        self.scope.max_attempts=500;self.scope.save(update_fields=["max_attempts"])
        rt=quota.runtime()
        acct,session=quota._auth_digests(self.request(),rt)
        for _ in range(quota.MAX_SESSION):
            AddressSearchAttempt.objects.create(scope=self.scope,request_id=uuid4(),account_digest=acct,session_digest=session,reserved_at=timezone.now()-timedelta(hours=1))
        with self.assertRaises(quota.LookupLimit):
            quota.reserve(self.request(),uuid4())
        AddressSearchAttempt.objects.update(reserved_at=timezone.now()-timedelta(hours=26))
        quota.reserve(self.request(),uuid4())
        self.clear_spacing()
        for _ in range(quota.MAX_ACCOUNT-1):
            AddressSearchAttempt.objects.create(scope=self.scope,request_id=uuid4(),account_digest=acct,session_digest="c"*64,reserved_at=timezone.now()-timedelta(hours=1))
        with self.assertRaises(quota.LookupLimit):
            quota.reserve(self.request(),uuid4())
        self.assertEqual(AddressSearchAttempt.objects.count(),quota.MAX_SESSION+quota.MAX_ACCOUNT)

    def test_global_rate_and_account_spacing(self):
        other,token=self.account("address-quota-rate-two")
        third,tt=self.account("address-quota-rate-three")
        with patch.object(quota,"_db_now",return_value=quota._db_now()):
            quota.reserve(self.request(),uuid4())
            with self.assertRaises(quota.LookupLimit):
                quota.reserve(self.request(),uuid4())
            quota.reserve(self.request(other,token),uuid4())
            with self.assertRaises(quota.LookupLimit):
                quota.reserve(self.request(third,tt),uuid4())

    def test_no_nested_or_uncommitted_reservation(self):
        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                quota.reserve(self.request(),uuid4())
        self.assertFalse(AddressSearchAttempt.objects.exists())
