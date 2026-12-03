from datetime import date, timedelta
from unittest import TestCase
from sync_ai.availability_template import DAYS, materialize, validate_template


class AvailabilityTemplateTests(TestCase):
    def setUp(self):
        self.template = {day: [] for day in DAYS}

    def test_weekend_independent_and_protected(self):
        self.template["sat"] = [{"start": 600, "end": 660, "mode": "focus"}]
        self.template["sun"] = [{"start": 600, "end": 660, "mode": "protected"}]
        result = materialize(self.template, date(2026, 12, 5), "America/Chicago", days=2)
        self.assertEqual(len(result["windows"]), 1)
        self.assertEqual(result["windows"][0][1]-result["windows"][0][0], timedelta(hours=1))

    def test_overlap_and_missing_days(self):
        self.template["mon"] = [{"start": 60, "end": 120, "mode": "focus"},
                                {"start": 90, "end": 150, "mode": "mixed"}]
        with self.assertRaises(ValueError):
            validate_template(self.template)
        with self.assertRaises(ValueError):
            validate_template({})

    def test_dst_transition_skipped(self):
        self.template["sun"] = [{"start": 60, "end": 240, "mode": "focus"}]
        result = materialize(self.template, date(2026, 3, 8), "America/Chicago", days=1)
        self.assertEqual(result["windows"], [])
        self.assertEqual(result["skipped"][0]["reason"], "timezone_transition")
