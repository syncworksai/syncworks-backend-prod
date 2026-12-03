from datetime import datetime, timedelta, timezone
from unittest import TestCase

from sync_ai.balanced_planner import FlexibleTask, propose, estimate_minutes


class BalancedPlannerTests(TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 4, 9, tzinfo=timezone.utc)
        self.end = self.start + timedelta(hours=4)

    def task(self, key, area="personal", **kwargs):
        values = dict(id=key, area=area, minutes=30, deadline=self.end,
                      flexible=True, dependencies_complete=True)
        values.update(kwargs)
        return FlexibleTask(**values)

    def test_balance_and_fixed_commitment(self):
        busy = [(self.start, self.start + timedelta(hours=1))]
        result = propose([self.task("a"), self.task("b"), self.task("c", "business")],
                         [(self.start, self.end)], busy, {"personal": 60})
        self.assertEqual(result["proposed"][0]["id"], "c")
        self.assertGreaterEqual(result["proposed"][0]["start"], busy[0][1])
        self.assertEqual(result["allocated_minutes"], {"personal": 120, "business": 30})
        for first, second in zip(result["proposed"], result["proposed"][1:]):
            self.assertLessEqual(first["end"], second["start"])

    def test_refuses_unauthorized_blocked_and_infeasible_tasks(self):
        result = propose([self.task("a", flexible=False),
                          self.task("b", dependencies_complete=False),
                          self.task("c", deadline=self.start + timedelta(minutes=10))],
                         [(self.start, self.end)], [])
        self.assertEqual(result["proposed"], [])
        self.assertEqual(len(result["skipped"]), 3)

    def test_priority_and_determinism(self):
        tasks = [self.task("a"), self.task("b", "business", priority=2)]
        first = propose(tasks, [(self.start, self.end)], [])
        self.assertEqual(first["proposed"][0]["id"], "b")
        self.assertEqual(first, propose(reversed(tasks), [(self.start, self.end)], []))

    def test_rejects_duplicate_and_naive_input(self):
        with self.assertRaises(ValueError):
            propose([self.task("a"), self.task("a")], [(self.start, self.end)], [])
        with self.assertRaises(ValueError):
            propose([], [(self.start.replace(tzinfo=None), self.end)], [])

    def test_custom_weights_and_excluded_area(self):
        tasks = [self.task("a"), self.task("b", "business"), self.task("c", "other")]
        result = propose(tasks, [(self.start, self.end)], [],
                         {"personal": 30, "business": 60},
                         weights={"personal": 25, "business": 75})
        self.assertEqual(result["proposed"][0]["id"], "b")
        self.assertIn(("c", "area_not_allocated"), result["skipped"])

    def test_invalid_weights(self):
        with self.assertRaises(ValueError):
            propose([], [(self.start, self.end)], [], weights={"personal": 90})

    def test_duration_learning(self):
        self.assertEqual(estimate_minutes(30, [45, 60]), 30)
        self.assertEqual(estimate_minutes(30, [45, 50, 120]), 50)
        self.assertEqual(estimate_minutes(30, [0, -1, True, 50]), 30)
