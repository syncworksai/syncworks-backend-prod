"""Disposable PostgreSQL tests of actual metered response boundary; model calls mocked."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from time import sleep
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase
from feature_entitlements.models import PersonalAIBudget, PersonalAIRequest
from sync_ai.personal_metered_chat import PersonalConfig, metered_chat_response
from sync_ai.service import SyncAIResult


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row-lock semantics")
class PersonalAIMeterConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user(username="synthetic-cap-owner",email="synthetic-cap-owner@example.com")
        self.cfg=PersonalConfig(1,"synthetic-model",Decimal("0.25"),Decimal("2"))
        self.message="Synthetic test only"
        self.barrier=Barrier(2,timeout=8)

    def request(self,user,request_id):
        return SimpleNamespace(user=user,data={"request_id":str(request_id)},get_host=lambda:"testserver")

    def concurrently(self,ids):
        owner_id=self.user.pk
        def worker(request_id):
            close_old_connections()
            try:
                owner=get_user_model().objects.get(pk=owner_id)
                self.barrier.wait()
                return metered_chat_response(self.request(owner,request_id),self.message).status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(worker,request_id) for request_id in ids]
            return [f.result(timeout=20) for f in futures]

    @staticmethod
    def mocked_response(**kwargs):
        sleep(0.06)  # keep the durable reservation in flight during the competing request
        return SyncAIResult("Synthetic reply","synthetic-model","synthetic-receipt",10,10,20)

    def assert_single_cost(self,provider):
        budget=PersonalAIBudget.objects.get(user=self.user)
        self.assertEqual(budget.spent_cents,1)
        self.assertEqual(budget.reserved_cents,0)
        self.assertEqual(PersonalAIRequest.objects.filter(user=self.user,state="COMPLETE").count(),1)
        self.assertEqual(provider.call_count,1)

    def test_simultaneous_same_request_id_has_one_provider_attempt_and_replay(self):
        request_id=uuid.uuid4()
        with patch("sync_ai.personal_metered_chat.has_sydney_bubble_access",return_value=True),patch("sync_ai.personal_metered_chat.config_for",return_value=self.cfg),patch("sync_ai.personal_metered_chat.create_sync_response",side_effect=self.mocked_response) as provider:
            statuses=self.concurrently([request_id,request_id])
            self.assertIn(200,statuses)
            self.assertTrue(all(status in (200,409) for status in statuses),statuses)
            replay=metered_chat_response(self.request(self.user,request_id),self.message)
            self.assertEqual(replay.status_code,200)
            self.assertEqual(replay.data["request_id"],str(request_id))
            self.assert_single_cost(provider)
            self.assertEqual(PersonalAIRequest.objects.filter(user=self.user).count(),1)

    def test_simultaneous_distinct_ids_near_cap_cannot_overspend(self):
        ids=[uuid.uuid4(),uuid.uuid4()]
        with patch("sync_ai.personal_metered_chat.has_sydney_bubble_access",return_value=True),patch("sync_ai.personal_metered_chat.config_for",return_value=self.cfg),patch("sync_ai.personal_metered_chat.create_sync_response",side_effect=self.mocked_response) as provider:
            statuses=self.concurrently(ids)
            self.assertEqual(sorted(statuses),[200,409])
            denied=metered_chat_response(self.request(self.user,uuid.uuid4()),self.message)
            self.assertEqual(denied.status_code,409)
            self.assert_single_cost(provider)
            self.assertEqual(PersonalAIRequest.objects.filter(user=self.user).count(),1)

    def test_founder_ticket_simultaneous_distinct_ids_consumed_once(self):
        from hashlib import sha256
        from django.utils import timezone
        from user_accounts.models import AuditLog
        from sync_ai.personal_metered_chat import PILOT_ACTION
        self.cfg=PersonalConfig(1,"synthetic-model",Decimal("0.40"),Decimal("1.60"),str(uuid.uuid4()),int(timezone.now().timestamp())+600,sha256(self.message.encode()).hexdigest())
        with patch("sync_ai.personal_metered_chat.has_sydney_bubble_access",return_value=True),patch("sync_ai.personal_metered_chat.founder_authorized",return_value=True),patch("sync_ai.personal_metered_chat.config_for",return_value=self.cfg),patch("sync_ai.personal_metered_chat.create_sync_response",side_effect=self.mocked_response) as provider:
            ids=[uuid.uuid4(),uuid.uuid4()]
            statuses=self.concurrently(ids)
            self.assertEqual(sorted(statuses),[200,409])
            self.assert_single_cost(provider)
            self.assertEqual(AuditLog.objects.filter(actor=self.user,action=PILOT_ACTION).count(),1)
            self.assertEqual(PersonalAIRequest.objects.filter(user=self.user).count(),1)
            self.assertEqual(metered_chat_response(self.request(self.user,uuid.uuid4()),self.message).status_code,409)
            self.assertEqual(provider.call_count,1)
