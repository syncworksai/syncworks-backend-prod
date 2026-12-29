from copy import deepcopy

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from rest_framework.test import APIClient, APITestCase

from platform_social.models import GroupMembership, SocialGroup
from user_accounts.models.audit import AuditLog
from user_accounts.models.personal_finance import FinanceAccount, FinanceIncomeSource
from .models import HouseholdMemberSettings, HouseholdProfile
from .finance_review_lab import LabError, SCOPES, empty_scopes, preview

User = get_user_model()
BASE = {"household": "home-demo", "viewer": "alex", "period": "weekly", "events": []}


def flags(**changes):
    return {**empty_scopes(), **changes}


def grant(event_id="e1", actor="sam", owner="sam", revision=1, **changes):
    return {"id": event_id, "type": "grant", "household": "home-demo", "actor": actor,
            "owner": owner, "revision": revision, "scopes": flags(**changes)}


def command(kind, event_id, member):
    return {"id": event_id, "type": kind, "household": "home-demo", "actor": "alex", "member": member}


def invite(kind, event_id, actor="alex", **changes):
    return {"id": event_id, "type": kind, "household": "home-demo", "actor": actor, **changes}


def join_new_member():
    return [
        invite("invite_issue", "e2", member="pending"),
        invite("invite_accept", "e3", actor="pending", invite_id="e2"),
        invite("invite_admit", "e4", invite_id="e2"),
    ]


def member(rows, name):
    return next((row for row in rows if row["person"] == name), None)


class HouseholdFinanceSimulationTests(SimpleTestCase):
    """Pure engine tests cannot access the database at all."""

    def run_case(self, events=(), **changes):
        return preview({**BASE, **changes, "events": list(events)})

    def test_default_private_daily_weekly_receipt_review_no_balance_or_payment_claim(self):
        weekly = self.run_case()
        self.assertEqual(weekly["source"], "SYNTHETIC_HOUSEHOLD_FINANCE_LAB")
        self.assertEqual(member(weekly["members"], "sam")["details"], {})
        self.assertIsNone(member(weekly["whitney"]["members"], "sam"))
        self.assertEqual(weekly["whitney"]["balance_status"], "NOT_VERIFIED")
        self.assertEqual(weekly["whitney"]["delivery"], "NOT_SENT_NO_ACTION")
        self.assertEqual(weekly["live_actions"], {"records_written": False, "money_moved": False, "messages_sent": False, "provider_called": False})
        reminder = next(row for row in weekly["whitney"]["draft_reminders"] if row["kind"] == "RECEIPT_REVIEW")
        self.assertIn("does not prove", reminder["draft"])
        self.assertEqual(self.run_case(period="daily")["through"], "2026-12-29")
        self.assertEqual(weekly["through"], "2027-01-04")

    def test_explicit_owner_category_and_ai_scopes_are_independent(self):
        human_only = self.run_case([grant(bills=True)])
        self.assertEqual(member(human_only["members"], "sam")["details"]["bills"][0]["name"], "Demo insurance")
        self.assertIsNone(member(human_only["whitney"]["members"], "sam"))
        ai_bills = self.run_case([grant(bills=True, with_ai=True)])
        data = member(ai_bills["whitney"]["members"], "sam")["details"]
        self.assertIn("bills", data)
        self.assertNotIn("expected_income", data)
        self.assertNotIn("balance", data)
        ai_more = self.run_case([grant(bills=True, income=True, balances=True, transactions=True, debt_plan=True, with_ai=True)])
        data = member(ai_more["whitney"]["members"], "sam")["details"]
        self.assertEqual(data["next_recorded_paycheck"]["status"], "EXPECTED_NOT_VERIFIED")
        self.assertEqual(data["next_recorded_paycheck"]["date"], "2026-12-30")
        self.assertNotIn("balance", data)
        self.assertNotIn("transaction_category_totals", data)
        self.assertEqual(member(ai_more["members"], "sam")["details"]["balance"]["status"], "NOT_BANK_VERIFIED")
        self.assertIn("debt_plan", data)
        self.assertEqual(ai_more["whitney"]["upcoming_demo_expected_income"], "600.00")
        self.assertEqual(self.run_case([grant(bills=True, income=True, with_ai=True)], period="daily")["whitney"]["upcoming_demo_expected_income"], "0")

    def test_revocation_category_change_and_audience_drift_fail_closed(self):
        first = grant(bills=True, income=True, with_ai=True)
        revoke = {"id": "e2", "type": "revoke", "household": "home-demo", "actor": "sam", "owner": "sam"}
        self.assertIsNone(member(self.run_case([first, revoke])["whitney"]["members"], "sam"))
        change = {"id": "e2", "type": "preference", "household": "home-demo", "actor": "sam", "owner": "sam",
                  "scopes": flags(bills=True, income=True, with_ai=True)}
        self.assertIsNone(member(self.run_case([first, change])["whitney"]["members"], "sam"))
        new_membership = [first, *join_new_member()]
        expanded = self.run_case(new_membership)
        self.assertEqual(expanded["audience_revision"], 2)
        self.assertEqual(member(expanded["members"], "sam")["details"], {})
        self.assertIsNone(member(self.run_case(new_membership, viewer="pending")["whitney"]["members"], "sam"))
        with self.assertRaises(LabError):
            self.run_case([*new_membership, grant("e5", revision=1, bills=True)])
        reconfirmed = self.run_case([*new_membership, grant("e5", revision=2, bills=True, with_ai=True)])
        self.assertIn("bills", member(reconfirmed["whitney"]["members"], "sam")["details"])
        removed = command("remove", "e2", "sam")
        with self.assertRaises(LabError) as caught:
            self.run_case([first, removed], viewer="sam")
        self.assertTrue(caught.exception.forbidden)
        rejoined = self.run_case([first, removed, command("join", "e3", "sam")])
        self.assertEqual(member(rejoined["members"], "sam")["details"], {})

    def test_other_household_invited_and_admin_cannot_bypass_or_grant_for_owner(self):
        for viewer in ("visitor", "pending", "admin"):
            with self.assertRaises(LabError) as caught:
                self.run_case(viewer=viewer)
            self.assertTrue(caught.exception.forbidden)
        with self.assertRaises(LabError):
            self.run_case(household="other-demo", viewer="alex")
        other = self.run_case(household="other-demo", viewer="visitor")
        self.assertEqual([row["person"] for row in other["members"]], ["visitor"])
        for actor in ("alex", "admin", "pending"):
            with self.assertRaises(LabError):
                self.run_case([grant(actor=actor, owner="sam", bills=True)])
        with self.assertRaises(LabError):
            self.run_case([grant(), grant()])  # duplicate event id
        with self.assertRaises(LabError):
            preview({**BASE, "user_id": 123})

    def test_invite_issue_target_accept_manager_approval_revocation_and_expiry(self):
        issue = invite("invite_issue", "e1", member="pending")
        accept = invite("invite_accept", "e2", actor="pending", invite_id="e1")
        approve = invite("invite_admit", "e3", invite_id="e1")
        initial = self.run_case([issue])
        self.assertEqual(initial["invite"], {"id": "e1", "target": "pending", "status": "ISSUED",
                                               "hours_remaining": 24, "simulated": True, "shareable_token": False})
        requested = self.run_case([issue, accept])
        self.assertEqual(requested["invite"]["status"], "REQUESTED")
        self.assertEqual(requested["audience_revision"], 1)
        with self.assertRaises(LabError):
            self.run_case([issue, accept], viewer="pending")
        # Manager approval admits the target, but no existing sharing grant
        # carries forward. An invitation status is not a financial receipt.
        admitted = self.run_case([issue, accept, approve], viewer="pending")
        self.assertEqual(admitted["audience_revision"], 2)
        self.assertEqual(member(admitted["members"], "alex")["details"], {})
        self.assertIsNone(admitted["invite"])
        owner = self.run_case([issue, accept, approve])
        self.assertEqual(owner["invite"]["status"], "USED")
        self.assertEqual(member(owner["members"], "pending")["details"], {})
        for events in (
            [invite("invite_issue", "e1", actor="sam", member="pending")],
            [issue, invite("invite_accept", "e2", actor="visitor", invite_id="e1")],
            [issue, invite("invite_accept", "e2", actor="pending", invite_id="fake")],
            [issue, invite("invite_admit", "e2", invite_id="e1")],
            [issue, accept, invite("invite_admit", "e3", actor="sam", invite_id="e1")],
            [issue, accept, invite("invite_accept", "e3", actor="pending", invite_id="e1")],
            [issue, accept, approve, invite("invite_accept", "e4", actor="pending", invite_id="e1")],
            [command("join", "e1", "pending")],
            [command("remove", "e1", "pending"), command("join", "e2", "pending")],
        ):
            with self.assertRaises(LabError):
                self.run_case(events)
        revoke = invite("invite_revoke", "e3", invite_id="e1")
        self.assertEqual(self.run_case([issue, accept, revoke])["invite"]["status"], "REVOKED")
        with self.assertRaises(LabError):
            self.run_case([issue, accept, revoke, invite("invite_admit", "e4", invite_id="e1")])
        advance = invite("invite_advance_time", "e2")
        self.assertEqual(self.run_case([issue, advance])["invite"]["status"], "EXPIRED")
        self.assertEqual(self.run_case([issue, advance])["invite"]["hours_remaining"], 0)
        with self.assertRaises(LabError):
            self.run_case([issue, advance, invite("invite_accept", "e3", actor="pending", invite_id="e1")])
        self.assertEqual(self.run_case([issue, command("remove", "e2", "sam")])["invite"]["status"], "AUDIENCE_CHANGED")
        with self.assertRaises(LabError):
            self.run_case([issue, command("remove", "e2", "sam"), invite("invite_accept", "e3", actor="pending", invite_id="e1")])

    def test_invalid_and_ambiguous_receipts_fail_closed(self):
        with self.assertRaises(LabError):
            self.run_case([{"id": "e1", "type": "grant", "household": "home-demo",
                            "actor": "sam", "owner": "sam", "revision": 1}])
        malformed = grant()
        malformed["scopes"] = {"bills": True}
        with self.assertRaises(LabError):
            self.run_case([malformed])
        wrong = grant()
        wrong["revision"] = True
        with self.assertRaises(LabError):
            self.run_case([wrong])


class HouseholdFinanceLabAccessTests(APITestCase):
    def test_actual_founder_guard_and_no_records_provider_or_workspace_reads(self):
        founder = User.objects.create_user(username="finance-lab-founder", email="jacoblord7@outlook.com")
        admin = User.objects.create_user(username="finance-lab-admin", email="lab-admin@example.test", is_superuser=True, is_staff=True)
        regular = User.objects.create_user(username="finance-lab-user", email="lab-user@example.test")
        client = APIClient()
        route = "/api/v1/household/finance-review-lab/"
        for user in (admin, regular):
            client.force_authenticate(user)
            self.assertEqual(client.get(route).status_code, 403)
            self.assertEqual(client.post(route, BASE, format="json").status_code, 403)
        client.force_authenticate(founder)
        counts = (FinanceAccount.objects.count(), FinanceIncomeSource.objects.count(), HouseholdProfile.objects.count(), HouseholdMemberSettings.objects.count(), AuditLog.objects.count())
        initial = client.get(route)
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.data["viewer_account_id"], founder.pk)
        self.assertIn("no-store", initial["Cache-Control"])
        response = client.post(route, {**BASE, "events": [grant(income=True, with_ai=True)]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["viewer_account_id"], founder.pk)
        self.assertEqual(member(response.data["whitney"]["members"], "sam")["details"]["next_recorded_paycheck"]["date"], "2026-12-30")
        issued = client.post(route, {**BASE, "events": [invite("invite_issue", "e1", member="pending")]}, format="json")
        self.assertEqual(issued.status_code, 200)
        self.assertEqual(issued.data["invite"]["status"], "ISSUED")
        self.assertFalse(issued.data["invite"]["shareable_token"])
        denied = client.post(route, {**BASE, "viewer": "pending"}, format="json")
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(counts, (FinanceAccount.objects.count(), FinanceIncomeSource.objects.count(), HouseholdProfile.objects.count(), HouseholdMemberSettings.objects.count(), AuditLog.objects.count()))

    def test_existing_household_identities_immutable_and_finance_get_does_not_initialize_members(self):
        owner = User.objects.create_user(username="household-immutable", email="immutable@example.test")
        member = User.objects.create_user(username="household-uninitialized", email="uninitialized@example.test")
        group = SocialGroup.objects.create(name="Fixture home", kind=SocialGroup.Kind.HOUSEHOLD, visibility=SocialGroup.Visibility.INVITE_ONLY, created_by=owner)
        other_group = SocialGroup.objects.create(name="Fixture other", kind=SocialGroup.Kind.HOUSEHOLD, visibility=SocialGroup.Visibility.PRIVATE, created_by=owner)
        for g in (group, other_group):
            GroupMembership.objects.create(group=g, user=owner, role=GroupMembership.Role.OWNER, status=GroupMembership.Status.ACTIVE)
        GroupMembership.objects.create(group=group, user=member, role=GroupMembership.Role.MEMBER, status=GroupMembership.Status.ACTIVE)
        home = HouseholdProfile.objects.create(group=group, created_by=owner)
        other = HouseholdProfile.objects.create(group=other_group, created_by=owner)
        settings = HouseholdMemberSettings.objects.create(household=home, user=owner)
        client = APIClient();client.force_authenticate(owner)
        self.assertEqual(client.patch(f"/api/v1/household/households/{home.pk}/", {"group": other_group.pk}, format="json").status_code, 400)
        self.assertEqual(client.patch(f"/api/v1/household/member-settings/{settings.pk}/", {"household": other.pk}, format="json").status_code, 400)
        self.assertEqual(client.get(f"/api/v1/household/households/{home.pk}/finance/").status_code, 200)
        self.assertFalse(HouseholdMemberSettings.objects.filter(household=home, user=member).exists())
        settings.refresh_from_db();home.refresh_from_db()
        self.assertEqual(settings.household_id, home.pk);self.assertEqual(home.group_id, group.pk)
