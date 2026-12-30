from unittest import TestCase

from .coaching_policy import (
    RUBRIC, RUBRIC_VERSION, Stage, assess_content, next_step,
)


def criteria(mark=4):
    return {name: {"mark": mark, "evidence": "Synthetic observed answer evidence."}
            for name in RUBRIC}


class CoachingPolicyTests(TestCase):
    def test_weighted_rubric_and_provenance(self):
        marks = criteria(4)
        marks["executive_communication"]["mark"] = 2
        result = assess_content(marks)
        self.assertEqual(result.score, 90)
        self.assertEqual(result.rubric_version, RUBRIC_VERSION)
        self.assertEqual(result.provenance, "subjective_content_evaluation")
        self.assertEqual(len(result.evidence), len(RUBRIC))

    def test_missing_or_invalid_evidence_fails_closed(self):
        for bad in (None, {}, {"other": 4}):
            with self.assertRaises(ValueError):
                assess_content(bad)
        for item in ({"mark": True, "evidence": "x"}, {"mark": 5, "evidence": "x"},
                     {"mark": 3, "evidence": " "}, {"mark": 3, "evidence": "x" * 1001}):
            marks = criteria()
            marks["executive_communication"] = item
            with self.assertRaises(ValueError):
                assess_content(marks)

    def test_guidance_fades_before_independent_completion(self):
        result = assess_content(criteria())
        stage = Stage.GUIDED
        for expected in ("partial_hint", "independent", "complete"):
            decision = next_step(stage, assessment=result, assisted=False)
            self.assertEqual(decision["stage"], expected)
            stage = Stage(expected)

    def test_assisted_or_weak_recall_never_completes(self):
        strong = assess_content(criteria())
        weak = assess_content(criteria(2))
        self.assertEqual(next_step("independent", assessment=strong, assisted=True)["stage"],
                         "independent")
        self.assertEqual(next_step("independent", assessment=weak, assisted=False)["stage"],
                         "partial_hint")
        self.assertEqual(next_step("guided", assessment=weak, assisted=True)["stage"],
                         "guided")
        with self.assertRaises(ValueError):
            next_step("independent", assessment=strong, assisted=None)

    def test_user_direction_takes_priority(self):
        for action in ("pause", "stop", "change", "resume"):
            self.assertEqual(next_step("independent", intent=action),
                             {"stage": "independent", "action": action})
        self.assertEqual(next_step("independent", intent="simplify"),
                         {"stage": "guided", "action": "one_smaller_question"})
        self.assertEqual(next_step("guided")["action"], "ask_one_question")
        self.assertEqual(next_step("complete")["action"], "offer_next_exercise")

    def test_equivalent_evidence_not_exact_answer_matching(self):
        first, second = criteria(), criteria()
        first["strategic_thinking"]["evidence"] = "Review operations before making changes."
        second["strategic_thinking"]["evidence"] = "Understand current processes before acting."
        self.assertEqual(assess_content(first).score, assess_content(second).score)

    def test_high_aggregate_cannot_hide_poor_independent_recall(self):
        marks = criteria()
        marks["independent_recall"]["mark"] = 0
        result = assess_content(marks)
        self.assertEqual(result.score, 90)
        self.assertEqual(next_step("independent", assessment=result, assisted=False)["stage"],
                         "partial_hint")
