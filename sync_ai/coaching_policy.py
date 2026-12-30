"""Pure SyncCoach policy: no provider calls, persistence or general Sydney changes.

Assessments are subjective content evaluations, not acoustic measurements or
verified facts. Caller must authenticate, scope attempts and obtain consent
before storing or evaluating user content. No answer string matching.
"""
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

RUBRIC_VERSION = "interview-content-v1"
RUBRIC = MappingProxyType({
    "executive_communication": 20,
    "strategic_thinking": 20,
    "leadership_accountability": 15,
    "financial_reasoning": 15,
    "relevance_evidence": 10,
    "empathy_mission": 10,
    "independent_recall": 10,
})
PASS_SCORE = 80


class Stage(str, Enum):
    GUIDED = "guided"
    PARTIAL_HINT = "partial_hint"
    INDEPENDENT = "independent"
    COMPLETE = "complete"


@dataclass(frozen=True)
class Assessment:
    score: int
    rubric_version: str
    provenance: str
    evidence: tuple


def assess_content(criteria):
    """Aggregate rubric marks supplied by an evaluator, not by the learner.

    Each criterion is an integer 0–4 plus a specific supporting observation.
    All criteria required; no inferred score from missing data. The caller must
    verify evidence against actual answer content and record evaluator identity.
    """
    if not isinstance(criteria, dict) or set(criteria) != set(RUBRIC):
        raise ValueError("Complete versioned rubric required.")
    weighted = 0
    evidence = []
    for name, weight in RUBRIC.items():
        item = criteria[name]
        if not isinstance(item, dict) or set(item) != {"mark", "evidence"}:
            raise ValueError("Each criterion requires a mark and evidence.")
        mark, note = item["mark"], item["evidence"]
        if type(mark) is not int or not 0 <= mark <= 4:
            raise ValueError("Rubric marks must be integers 0–4.")
        if not isinstance(note, str) or not note.strip() or len(note) > 1000:
            raise ValueError("Specific bounded evidence required.")
        weighted += weight * mark
        evidence.append((name, mark, note.strip()))
    return Assessment((weighted + 2) // 4, RUBRIC_VERSION,
                      "subjective_content_evaluation", tuple(evidence))


def next_step(stage, *, intent="practice", assessment=None, assisted=None):
    """Return one next exercise decision, preserving stage on pause/change.

    Passing independent recall is impossible on an assisted attempt. User
    requests to stop, pause or change topic outrank assessment/progression.
    An assessment is a server-created validated record, never client input.
    """
    stage = Stage(stage)
    if intent not in {"practice", "simplify", "pause", "stop", "change", "resume"}:
        raise ValueError("Unsupported coaching intent.")
    if intent in {"pause", "stop", "change", "resume"}:
        return {"stage": stage.value, "action": intent}
    if intent == "simplify":
        return {"stage": Stage.GUIDED.value, "action": "one_smaller_question"}
    if stage == Stage.COMPLETE:
        return {"stage": stage.value, "action": "offer_next_exercise"}
    if assessment is None:
        return {"stage": stage.value, "action": "ask_one_question"}
    if (not isinstance(assessment, Assessment) or assessment.rubric_version != RUBRIC_VERSION
            or assessment.provenance != "subjective_content_evaluation"
            or type(assessment.score) is not int or not 0 <= assessment.score <= 100
            or type(assisted) is not bool):
        raise ValueError("Validated assessment and assistance status required.")
    recall = next((mark for name, mark, note in assessment.evidence if name == "independent_recall"), None)
    if type(recall) is not int or not 0 <= recall <= 4:
        raise ValueError("Independent recall evidence required.")
    if assessment.score < PASS_SCORE or (stage == Stage.INDEPENDENT and recall < 3):
        target = Stage.GUIDED if stage == Stage.GUIDED else Stage.PARTIAL_HINT
        return {"stage": target.value, "action": "specific_feedback_and_retry"}
    if stage == Stage.GUIDED:
        return {"stage": Stage.PARTIAL_HINT.value, "action": "fade_hints"}
    if stage == Stage.PARTIAL_HINT or assisted:
        return {"stage": Stage.INDEPENDENT.value, "action": "test_independent_recall"}
    return {"stage": Stage.COMPLETE.value, "action": "summarize_and_offer_next"}
