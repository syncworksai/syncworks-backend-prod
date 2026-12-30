"""PostgreSQL-only concurrent authorization and revision acceptance."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from .assist_pilot_budget import snapshot
from .coaching_memory import CONSENT_VERSION, CoachingConflict, begin_practice, read_practice, save_answer
from .realtime_voice_admission import SessionAdmissionDenied, prepare_sandbox_session


@skipUnlessDBFeature("has_select_for_update")
class SandboxConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="concurrent-sandbox",
            email="concurrent-sandbox@example.test", password="synthetic-only")
        for module in ("coaching_memory", "realtime_voice_admission"):
            guard = patch("sync_ai." + module + "._founder_authorized",
                          side_effect=lambda user: user.pk == self.owner.pk and user.is_active)
            guard.start()
            self.addCleanup(guard.stop)
        config = patch.dict("os.environ", {
            "SYNCCOACH_MEMORY_ENABLED": "true", "SYNCVOICE_SANDBOX_ENABLED": "true",
            "SYNCVOICE_SANDBOX_MAX_SESSION_USD": "0.25",
        })
        config.start()
        self.addCleanup(config.stop)

    def parallel(self, operation):
        barrier = Barrier(2)
        owner_id = self.owner.pk

        def worker(i):
            close_old_connections()
            try:
                user = get_user_model().objects.get(pk=owner_id)
                barrier.wait(timeout=15)
                return operation(user, i)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker, i) for i in range(2)]
            return [future.result(timeout=45) for future in futures]

    def test_two_voice_claims_reserve_once(self):
        def claim(user, index):
            try:
                prepare_sandbox_session(user, consent=True, request_id=str(uuid4()))
                return "reserved"
            except SessionAdmissionDenied:
                return "denied"

        self.assertCountEqual(self.parallel(claim), ["reserved", "denied"])
        self.assertEqual(snapshot(self.owner)["reserved_usd"], "0.25")

    def test_two_devices_cannot_overwrite_same_revision(self):
        state = begin_practice(self.owner, consent=CONSENT_VERSION,
            category="interview", goal="Synthetic goal", question="Synthetic question")

        def save(user, index):
            try:
                save_answer(user, practice_id=state["practice_id"], revision=state["revision"],
                            answer="Synthetic answer " + str(index))
                return "saved"
            except CoachingConflict:
                return "conflict"

        self.assertCountEqual(self.parallel(save), ["saved", "conflict"])
        latest = read_practice(self.owner)
        self.assertEqual(latest["revision"], state["revision"] + 1)
        self.assertEqual(len(latest["attempts"]), 1)
