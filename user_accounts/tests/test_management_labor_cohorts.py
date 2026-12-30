import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from user_accounts.services.management_labor_cohorts import VerifiedLaborJob,management_labor_cohorts


class LaborCohortTests(unittest.TestCase):
    def test_exact_scope_and_separate_verified_bases(self):
        now=datetime(2027,1,1,tzinfo=timezone.utc)
        start=now-timedelta(days=30)
        base=VerifiedLaborJob(1,1,21,"standard",now-timedelta(days=1),True,True,True,
            7200,1800,900,0,0,0,0,5400,True,7200,True)
        rows=[replace(base,ticket_id=i,approved_correction_count=int(i==2)) for i in range(1,6)]
        rows += [replace(base,ticket_id=6,missing_timestamp_count=1),
                 replace(base,ticket_id=7,pending_correction_count=1),
                 replace(base,ticket_id=8,service_leaf_id=22), # panel vs outlet
                 replace(base,ticket_id=9,complexity_key="complex"),
                 replace(base,ticket_id=10,complexity_verified=False),
                 replace(base,ticket_id=11,business_id=2),
                 replace(base,ticket_id=12,billed_labor_verified=False),
                 replace(base,ticket_id=13,excluded=True),
                 replace(base,ticket_id=14,completed_at=start-timedelta(days=1)),
                 replace(base,ticket_id=15),replace(base,ticket_id=15)]
        result=management_labor_cohorts(rows,business_id=1,starts_at=start,ends_at=now)
        a=next(x for x in result["cohorts"] if x["service_leaf_id"]==21 and x["complexity_key"]=="standard")
        self.assertEqual(a["observed_jobs"],8)
        self.assertEqual(a["complete_active_labor_jobs"],6)
        self.assertEqual(a["actual_vs_quoted_labor"]["sample_count"],6)
        self.assertEqual(a["actual_vs_billed_labor"]["sample_count"],5)
        self.assertEqual(a["actual_vs_quoted_labor"]["difference"]["median_hours"],0.5)
        self.assertEqual(a["active_labor"]["median_hours"],2.0)
        self.assertEqual(a["travel"]["median_hours"],0.5)
        self.assertEqual(a["parts_pause"]["median_hours"],0.25)
        self.assertEqual(a["missing_timestamp_count"],1)
        self.assertEqual(a["approved_correction_count"],1)
        self.assertEqual(a["pending_correction_count"],1)
        self.assertEqual(result["duplicate_ticket_count_held"],1)
        self.assertEqual(result["unverified_service_or_complexity_jobs"],1)
        for row in result["cohorts"]:
            if row is not a:
                self.assertIsNone(row["active_labor"]["median_hours"])
        self.assertNotIn("technician_id",str(result))
