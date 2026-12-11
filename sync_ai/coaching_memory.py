"""Unwired private coaching checkpoint service; no provider or calendar calls.

Only authenticated server callers may use it. Never expose evaluator parameters
to browsers. Data is separate from Forge, health and general Sydney chat.
"""
import os
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction

from customer_health.models import SyncCoachPractice
from .coaching_policy import assess_content, next_step, Stage
from .freelance_pilot_views import _founder_authorized

CONSENT_VERSION = "synccoach-memory-v1"
MAX_ATTEMPTS = 40


class CoachingDenied(RuntimeError):
    pass


class CoachingConflict(RuntimeError):
    pass


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Invalid coaching text.")
    return value.strip()


def _owner(user, *, write=False):
    if not _founder_authorized(user):
        raise CoachingDenied("Private coaching pilot only.")
    if write and os.getenv("SYNCCOACH_MEMORY_ENABLED") != "true":
        raise CoachingDenied("Coaching memory is disabled.")
    fresh = get_user_model().objects.select_for_update().get(pk=user.pk)
    if not _founder_authorized(fresh):
        raise CoachingDenied("Private coaching pilot only.")
    return fresh


def _snapshot(row):
    if row is None:
        return None
    return {
        "practice_id": str(row.practice_id), "revision": row.revision,
        "consent_version": row.consent_version, "category": row.category,
        "goal": row.goal, "question": row.question, "stage": row.stage,
        "attempts": row.attempts, "updated_at": row.updated_at.isoformat(),
    }


def _current(owner, practice_id, revision):
    row = SyncCoachPractice.objects.filter(user=owner).first()
    if (row is None or str(row.practice_id) != practice_id
            or type(revision) is not int or row.revision != revision):
        raise CoachingConflict("Practice changed; reload the current checkpoint.")
    if row.consent_version != CONSENT_VERSION:
        raise CoachingDenied("Renew coaching memory consent before writing.")
    return row


def _save(row):
    row.revision += 1
    row.save(update_fields=["stage", "attempts", "revision", "updated_at"])
    return _snapshot(row)


@transaction.atomic
def begin_practice(user, *, consent, category, goal, question):
    owner = _owner(user, write=True)
    if consent != CONSENT_VERSION or category != "interview":
        raise CoachingDenied("Explicit current memory consent and supported category required.")
    if SyncCoachPractice.objects.filter(user=owner).exists():
        raise CoachingConflict("Resume or delete the existing practice before creating another.")
    row = SyncCoachPractice.objects.create(
        user=owner, practice_id=uuid4(), consent_version=CONSENT_VERSION,
        category=category, goal=_text(goal, 500), question=_text(question, 1000),
    )
    return _snapshot(row)


@transaction.atomic
def read_practice(user):
    owner = _owner(user)
    return _snapshot(SyncCoachPractice.objects.filter(user=owner).first())


@transaction.atomic
def save_answer(user, *, practice_id, revision, answer):
    owner = _owner(user, write=True)
    row = _current(owner, practice_id, revision)
    if row.stage == Stage.COMPLETE.value or len(row.attempts) >= MAX_ATTEMPTS:
        raise CoachingConflict("Practice completed or attempt limit reached.")
    if row.attempts and row.attempts[-1]["assessment"] is None:
        raise CoachingConflict("Review the outstanding answer before adding another.")
    row.attempts = [*row.attempts, {
        "attempt_id": str(uuid4()), "stage": row.stage,
        "answer": _text(answer, 4000), "provenance": "user_reported",
        "assessment": None,
    }]
    return _save(row)


@transaction.atomic
def record_assessment(user, *, practice_id, revision, attempt_id, criteria,
                      evaluator_id, assisted):
    """Internal only: caller verifies evaluator evidence and assistance status."""
    owner = _owner(user, write=True)
    row = _current(owner, practice_id, revision)
    if (not row.attempts or row.attempts[-1]["attempt_id"] != attempt_id
            or row.attempts[-1]["assessment"] is not None):
        raise CoachingConflict("Assessment must reference the pending distinct answer.")
    if type(assisted) is not bool:
        raise ValueError("Verified assistance status required.")
    result = assess_content(criteria)
    attempt = dict(row.attempts[-1])
    # A guided question is never an independent attempt.
    assisted = assisted or attempt["stage"] != Stage.INDEPENDENT.value
    decision = next_step(row.stage, assessment=result, assisted=assisted)
    attempt["assessment"] = {
        "score": result.score, "rubric_version": result.rubric_version,
        "provenance": result.provenance, "evidence": [list(item) for item in result.evidence],
        "evaluator_id": _text(evaluator_id, 100), "assisted": assisted,
        "next_action": decision["action"],
    }
    row.stage = decision["stage"]
    row.attempts = [*row.attempts[:-1], attempt]
    return _save(row)


@transaction.atomic
def correct_latest_answer(user, *, practice_id, revision, attempt_id, answer):
    """Correction invalidates the old assessment and resets progression."""
    owner = _owner(user, write=True)
    row = _current(owner, practice_id, revision)
    if not row.attempts or row.attempts[-1]["attempt_id"] != attempt_id:
        raise CoachingConflict("Only the latest answer can be corrected in this pilot.")
    row.stage = Stage.GUIDED.value
    corrected = {
        "attempt_id": str(uuid4()), "stage": row.stage, "answer": _text(answer, 4000),
        "provenance": "user_reported", "assessment": None,
    }
    row.attempts = [*row.attempts[:-1], corrected]
    return _save(row)


@transaction.atomic
def delete_practice(user, *, practice_id, revision):
    """Delete saved content even when new memory writes are disabled."""
    owner = _owner(user)
    row = SyncCoachPractice.objects.filter(user=owner).first()
    if row is None:
        return False
    if (str(row.practice_id) != practice_id or type(revision) is not int
            or row.revision != revision):
        raise CoachingConflict("Practice changed; reload before deletion.")
    row.delete()
    return True
