from datetime import datetime, time, timedelta, timezone
from unittest import TestCase

from .coaching_preparation_policy import select_preparation


class PreparationPolicyTests(TestCase):
    now = datetime(2026, 12, 11, 16, tzinfo=timezone.utc)

    def candidate(self, key="event-1", hours=24, **overrides):
        return {"key": key, "category": "interview", "active": True,
                "start_at": self.now + timedelta(hours=hours), **overrides}

    def choose(self, **overrides):
        return select_preparation(**{
            "now": self.now, "opted_in": True, "timezone_name": "America/Chicago",
            "quiet_start": time(21), "quiet_end": time(7), "cadence": "daily",
            "candidates": [self.candidate()], **overrides,
        })

    def test_requires_explicit_opt_in_and_no_automatic_actions(self):
        self.assertIsNone(self.choose(opted_in=False))
        self.assertIsNone(self.choose(opted_in="true"))
        result = self.choose()
        self.assertEqual(result["occurrence_key"], "event-1")
        self.assertTrue(result["requires_user_action"])
        self.assertFalse(result["calendar_write"])
        self.assertFalse(result["microphone_activation"])

    def test_local_quiet_hours_wrap_midnight(self):
        for hour in (4, 12):  # 10 PM and 6 AM Central
            self.assertIsNone(self.choose(now=self.now.replace(hour=hour)))
        self.assertIsNone(self.choose(quiet_start=time(10), quiet_end=time(10)))
        self.assertIsNotNone(self.choose(now=self.now.replace(hour=13)))

    def test_frequency_and_deduplication(self):
        self.assertIsNone(self.choose(delivered_keys=["event-1"]))
        self.assertIsNone(self.choose(last_delivered=self.now - timedelta(hours=23)))
        self.assertIsNotNone(self.choose(last_delivered=self.now - timedelta(days=1)))
        self.assertIsNone(self.choose(cadence="weekly", last_delivered=self.now - timedelta(days=6)))

    def test_earliest_active_supported_future_event_only(self):
        candidates = [self.candidate("late", 48), self.candidate("early", 4),
                      self.candidate("past", -1), self.candidate("too-far", 80),
                      self.candidate("cancelled", 1, active=False),
                      self.candidate("unsupported", 2, category="other"),
                      self.candidate("naive", start_at=self.now.replace(tzinfo=None))]
        self.assertEqual(self.choose(candidates=candidates)["occurrence_key"], "early")
        self.assertEqual(self.choose(candidates=candidates, delivered_keys=["early"])["occurrence_key"], "late")
        self.assertIsNone(self.choose(candidates=candidates[2:]))

    def test_invalid_configuration_fails_closed(self):
        for overrides in ({"timezone_name": "invalid"}, {"cadence": "hourly"},
                          {"now": self.now.replace(tzinfo=None)}, {"quiet_start": "21:00"},
                          {"last_delivered": self.now.replace(tzinfo=None)}):
            with self.assertRaises(ValueError):
                self.choose(**overrides)
