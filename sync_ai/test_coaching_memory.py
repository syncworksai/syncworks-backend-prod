from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from customer_health.models import SyncCoachPractice
from .coaching_policy import RUBRIC
from .coaching_memory import (
    CONSENT_VERSION, CoachingConflict, CoachingDenied, begin_practice,
    read_practice, save_answer, record_assessment, correct_latest_answer,
    delete_practice,
)


class CoachingMemoryTests(TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner = model.objects.create_user(username="coach-owner-test", email="coach-owner@example.test", password="test")
        self.other = model.objects.create_user(username="coach-other-test", email="coach-other@example.test", password="test")
        self.env = patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.guard = patch("sync_ai.coaching_memory._founder_authorized",
                           side_effect=lambda user: user.pk == self.owner.pk and user.is_active)
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def begin(self, **kwargs):
        return begin_practice(self.owner, **{
            "consent": CONSENT_VERSION, "category": "interview",
            "goal": "Practice leadership", "question": "Describe a fictional leadership situation.",
            **kwargs,
        })

    def save(self, state, answer="Synthetic answer."):
        return save_answer(self.owner, practice_id=state["practice_id"],
                           revision=state["revision"], answer=answer)

    def assess(self, state, assisted=False):
        return record_assessment(
            self.owner, practice_id=state["practice_id"], revision=state["revision"],
            attempt_id=state["attempts"][-1]["attempt_id"],
            criteria={name: {"mark": 4, "evidence": "Synthetic evidence"} for name in RUBRIC},
            evaluator_id="synthetic-test", assisted=assisted,
        )

    def test_opt_in_and_owner_scope(self):
        with self.assertRaises(CoachingDenied):
            self.begin(consent=True)
        with patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "false"}):
            with self.assertRaises(CoachingDenied):
                self.begin()
        state = self.begin()
        with self.assertRaises(CoachingDenied):
            read_practice(self.other)
        with self.assertRaises(CoachingDenied):
            delete_practice(self.other, practice_id=state["practice_id"], revision=state["revision"])
        self.assertEqual(SyncCoachPractice.objects.count(), 1)

    def test_resume_persists_answer_and_revision(self):
        start = self.begin()
        current = self.save(start)
        self.assertEqual(read_practice(self.owner), current)
        self.assertEqual(current["attempts"][0]["provenance"], "user_reported")
        self.assertIsNone(current["attempts"][0]["assessment"])
        with self.assertRaises(CoachingConflict):
            self.save(start)
        with self.assertRaises(CoachingConflict):
            self.save(current)
        with self.assertRaises(CoachingConflict):
            self.begin()

    def test_distinct_attempts_and_assistance_before_completion(self):
        state = self.begin()
        for expected in ("partial_hint", "independent"):
            pending = self.save(state)
            state = self.assess(pending)
            self.assertEqual(state["stage"], expected)
            self.assertTrue(state["attempts"][-1]["assessment"]["assisted"])
            with self.assertRaises(CoachingConflict):
                self.assess(pending)
        state = self.assess(self.save(state), assisted=True)
        self.assertEqual(state["stage"], "independent")
        state = self.assess(self.save(state), assisted=False)
        self.assertEqual(state["stage"], "complete")
        self.assertEqual(len({a["attempt_id"] for a in state["attempts"]}), 4)
        self.assertEqual(state["attempts"][-1]["assessment"]["provenance"], "subjective_content_evaluation")

    def test_correction_invalidates_old_assessment(self):
        scored = self.assess(self.save(self.begin()))
        prior_id = scored["attempts"][-1]["attempt_id"]
        corrected = correct_latest_answer(
            self.owner, practice_id=scored["practice_id"], revision=scored["revision"],
            attempt_id=prior_id, answer="Corrected synthetic answer.",
        )
        self.assertEqual(corrected["stage"], "guided")
        self.assertNotEqual(corrected["attempts"][-1]["attempt_id"], prior_id)
        self.assertIsNone(corrected["attempts"][-1]["assessment"])
        self.assertNotIn("Synthetic answer.", str(corrected["attempts"]))

    def test_delete_while_disabled_and_stale_id_cannot_modify_new_record(self):
        state = self.save(self.begin())
        with patch.dict("os.environ", {"SYNCCOACH_MEMORY_ENABLED": "false"}):
            self.assertTrue(delete_practice(self.owner, practice_id=state["practice_id"], revision=state["revision"]))
            self.assertIsNone(read_practice(self.owner))
        new = self.begin()
        self.assertNotEqual(new["practice_id"], state["practice_id"])
        with self.assertRaises(CoachingConflict):
            save_answer(self.owner, practice_id=state["practice_id"], revision=new["revision"], answer="stale")
        self.assertEqual(read_practice(self.owner)["attempts"], [])
