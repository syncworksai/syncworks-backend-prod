from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from sync_ai.calendar_planning_preview import build_preview
from sync_ai.scheduling_preferences import default_preferences


class CalendarPlanningPreviewTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 14, tzinfo=timezone.utc)
        self.p = default_preferences()
        self.p["availability"]["mon"] = [{"start": 480, "end": 720, "mode": "focus"}]

    def row(self, key, **kwargs):
        fields = dict(pk=key, title=str(key), metadata={}, recurrence_rule="",
                      start_at=self.now, end_at=self.now+timedelta(hours=1),
                      arrival_buffer_minutes=0, all_day=False)
        fields.update(kwargs)
        return SimpleNamespace(**fields)

    def task(self, key, **changes):
        meta = dict(entity_type="TASK", task_status="OPEN", task_unscheduled=True,
                    fixed=False, planning_flexible=True, planning_dependencies_complete=True,
                    planning_mode="focus", planning_area="work", planning_minutes=30,
                    planning_deadline=(self.now+timedelta(hours=4)).isoformat(),
                    task_priority="NORMAL")
        meta.update(changes)
        return self.row(key, metadata=meta)

    def test_respects_commitment_and_reports_legacy_tasks(self):
        legacy = self.row(3, metadata={"entity_type":"TASK","task_status":"OPEN","task_unscheduled":True})
        r = build_preview(self.p, [self.row(1), self.task(2), legacy], self.now)
        self.assertEqual(r["status"], "preview")
        self.assertEqual(r["proposed"][0]["start"], self.now+timedelta(hours=1))
        self.assertEqual(r["skipped"][0]["reason"], "planning_metadata_required")
        self.assertFalse(r["calendar_changed"])

    def test_protected_time_and_unknown_recurrence(self):
        self.assertEqual(build_preview(self.p, [self.row(1, recurrence_rule="FREQ=WEEKLY")], self.now)["status"], "recurrence_requires_review")
        self.p["availability"]["mon"][0]["mode"] = "protected"
        self.assertEqual(build_preview(self.p, [self.task(2)], self.now)["proposed"], [])

    def test_nonweekly_not_claimed(self):
        self.p["horizon"] = "monthly"
        self.assertEqual(build_preview(self.p, [], self.now)["status"], "unsupported_horizon")
