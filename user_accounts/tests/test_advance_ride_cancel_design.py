"""Pure held policy tests; no DB state or real routing."""
from dataclasses import FrozenInstanceError
from datetime import date, datetime, time, timezone
from django.test import SimpleTestCase
from user_accounts.services.advance_ride_cancel_design import (
    reviewed_snapshot, propose_cancellation, acknowledge_cancellation, TripRevision, propose_change, reviewed_priority,
)

UTC=timezone.utc


class AdvanceRideCancellationPolicyDesignTests(SimpleTestCase):
    def snapshot(self,**overrides):
        return reviewed_snapshot(**dict({"policy_revision":"held-v1","timezone_name":"America/Kentucky/Louisville",
            "ride_date":date(2027,1,2),"pickup_time":time(9),"cancellation_time":time(8)},**overrides))

    def test_priority_is_only_explicit_preference(self):
        self.assertEqual(reviewed_priority(),"STANDARD")
        self.assertEqual(reviewed_priority("TIME_SENSITIVE"),"TIME_SENSITIVE")
        for rejected in ("EMERGENCY","MEDICAL","VIP",True,[]):
            with self.assertRaises(ValueError):reviewed_priority(rejected)

    def test_local_cutoff_and_snapshot_immutable(self):
        eastern=self.snapshot()
        central=self.snapshot(timezone_name="America/Chicago")
        self.assertEqual(eastern.cutoff,datetime(2027,1,2,13,tzinfo=UTC))
        self.assertEqual(central.cutoff,datetime(2027,1,2,14,tzinfo=UTC))
        self.assertIn("free",eastern.free_terms);self.assertIn("No automatic fee",eastern.late_terms)
        with self.assertRaises(FrozenInstanceError):eastern.cutoff=central.cutoff

    def test_cutoff_capped_at_pickup_start_and_inclusive(self):
        snapshot=self.snapshot(pickup_time=time(7))
        self.assertEqual(snapshot.cutoff,snapshot.pickup_start)
        plan=propose_cancellation(snapshot=snapshot,status="REQUESTED",requested_at=snapshot.cutoff)
        self.assertTrue(plan.free_by_request_time);self.assertEqual(plan.proposed_status,"CANCELLED")
        self.assertFalse(plan.automatic_fee);self.assertFalse(plan.requires_owner_acknowledgement)

    def test_dst_gap_and_fold_fail_closed(self):
        for day,clock in ((date(2027,3,14),time(2,30)),(date(2027,11,7),time(1,30))):
            with self.assertRaises(ValueError):self.snapshot(ride_date=day,cancellation_time=clock)
            with self.assertRaises(ValueError):self.snapshot(ride_date=day,pickup_time=clock)

    def test_preaccept_before_vs_late_manual(self):
        snapshot=self.snapshot()
        early=propose_cancellation(snapshot=snapshot,status="REQUESTED",requested_at=datetime(2027,1,2,12,59,tzinfo=UTC))
        late=propose_cancellation(snapshot=snapshot,status="REQUESTED",requested_at=datetime(2027,1,2,13,1,tzinfo=UTC))
        self.assertEqual(early.proposed_status,"CANCELLED")
        self.assertEqual(early.event,"CUSTOMER_WITHDRAWN_PREACCEPT")
        self.assertEqual(late.proposed_status,"CANCELLATION_REVIEW")
        self.assertTrue(late.requires_owner_acknowledgement)
        self.assertFalse(late.free_by_request_time);self.assertFalse(late.automatic_fee)

    def test_accepted_before_cutoff_owner_ack_later_uses_customer_time(self):
        snapshot=self.snapshot()
        plan=propose_cancellation(snapshot=snapshot,status="ACCEPTED",requested_at=snapshot.cutoff)
        self.assertEqual(plan.proposed_status,"CANCELLATION_REQUESTED")
        self.assertTrue(plan.requires_owner_acknowledgement)
        ack=acknowledge_cancellation(plan=plan,owner_acknowledged_at=datetime(2027,1,2,14,tzinfo=UTC))
        self.assertEqual(ack.proposed_status,"CANCELLED")
        self.assertEqual(ack.requested_at,snapshot.cutoff);self.assertTrue(ack.free_by_request_time)
        self.assertFalse(ack.automatic_fee)

    def test_accepted_after_cutoff_manual_no_fee_and_postwork_no_silent_cancel(self):
        snapshot=self.snapshot()
        plan=propose_cancellation(snapshot=snapshot,status="ACCEPTED",requested_at=datetime(2027,1,2,13,1,tzinfo=UTC))
        self.assertEqual(plan.proposed_status,"CANCELLATION_REVIEW")
        late=acknowledge_cancellation(plan=plan,owner_acknowledged_at=datetime(2027,1,2,13,5,tzinfo=UTC))
        self.assertFalse(late.free_by_request_time);self.assertFalse(late.automatic_fee)
        started=acknowledge_cancellation(plan=plan,owner_acknowledged_at=datetime(2027,1,2,14,tzinfo=UTC),work_started=True)
        self.assertIsNone(started.proposed_status);self.assertEqual(started.event,"POST_WORK_MANUAL_REVIEW")
        work=propose_cancellation(snapshot=snapshot,status="IN_PROGRESS",requested_at=snapshot.cutoff)
        self.assertEqual(work.proposed_status,"IN_PROGRESS");self.assertEqual(work.event,"POST_WORK_MANUAL_REVIEW")

    def test_terminal_and_naive_and_invalid_acknowledgements(self):
        snapshot=self.snapshot()
        terminal=propose_cancellation(snapshot=snapshot,status="DECLINED",requested_at=snapshot.cutoff)
        self.assertEqual(terminal.proposed_status,"DECLINED")
        with self.assertRaises(ValueError):acknowledge_cancellation(plan=terminal,owner_acknowledged_at=snapshot.cutoff)
        with self.assertRaises(ValueError):propose_cancellation(snapshot=snapshot,status="REQUESTED",requested_at=datetime(2027,1,2,8))
        plan=propose_cancellation(snapshot=snapshot,status="ACCEPTED",requested_at=snapshot.cutoff)
        with self.assertRaises(ValueError):acknowledge_cancellation(plan=plan,owner_acknowledged_at=datetime(2027,1,2,12,tzinfo=UTC))

    def test_proposed_change_preserves_current_trip_requires_revalidation(self):
        current=TripRevision("old",datetime(2027,1,2,14,tzinfo=UTC),"1 Fictional Pickup","2 Fictional Destination","40202","40018",1)
        proposed=TripRevision("new",datetime(2027,1,3,14,tzinfo=UTC),"3 Fictional Pickup","4 Fictional Destination","40202","40018",2)
        plan=propose_change(current=current,proposed=proposed,status="ACCEPTED",requested_at=datetime(2027,1,1,14,tzinfo=UTC))
        self.assertEqual(plan.current,current);self.assertEqual(plan.proposed,proposed)
        self.assertEqual(plan.current.pickup_address,"1 Fictional Pickup")
        self.assertTrue(plan.owner_acknowledgement_required);self.assertTrue(plan.revalidation_required)
        self.assertFalse(plan.overwrote_current);self.assertFalse(plan.automatic_fee)
        with self.assertRaises(FrozenInstanceError):plan.current.pickup_address="changed"
        with self.assertRaises(ValueError):propose_change(current=current,proposed=proposed,status="ACCEPTED",requested_at=datetime(2027,1,1,14,tzinfo=UTC),work_started=True)
