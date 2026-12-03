from unittest import TestCase
from sync_ai.scheduling_preferences import default_preferences, validate_preferences


class SchedulingPreferencesTests(TestCase):
    def test_defaults_are_independent_and_safe(self):
        a, b = default_preferences(), default_preferences()
        a["availability"]["sat"].append({"start": 600, "end": 660, "mode": "focus"})
        self.assertEqual(b["availability"]["sat"], [])
        self.assertFalse(validate_preferences(a)["auto_adjust_requested"])

    def test_rejects_billing_or_identity_fields(self):
        for field in ("plan", "user_id", "automation_active"):
            data = default_preferences()
            data[field] = True
            with self.assertRaises(ValueError):
                validate_preferences(data)

    def test_rejects_invalid_preferences(self):
        for field, value in (("timezone", "not/a/zone"), ("weights", {"work": 99}),
                             ("auto_adjust_requested", "true"), ("horizon", "yearly")):
            data = default_preferences()
            data[field] = value
            with self.assertRaises(ValueError):
                validate_preferences(data)

    def test_valid_custom_weekend(self):
        data = default_preferences()
        data["weights"] = {"family": 70, "work": 30}
        data["availability"]["sat"] = [{"start": 540, "end": 600, "mode": "focus"}]
        data["availability"]["sun"] = [{"start": 540, "end": 600, "mode": "protected"}]
        self.assertEqual(validate_preferences(data), data)
