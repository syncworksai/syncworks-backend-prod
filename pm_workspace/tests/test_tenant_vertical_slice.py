from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from pm_workspace.lifecycle_models import PMOccupancy
from pm_workspace.communication_models import PMConversation
from pm_workspace.models import (
    PMDocumentPacket,
    PMLedgerEntry,
    PMLease,
    PMProperty,
    PMTenant,
    PMTenantInvitation,
    PMUnit,
    PMWorkspace,
)
from pm_workspace.workorder_models import PMWorkOrder


User = get_user_model()


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    FRONTEND_BASE_URL="https://syncworksapp.com",
)
class PMTenantVerticalSliceTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="pm-owner",
            email="owner@example.com",
            password="safe-password-123",
        )
        self.tenant_user = User.objects.create_user(
            username="pm-tenant",
            email="tenant@example.com",
            password="safe-password-123",
        )
        self.workspace = PMWorkspace.objects.create(
            owner=self.owner,
            name="Blue Ridge Property Management",
            office_email="office@example.com",
            tenant_email="tenants@example.com",
        )
        self.property = PMProperty.objects.create(
            workspace=self.workspace,
            name="Oak Terrace",
            address="100 Oak Street",
            city="Montgomery",
            state="AL",
            zip="36104",
            created_by=self.owner,
        )
        self.unit = PMUnit.objects.create(
            workspace=self.workspace,
            property=self.property,
            label="2B",
            market_rent=Decimal("1250.00"),
        )
        self.tenant = PMTenant.objects.create(
            workspace=self.workspace,
            first_name="Taylor",
            last_name="Tenant",
            email="tenant@example.com",
            move_in_date=timezone.localdate(),
            property_name=self.property.name,
            unit_label=self.unit.label,
            monthly_rent=Decimal("1250.00"),
            created_by=self.owner,
        )


    def test_recurring_month_freezes_approved_terms_and_never_rebalances_posted_history(self):
        from datetime import date
        from django.core.management import call_command
        from pm_workspace.lease_billing_engine import normalize_setup, recurring_month_decision, PACKET
        import io
        lease = self.create_active_lease()
        lease.start_date = date(2024, 1, 1)
        lease.end_date = date(2024, 12, 31)
        lease.converts_to_month_to_month = True
        lease.section8 = True
        lease.monthly_rent = Decimal("1250.00")
        lease.tenant_portion = Decimal("1000.00")
        lease.assistance_portion = Decimal("250.00")
        lease.save()
        payload = {"active":True,"billing_start_date":"2024-01-01","due_day":1,
                   "late_fee_amount":"0.00","auto_late_fees":False,
                   "verified_through":"2030-02","source_note":"Synthetic approved continuing lease terms"}
        setup = normalize_setup(payload, lease)
        packet = PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            packet_type=PACKET,template_name="Synthetic recurring setup",field_data=setup)
        jan = date(2030, 1, 1)
        self.assertEqual(recurring_month_decision(self.tenant,lease,{**setup,"standing_terms":None},jan)["state"],"REVIEW_TERMS")
        receipt = PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=jan,entry_type="PAYMENT",category="RENT_TENANT",amount=Decimal("100.00"),payment_method="OTHER")
        count = self.tenant.ledger_entries.count()
        call_command("sync_pm_lease_billing",as_of=str(jan),dry_run=True,stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count)
        call_command("sync_pm_lease_billing",as_of=str(jan),stdout=io.StringIO())
        rows = self.tenant.ledger_entries.filter(entry_date=jan,entry_type="CHARGE")
        self.assertEqual(sorted((r.category,r.amount) for r in rows),
            [("RENT_HOUSING",Decimal("250.00")),("RENT_TENANT",Decimal("1000.00"))])
        self.assertEqual(self.tenant.ledger_entries.count(),count+2)
        call_command("sync_pm_lease_billing",as_of=str(jan),stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count+2)
        receipt.refresh_from_db()
        self.assertEqual(receipt.amount,Decimal("100.00"))
        feb = date(2030, 2, 1)
        lease.tenant_portion=Decimal("1100.00");lease.assistance_portion=Decimal("150.00")
        lease.save(update_fields=["tenant_portion","assistance_portion"])
        self.assertEqual(recurring_month_decision(self.tenant,lease,setup,feb)["state"],"REVIEW_TERMS")
        call_command("sync_pm_lease_billing",as_of=str(feb),stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count+2)
        lease.tenant_portion=Decimal("1000.00");lease.assistance_portion=Decimal("250.00")
        lease.save(update_fields=["tenant_portion","assistance_portion"])
        partial=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=feb,entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("1.00"))
        self.assertEqual(recurring_month_decision(self.tenant,lease,setup,feb)["state"],"REVIEW_POSTED_MONTH")
        call_command("sync_pm_lease_billing",as_of=str(feb),stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count+3)
        partial.refresh_from_db();self.assertEqual(partial.amount,Decimal("1.00"))
        march=date(2030,3,1)
        self.assertEqual(recurring_month_decision(self.tenant,lease,setup,march)["state"],"REVIEW_SPLIT")
        call_command("sync_pm_lease_billing",as_of=str(march),stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count+3)
        lease.converts_to_month_to_month=False
        lease.save(update_fields=["converts_to_month_to_month"])
        self.assertEqual(recurring_month_decision(self.tenant,lease,setup,march)["state"],"LEASE_NOT_CONTINUING")
        packet.field_data={**setup,"active":False};packet.save(update_fields=["field_data"])
        call_command("sync_pm_lease_billing",as_of=str(march),stdout=io.StringIO())
        self.assertEqual(self.tenant.ledger_entries.count(),count+3)

    def test_approved_charge_scope_and_evidence_deduplication(self):
        self.create_active_lease()
        day = timezone.localdate()
        order = PMWorkOrder.objects.create(workspace=self.workspace, property=self.property,
            unit=self.unit, tenant=self.tenant, category="PLUMBING", title="Synthetic repair", description="Private note",
            created_by=self.owner)
        other = PMWorkOrder.objects.create(workspace=self.workspace, property=self.property,
            unit=self.unit, category="PLUMBING", title="Different resident", description="No share",
            created_by=self.owner)
        path = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/approved-charge/"
        query = self.client.get(path, {"month": day.strftime("%Y-%m")}, **self.owner_headers())
        self.assertEqual(query.status_code, 200)
        self.assertEqual([item["id"] for item in query.data["work_orders"]], [order.id])
        self.assertNotIn("description", query.data["work_orders"][0])
        payload = {"month": day.strftime("%Y-%m"), "entry_date": str(day),
            "category": "REPAIR", "amount": "75.00", "evidence_reference": "invoice-test-1",
            "basis": "Reviewed tenant-responsibility evidence", "confirmed": True, "work_order_id": order.id}
        count = self.tenant.ledger_entries.count()
        for changed in ({"confirmed": False}, {"work_order_id": other.id}, {"month": "2020-01"}):
            r = self.client.post(path, {**payload, **changed}, format="json", **self.owner_headers())
            self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(self.tenant.ledger_entries.count(), count)
        first = self.client.post(path, payload, format="json", **self.owner_headers())
        self.assertEqual(first.status_code, 201, first.data)
        self.assertFalse(first.data["duplicate"])
        replay = self.client.post(path, payload, format="json", **self.owner_headers())
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertTrue(replay.data["duplicate"])
        conflict = self.client.post(path, {**payload, "amount": "76.00"}, format="json", **self.owner_headers())
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertEqual(self.tenant.ledger_entries.count(), count + 1)
        row = PMLedgerEntry.objects.get(pk=first.data["entry_id"])
        self.assertEqual((row.entry_type, row.payment_method, row.amount), ("CHARGE", "", Decimal("75.00")))
        self.assertIn(f"-WO-{order.id}", row.reference)
        self.client.force_authenticate(self.tenant_user)
        response = self.client.get(path, {"month": payload["month"]}, **self.owner_headers())
        self.assertEqual(response.status_code, 403)
        response = self.client.post(path, payload, format="json", **self.owner_headers())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.tenant.ledger_entries.count(), count + 1)

    def owner_headers(self):
        return {"HTTP_X_PM_WORKSPACE_ID": str(self.workspace.id)}

    def create_active_lease(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            "/api/v1/pm-hub/leases/",
            {
                "tenant": self.tenant.id,
                "unit": self.unit.id,
                "term": PMLease.Term.TWELVE_MONTH,
                "start_date": timezone.localdate(),
                "end_date": timezone.localdate() + timedelta(days=364),
                "monthly_rent": "1250.00",
                "security_deposit": "1250.00",
                "status": "ACTIVE",
            },
            format="json",
            **self.owner_headers(),
        )
        self.assertEqual(response.status_code, 201, response.data)
        return PMLease.objects.get(pk=response.data["id"])

    def connect_tenant(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            f"/api/v1/pm-hub/tenants/{self.tenant.id}/send-invite/",
            {"mode": PMTenantInvitation.Mode.TENANT_ONBOARDING},
            format="json",
            **self.owner_headers(),
        )
        self.assertEqual(response.status_code, 201, response.data)
        invite = PMTenantInvitation.objects.get(pk=response.data["id"])

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(f"/tenant/accept?code={invite.code}", mail.outbox[0].body)
        self.assertIn("register?role=tenant", mail.outbox[0].body)
        self.assertIn("email=tenant%40example.com", mail.outbox[0].body)

        self.client.force_authenticate(self.tenant_user)
        response = self.client.post(
            "/api/v1/pm-hub/tenant-invitations/accept/",
            {"code": invite.code.lower()},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(response.data["tenant"]), {"id", "status"})
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.user, self.tenant_user)
        self.assertEqual(self.tenant.status, PMTenant.Status.CONNECTED)

    def test_lease_creation_establishes_active_occupancy(self):
        lease = self.create_active_lease()

        occupancy = PMOccupancy.objects.get(tenant=self.tenant)
        self.assertEqual(occupancy.workspace, self.workspace)
        self.assertEqual(occupancy.property, self.property)
        self.assertEqual(occupancy.unit, self.unit)
        self.assertEqual(occupancy.lease, lease)
        self.assertEqual(occupancy.status, PMOccupancy.Status.ACTIVE)

        self.unit.refresh_from_db()
        self.assertEqual(self.unit.availability, PMUnit.Availability.OCCUPIED)

    def test_connected_tenant_uses_pm_workspace_account_and_communications(self):
        lease = self.create_active_lease()
        self.connect_tenant()
        PMLedgerEntry.objects.create(
            workspace=self.workspace,
            tenant=self.tenant,
            lease=lease,
            entry_date=timezone.localdate(),
            entry_type=PMLedgerEntry.EntryType.CHARGE,
            amount=Decimal("1250.00"),
            category="RENT",
            memo="September rent",
            created_by=self.owner,
        )
        PMDocumentPacket.objects.create(
            workspace=self.workspace,
            tenant=self.tenant,
            lease=lease,
            packet_type="LEASE",
            template_name="Residential lease",
            status=PMDocumentPacket.Status.SENT,
        )

        self.client.force_authenticate(self.tenant_user)
        account_response = self.client.get("/api/v1/pm-hub/billing/my-account/")
        self.assertEqual(account_response.status_code, 200, account_response.data)
        self.assertEqual(account_response.data["account"]["amount_due"], "1250.00")
        self.assertEqual(account_response.data["property_name"], "Oak Terrace")
        self.assertEqual(account_response.data["unit_label"], "2B")
        self.assertEqual(account_response.data["lease"]["id"], lease.id)
        self.assertEqual(account_response.data["documents"][0]["template_name"], "Residential lease")

        message_response = self.client.post(
            "/api/v1/pm-hub/tenant-portal/communications/",
            {"action": "MESSAGE", "subject": "Lease question", "body": "Please confirm my due date."},
            format="json",
        )
        self.assertEqual(message_response.status_code, 201, message_response.data)

        maintenance_response = self.client.post(
            "/api/v1/pm-hub/tenant-portal/communications/",
            {
                "action": "MAINTENANCE",
                "subject": "Kitchen faucet leak",
                "description": "The kitchen faucet is dripping continuously.",
                "category": "PLUMBING",
                "priority": PMWorkOrder.Priority.ROUTINE,
                "permission_to_enter": True,
            },
            format="json",
        )
        self.assertEqual(maintenance_response.status_code, 201, maintenance_response.data)
        work_order = PMWorkOrder.objects.get(pk=maintenance_response.data["work_order_id"])
        self.assertEqual(work_order.workspace, self.workspace)
        self.assertEqual(work_order.tenant, self.tenant)
        self.assertEqual(work_order.property, self.property)
        self.assertEqual(work_order.unit, self.unit)
        self.assertEqual(work_order.source, PMWorkOrder.Source.TENANT_PORTAL)

    def test_resident_scope_blocks_manager_access_internal_messages_and_replay(self):
        self.create_active_lease()
        self.tenant.notes = "Synthetic manager-only note"
        self.tenant.save(update_fields=["notes"])
        self.connect_tenant()
        invitation = PMTenantInvitation.objects.get(tenant=self.tenant)
        private_thread = PMConversation.objects.create(
            workspace=self.workspace, tenant=self.tenant,
            category=PMConversation.Category.TENANT,
            subject="Synthetic private manager note", internal_only=True,
        )
        public_thread = PMConversation.objects.create(
            workspace=self.workspace, tenant=self.tenant,
            category=PMConversation.Category.TENANT,
            subject="Synthetic resident-visible message", internal_only=False,
        )
        other = PMTenant.objects.create(
            workspace=self.workspace, first_name="Other", last_name="Resident",
            email="other-resident@example.com",
        )
        other_thread = PMConversation.objects.create(
            workspace=self.workspace, tenant=other,
            category=PMConversation.Category.TENANT,
            subject="Synthetic other resident message", internal_only=False,
        )
        self.client.force_authenticate(self.tenant_user)
        # Forging a PM workspace header must not grant the manager's privileges.
        for path in ("dashboard/command-center/", "tenants/", "ledger/"):
            response = self.client.get("/api/v1/pm-hub/" + path, **self.owner_headers())
            self.assertEqual(response.status_code, 403, response.data)
        # The manager's invite write must also reject a resident with a forged
        # portfolio header; simulated mail must not increase.
        response = self.client.post(
            f"/api/v1/pm-hub/tenants/{self.tenant.id}/send-invite/",
            {"mode": PMTenantInvitation.Mode.TENANT_ONBOARDING},
            format="json", **self.owner_headers(),
        )
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(PMTenantInvitation.objects.filter(tenant=self.tenant).count(), 1)
        response = self.client.get("/api/v1/pm-hub/billing/my-account/", **self.owner_headers())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["tenant"]["id"], self.tenant.id)
        for path in ("tenant-portal/communications/", "conversations/mine/"):
            response = self.client.get("/api/v1/pm-hub/" + path, **self.owner_headers())
            self.assertEqual(response.status_code, 200, response.data)
            threads = response.data if isinstance(response.data, list) else response.data["conversations"]
            self.assertEqual({thread["id"] for thread in threads}, {public_thread.id})
        for thread in (private_thread, other_thread):
            response = self.client.post(
                f"/api/v1/pm-hub/conversations/{thread.id}/requester-reply/",
                {"body": "Must not post"}, format="json", **self.owner_headers(),
            )
            self.assertEqual(response.status_code, 404, response.data)
            self.assertFalse(thread.messages.exists())
        response = self.client.post(
            "/api/v1/pm-hub/tenant-invitations/accept/",
            {"code": invitation.code}, format="json",
        )
        self.assertEqual(response.status_code, 409, response.data)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.notes, "Synthetic manager-only note")

    def test_onboarding_rejects_cross_portfolio_unit_and_document_links(self):
        lease = self.create_active_lease()
        other_owner = User.objects.create_user(username="other-pm-synthetic", email="other-pm@example.com", password="safe-password-123")
        other_workspace = PMWorkspace.objects.create(owner=other_owner, name="Synthetic Other Portfolio")
        other_property = PMProperty.objects.create(workspace=other_workspace, name="Synthetic Property", address="2 Test Lane")
        other_unit = PMUnit.objects.create(workspace=other_workspace, property=other_property, label="X")
        other_tenant = PMTenant.objects.create(workspace=other_workspace, first_name="Synthetic", email="other@example.com")
        before = other_unit.availability
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            "/api/v1/pm-hub/leases/", {
                "tenant": self.tenant.id, "unit": other_unit.id,
                "term": PMLease.Term.TWELVE_MONTH, "start_date": timezone.localdate(),
                "end_date": timezone.localdate() + timedelta(days=364), "monthly_rent": "1000.00",
                "status": "ACTIVE",
            }, format="json", **self.owner_headers(),
        )
        self.assertEqual(response.status_code, 400, response.data)
        other_unit.refresh_from_db()
        self.assertEqual(other_unit.availability, before)
        self.assertFalse(PMLease.objects.filter(unit=other_unit).exists())

        self.client.force_authenticate(other_owner)
        other_headers = {"HTTP_X_PM_WORKSPACE_ID": str(other_workspace.id)}
        for payload in (
            {"tenant": self.tenant.id, "template_name": "Foreign tenant"},
            {"tenant": other_tenant.id, "lease": lease.id, "template_name": "Foreign lease"},
        ):
            response = self.client.post("/api/v1/pm-hub/document-packets/", payload, format="json", **other_headers)
            self.assertEqual(response.status_code, 400, response.data)
        packet = PMDocumentPacket.objects.create(workspace=other_workspace, tenant=other_tenant, template_name="Own packet")
        response = self.client.patch(
            f"/api/v1/pm-hub/document-packets/{packet.id}/", {"tenant": self.tenant.id},
            format="json", **other_headers,
        )
        self.assertEqual(response.status_code, 400, response.data)
        packet.refresh_from_db()
        self.assertEqual(packet.tenant_id, other_tenant.id)

    def test_resident_account_filters_legacy_foreign_rows_and_private_profile_fields(self):
        self.create_active_lease()
        self.connect_tenant()
        other_owner = User.objects.create_user(username="foreign-owner-synthetic", email="foreign-owner@example.com", password="safe-password-123")
        other_workspace = PMWorkspace.objects.create(owner=other_owner, name="Synthetic Foreign Portfolio")
        # Simulate historic bad references in the isolated test DB only.
        foreign_packet = PMDocumentPacket.objects.create(
            workspace=other_workspace, tenant=self.tenant, template_name="Foreign private packet", status=PMDocumentPacket.Status.SENT,
        )
        foreign_entry = PMLedgerEntry.objects.create(
            workspace=other_workspace, tenant=self.tenant, entry_type=PMLedgerEntry.EntryType.CHARGE, amount=Decimal("9999.00"),
        )
        own_packet = PMDocumentPacket.objects.create(
            workspace=self.workspace, tenant=self.tenant, template_name="Own packet", status=PMDocumentPacket.Status.SENT,
        )
        PMDocumentPacket.objects.create(
            workspace=self.workspace, tenant=self.tenant, template_name="Billing Profile", packet_type="TENANT_BILLING_PROFILE",
            field_data={"rent_due_day": 1, "private_manager_note": "Synthetic private note"},
        )
        self.client.force_authenticate(self.tenant_user)
        response = self.client.get("/api/v1/pm-hub/billing/my-account/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["account"]["amount_due"], "0.00")
        self.assertEqual(response.data["ledger"], [])
        self.assertEqual({doc["id"] for doc in response.data["documents"]}, {own_packet.id})
        self.assertNotIn("private_manager_note", response.data["account"]["profile"])
        self.assertEqual(response.data["account"]["profile"]["rent_due_day"], 1)
        self.assertTrue(PMDocumentPacket.objects.filter(pk=foreign_packet.pk).exists())
        self.assertTrue(PMLedgerEntry.objects.filter(pk=foreign_entry.pk).exists())

    def test_disconnected_resident_cannot_read_or_write_communications(self):
        self.tenant.user = self.tenant_user
        self.tenant.status = PMTenant.Status.DRAFT
        self.tenant.save(update_fields=["user", "status"])
        self.client.force_authenticate(self.tenant_user)
        for path in ("billing/my-account/", "tenant-portal/communications/"):
            response = self.client.get("/api/v1/pm-hub/" + path)
            self.assertEqual(response.status_code, 404, response.data)
        response = self.client.post(
            "/api/v1/pm-hub/tenant-portal/communications/",
            {"action": "MESSAGE", "body": "Must not post"}, format="json",
        )
        self.assertEqual(response.status_code, 404, response.data)
        self.assertFalse(PMConversation.objects.filter(tenant=self.tenant).exists())

    def test_invitation_rejects_a_different_signed_in_email(self):
        self.client.force_authenticate(self.owner)
        invite_response = self.client.post(
            f"/api/v1/pm-hub/tenants/{self.tenant.id}/send-invite/",
            {"mode": PMTenantInvitation.Mode.TENANT_ONBOARDING},
            format="json",
            **self.owner_headers(),
        )
        invite = PMTenantInvitation.objects.get(pk=invite_response.data["id"])
        other_user = User.objects.create_user(
            username="wrong-tenant",
            email="wrong@example.com",
            password="safe-password-123",
        )

        self.client.force_authenticate(other_user)
        response = self.client.post(
            "/api/v1/pm-hub/tenant-invitations/accept/",
            {"code": invite.code},
            format="json",
        )

        self.assertEqual(response.status_code, 403, response.data)
        self.tenant.refresh_from_db()
        self.assertIsNone(self.tenant.user)


    def test_stale_invite_cannot_claim_tenant_after_contact_change(self):
        self.client.force_authenticate(self.owner)
        invited = self.client.post(
            f"/api/v1/pm-hub/tenants/{self.tenant.id}/send-invite/",
            {"mode": PMTenantInvitation.Mode.TENANT_ONBOARDING},
            format="json", **self.owner_headers(),
        )
        self.assertEqual(invited.status_code, 201, invited.data)
        invite = PMTenantInvitation.objects.get(pk=invited.data["id"])
        # Simulate a legacy/manual correction that did not revoke an old code.
        self.tenant.email = "corrected@example.com"
        self.tenant.save(update_fields=["email"])
        self.client.force_authenticate(self.tenant_user)
        denied = self.client.post(
            "/api/v1/pm-hub/tenant-invitations/accept/",
            {"code": invite.code, "first_name": "Must not overwrite"}, format="json",
        )
        self.assertEqual(denied.status_code, 409, denied.data)
        self.tenant.refresh_from_db()
        invite.refresh_from_db()
        self.assertIsNone(self.tenant.user_id)
        self.assertEqual(self.tenant.first_name, "Taylor")
        self.assertEqual(invite.status, PMTenantInvitation.Status.PENDING)
        self.assertEqual(self.client.get("/api/v1/pm-hub/billing/my-account/").status_code, 404)

    def test_invite_cannot_transfer_tenant_records_to_another_account(self):
        self.create_active_lease()
        self.connect_tenant()
        replacement = User.objects.create_user(
            username="replacement-synthetic", email="replacement@example.com", password="safe-password-123",
        )
        self.tenant.refresh_from_db()
        self.tenant.email = replacement.email
        self.tenant.save(update_fields=["email"])
        self.client.force_authenticate(self.owner)
        invited = self.client.post(
            f"/api/v1/pm-hub/tenants/{self.tenant.id}/send-invite/",
            {"mode": PMTenantInvitation.Mode.TENANT_ONBOARDING},
            format="json", **self.owner_headers(),
        )
        self.assertEqual(invited.status_code, 201, invited.data)
        invite = PMTenantInvitation.objects.get(pk=invited.data["id"])
        self.client.force_authenticate(replacement)
        denied = self.client.post(
            "/api/v1/pm-hub/tenant-invitations/accept/",
            {"code": invite.code, "first_name": "Must not overwrite"}, format="json",
        )
        self.assertEqual(denied.status_code, 409, denied.data)
        self.tenant.refresh_from_db()
        invite.refresh_from_db()
        self.assertEqual(self.tenant.user_id, self.tenant_user.pk)
        self.assertEqual(self.tenant.first_name, "Taylor")
        self.assertEqual(invite.status, PMTenantInvitation.Status.PENDING)
        self.assertEqual(self.client.get("/api/v1/pm-hub/billing/my-account/").status_code, 404)

    def test_monthly_section8_reconciliation_preserves_history_and_is_idempotent(self):
        lease = self.create_active_lease()
        lease.section8 = True
        lease.monthly_rent = Decimal("1485.00")
        lease.tenant_portion = Decimal("1485.00")
        lease.assistance_portion = Decimal("0.00")
        lease.save()
        self.client.force_authenticate(self.owner)
        month = "2026-08"
        for entry_type, amount, category in (
            ("CHARGE", "1400.00", "RENT_TENANT"),
            ("CHARGE", "50.00", "LATE_FEE"),
            ("PAYMENT", "750.00", "RENT_TENANT"),
        ):
            PMLedgerEntry.objects.create(
                workspace=self.workspace, tenant=self.tenant, lease=lease,
                entry_date="2026-08-06", entry_type=entry_type,
                amount=Decimal(amount), category=category, created_by=self.owner,
            )
        payload = {
            "month": month, "contract_rent": "1485.00",
            "tenant_portion": "1485.00", "housing_portion": "0.00",
            "source_note": "MHA confirmed August tenant full-rent obligation",
        }
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/reconcile-month/"
        count = PMLedgerEntry.objects.filter(tenant=self.tenant).count()
        preview = self.client.post(url, payload, format="json", **self.owner_headers())
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertFalse(preview.data["applied"])
        self.assertEqual(preview.data["tenant_charge_adjustment"], "85.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), count)
        blocked = self.client.post(url, {**payload, "apply": True}, format="json", **self.owner_headers())
        self.assertEqual(blocked.status_code, 400, blocked.data)
        applied = self.client.post(url, {**payload, "apply": True, "confirmed": True}, format="json", **self.owner_headers())
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data["preserved_late_fees"], "50.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant, entry_type="PAYMENT").count(), 1)
        again = self.client.post(url, {**payload, "apply": True, "confirmed": True}, format="json", **self.owner_headers())
        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(again.data["tenant_charge_adjustment"], "0.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), count + 1)

    def test_reconcile_abatement_only_bills_confirmed_tenant_portion(self):
        lease = self.create_active_lease()
        lease.section8 = True
        lease.monthly_rent = Decimal("1485.00")
        lease.save()
        self.client.force_authenticate(self.owner)
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/reconcile-month/"
        payload = {
            "month": "2026-10", "contract_rent": "1485.00",
            "tenant_portion": "1108.00", "housing_portion": "0.00",
            "exclusion_reason": "MHA housing share abated from October 1; not assessed to tenant",
            "source_note": "October inspection abatement and September rent determination",
            "apply": True, "confirmed": True,
        }
        response = self.client.post(url, payload, format="json", **self.owner_headers())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["excluded_from_charges"], "377.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant, category="RENT_HOUSING").count(), 0)
        self.assertEqual(PMLedgerEntry.objects.get(tenant=self.tenant, category="RENT_TENANT").amount, Decimal("1108.00"))


    def test_oldest_first_allocates_tenant_receipts_without_touching_hap_or_receipt_dates(self):
        lease = self.create_active_lease()
        lease.section8 = True
        lease.save()
        self.client.force_authenticate(self.owner)
        for day, typ, category, method, amt in [
            ("2026-03-01", "CHARGE", "RENT_TENANT", "", "1407.00"),
            ("2026-03-01", "CHARGE", "RENT_HOUSING", "", "78.00"),
            ("2026-04-01", "CHARGE", "RENT_TENANT", "", "1407.00"),
            ("2026-03-15", "PAYMENT", "RENT_TENANT", "OTHER", "800.00"),
            ("2026-04-10", "PAYMENT", "RENT_TENANT", "OTHER", "750.00"),
        ]:
            PMLedgerEntry.objects.create(
                workspace=self.workspace, tenant=self.tenant, lease=lease, entry_date=day,
                entry_type=typ, category=category, payment_method=method,
                amount=Decimal(amt), created_by=self.owner,
            )
        before = list(PMLedgerEntry.objects.filter(tenant=self.tenant).values_list("id", "entry_date"))
        res = self.client.get(f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/allocations/", **self.owner_headers())
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["payment_dates_unchanged"], True)
        self.assertEqual(res.data["housing_unpaid"], "78.00")
        self.assertEqual(res.data["tenant_unpaid"], "1264.00")
        payment_applied = [row for row in res.data["allocations"] if row["source_type"] == "PAYMENT"]
        self.assertEqual([v["amount"] for v in payment_applied], ["800.00", "607.00", "143.00"])
        self.assertEqual([v["charge_month"] for v in payment_applied], ["2026-03", "2026-03", "2026-04"])
        self.assertEqual(before, list(PMLedgerEntry.objects.filter(tenant=self.tenant).values_list("id", "entry_date")))

    def test_external_hap_and_deposit_claims_never_create_ledger_payments(self):
        self.client.force_authenticate(self.owner)
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/external-evidence/"
        for category, amount in (
            ("HAP_PAID_TO_FORMER_MANAGER", "312.00"),
            ("HAP_ON_HOLD", "455.00"),
            ("DEPOSIT_APPLIED_CLAIM", "1500.00"),
        ):
            response = self.client.post(url, {
                "category": category, "period": "2026-03", "amount": amount,
                "evidence_status": "REPORTED", "note": "Written statement pending full reconciliation",
            }, format="json", **self.owner_headers())
            self.assertEqual(response.status_code, 201, response.data)
            self.assertFalse(response.data["affects_ledger_balance"])
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), 0)
        records = self.client.get(url, **self.owner_headers())
        self.assertEqual(records.status_code, 200, records.data)
        self.assertEqual(len(records.data["records"]), 3)


    def test_reviewed_late_fee_needs_unpaid_tenant_rent_and_cannot_duplicate(self):
        lease = self.create_active_lease()
        lease.section8 = True
        lease.save()
        self.client.force_authenticate(self.owner)
        PMLedgerEntry.objects.create(
            workspace=self.workspace, tenant=self.tenant, lease=lease,
            entry_date="2026-06-01", entry_type="CHARGE",
            amount=Decimal("1407.00"), category="RENT_TENANT",
            created_by=self.owner,
        )
        payload = {"month": "2026-06", "amount": "50.00", "due_day": 1,
                   "grace_days": 0, "source_note": "Signed lease says $50 after first"}
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/verified-late-fee/"
        preview = self.client.post(url, payload, format="json", **self.owner_headers())
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["eligible_for_review"], True)
        self.assertEqual(preview.data["unpaid_tenant_rent_at_grace"], "1407.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), 1)
        blocked = self.client.post(url, {**payload, "apply": True}, format="json", **self.owner_headers())
        self.assertEqual(blocked.status_code, 400, blocked.data)
        applied = self.client.post(url, {**payload, "apply": True, "confirmed": True,
                                         "lease_verified": True}, format="json", **self.owner_headers())
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertTrue(applied.data["applied"])
        again = self.client.post(url, {**payload, "apply": True, "confirmed": True,
                                       "lease_verified": True}, format="json", **self.owner_headers())
        self.assertEqual(again.status_code, 409, again.data)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant, category="LATE_FEE").count(), 1)


    def test_two_signed_lease_fee_stages_are_audited_and_waivable(self):
        lease = self.create_active_lease()
        self.client.force_authenticate(self.owner)
        rent = PMLedgerEntry.objects.create(
            workspace=self.workspace, tenant=self.tenant, lease=lease,
            entry_date="2026-06-01", entry_type="CHARGE", category="RENT_TENANT",
            amount=Decimal("1407.00"), created_by=self.owner,
        )
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/verified-late-fee/"
        base = {
            "month": "2026-06", "amount": "50.00", "due_day": 1,
            "source_note": "Signed lease: $50 after fifth and additional $50 after tenth; dated receipts reviewed.",
            "lease_verified": True, "confirmed": True, "apply": True,
        }
        early = self.client.post(
            url, {**base, "stage": "AFTER_5TH"}, format="json", **self.owner_headers(),
        )
        self.assertEqual(early.status_code, 200, early.data)
        self.assertEqual(early.data["fee_date"], "2026-06-06")
        duplicate = self.client.post(
            url, {**base, "stage": "AFTER_5TH"}, format="json", **self.owner_headers(),
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.data)
        additional = self.client.post(
            url, {**base, "stage": "AFTER_10TH"}, format="json", **self.owner_headers(),
        )
        self.assertEqual(additional.status_code, 200, additional.data)
        self.assertEqual(additional.data["fee_date"], "2026-06-11")
        third = self.client.post(
            url, {**base, "stage": "AFTER_10TH"}, format="json", **self.owner_headers(),
        )
        self.assertEqual(third.status_code, 409, third.data)
        fee_id = early.data["ledger_entry_id"]
        waived = self.client.post(
            f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/late-fees/{fee_id}/waive/",
            {"reason": "Approved lease review courtesy waiver", "confirmed": True},
            format="json", **self.owner_headers(),
        )
        self.assertEqual(waived.status_code, 201, waived.data)
        credit = PMLedgerEntry.objects.get(reference=f"LATE-WAIVE-{fee_id}")
        self.assertEqual(credit.amount, Decimal("50.00"))
        self.assertEqual(credit.entry_type, "CREDIT")
        allocation = self.client.get(
            f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/allocations/",
            **self.owner_headers(),
        )
        self.assertEqual(allocation.status_code, 200, allocation.data)
        self.assertEqual(allocation.data["tenant_unpaid"], "1457.00")
        self.assertTrue(PMLedgerEntry.objects.filter(pk=rent.id).exists())
        self.assertEqual(self.tenant.ledger_entries.filter(category="LATE_FEE", entry_type="CHARGE").count(), 2)

    def test_future_two_stage_automation_requires_exact_lease_configuration(self):
        from pm_workspace.lease_billing_engine import normalize_setup

        lease = self.create_active_lease()
        payload = {
            "active": True,
            "billing_start_date": timezone.localdate().isoformat(),
            "due_day": 1,
            "grace_days": 5,
            "late_fee_amount": "50.00",
            "late_fee_schedule": "TWO_STAGE",
            "auto_late_fees": True,
            "late_fee_verified": True,
            "auto_late_fee_from": timezone.localdate().isoformat(),
            "source_note": "Verified signed lease due on the first, $50 after fifth and tenth.",
            "monthly_overrides": {},
        }
        reviewed = normalize_setup(payload, lease)
        self.assertEqual(reviewed["late_fee_schedule"], "TWO_STAGE")
        self.assertTrue(reviewed["auto_late_fees"])
        with self.assertRaises(ValueError):
            normalize_setup({**payload, "late_fee_verified": False}, lease)
        with self.assertRaises(ValueError):
            normalize_setup({**payload, "due_day": 2}, lease)
        with self.assertRaises(ValueError):
            normalize_setup({**payload, "late_fee_amount": "75.00"}, lease)
        with self.assertRaises(ValueError):
            normalize_setup({**payload, "auto_late_fee_from": "2020-01-01"}, lease)

    def test_property_handoff_is_saved_without_creating_debts_or_payments(self):
        self.client.force_authenticate(self.owner)
        url = f"/api/v1/pm-hub/properties/{self.property.id}/handoff/"
        initial = self.client.get(url, **self.owner_headers())
        self.assertEqual(initial.status_code, 200, initial.data)
        self.assertEqual(initial.data["progress"]["completed"], 0)
        self.assertFalse(PMDocumentPacket.objects.filter(workspace=self.workspace, packet_type="PROPERTY_HANDOFF").exists())
        updated = self.client.patch(url, {
            "case_kind": "NEW_MANAGEMENT",
            "effective_date": "2026-03-01",
            "former_manager": {"name": "Prior PM", "email": "", "phone": "", "notice_sent_date": "2026-02-01"},
            "assistance": {
                "type": "HOUSING_VOUCHER",
                "administrator": "Local housing program",
                "administrator_website": "",
                "contact_email": "",
                "contract_status": "PENDING_APPROVAL",
                "payee_status": "SUBMITTED",
            },
            "opening_balances": [
                {"id": "hap-1", "type": "ASSISTANCE_AR", "amount": "78.00", "period": "2026-07",
                 "counterparty": "Voucher administrator", "evidence_status": "REPORTED",
                 "source_note": "Administrator statement: funds awaiting owner registration"},
                {"id": "deposit-1", "type": "SECURITY_DEPOSIT", "amount": "1500.00", "period": "2024-09",
                 "counterparty": "Former manager", "evidence_status": "DISPUTED",
                 "source_note": "Lease lists deposit; final accounting not provided"},
            ],
        }, format="json", **self.owner_headers())
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertEqual(updated.data["handoff"]["assistance"]["administrator"], "Local housing program")
        self.assertTrue(any(t["key"] == "provider_packet" for t in updated.data["checklist"]))
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), 0)
        closed = self.client.patch(url, {"status": "COMPLETED"}, format="json", **self.owner_headers())
        self.assertEqual(closed.status_code, 400, closed.data)
        self.assertEqual(self.client.get(url, **self.owner_headers()).data["handoff"]["status"], "IN_PROGRESS")

    def test_handoff_task_verification_requires_evidence_and_workspace_scope(self):
        self.client.force_authenticate(self.owner)
        url = f"/api/v1/pm-hub/properties/{self.property.id}/handoff/"
        bad = self.client.patch(url, {"tasks": {"rent_ledger": {"status": "VERIFIED", "note": ""}}},
                                format="json", **self.owner_headers())
        self.assertEqual(bad.status_code, 400, bad.data)
        good = self.client.patch(url, {"tasks": {"rent_ledger": {
            "status": "VERIFIED", "note": "Owner reconciled the dated ledger against bank records",
        }}}, format="json", **self.owner_headers())
        self.assertEqual(good.status_code, 200, good.data)
        self.assertEqual(good.data["progress"]["completed"], 1)
        self.client.force_authenticate(self.tenant_user)
        unauthorized = self.client.get(url, **self.owner_headers())
        self.assertEqual(unauthorized.status_code, 403, unauthorized.data)


    def test_original_rent_audit_requires_source_and_keeps_ledger(self):
        lease = self.create_active_lease()
        self.client.force_authenticate(self.owner)
        entry = PMLedgerEntry.objects.create(
            workspace=self.workspace, tenant=self.tenant, lease=lease, entry_date=lease.start_date,
            entry_type="PAYMENT", category="RENT_TENANT", amount=Decimal("750.00"),
            created_by=self.owner)
        url = f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/original-lease-rent/"
        amount = "1485.00"
        data = {"contract_rent": amount, "effective_date": str(lease.start_date),
                "source_note": "Original signed rental lease specifies $1485 monthly"}
        preview = self.client.post(url, data, format="json", **self.owner_headers())
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertFalse(preview.data["applied"])
        lease.refresh_from_db()
        self.assertNotEqual(lease.monthly_rent, Decimal(amount))
        blocked = self.client.post(url, {**data, "apply": True}, format="json", **self.owner_headers())
        self.assertEqual(blocked.status_code, 400, blocked.data)
        apply = self.client.post(url, {**data, "apply": True, "confirmed": True}, format="json", **self.owner_headers())
        self.assertEqual(apply.status_code, 200, apply.data)
        lease.refresh_from_db()
        self.assertEqual(lease.monthly_rent, Decimal(amount))
        entry.refresh_from_db()
        self.assertEqual(entry.amount, Decimal("750.00"))
        self.assertEqual(entry.entry_type, "PAYMENT")
        self.assertTrue(self.tenant.document_packets.filter(packet_type="ORIGINAL_LEASE_RENT_AUDIT").exists())

    def test_rent_increase_request_does_not_raise_current_lease_rent_without_approval(self):
        lease = self.create_active_lease()
        lease.section8 = True
        lease.housing_authority = "Local rental assistance"
        lease.save()
        self.client.force_authenticate(self.owner)
        url = f"/api/v1/pm-hub/properties/{self.property.id}/rent-changes/"
        initial = str(lease.monthly_rent)
        payload = {
            "tenant_id": self.tenant.id,
            "current_rent": initial, "requested_rent": "1650.00",
            "proposed_effective_date": "2027-11-01",
            "hap_anniversary_date": "2027-11-01",
        }
        res = self.client.post(url, payload, format="json", **self.owner_headers())
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["schedule"]["administrator_request_deadline"], "2027-09-02")
        lease.refresh_from_db()
        self.assertEqual(str(lease.monthly_rent), initial)
        edit_url = f"/api/v1/pm-hub/properties/{self.property.id}/rent-changes/{res.data['plan']['id']}/"
        rejected = self.client.patch(edit_url, {"status": "APPROVED", "approved_rent": "1650.00",
                                                 "approval_date": "2027-10-01"}, format="json", **self.owner_headers())
        self.assertEqual(rejected.status_code, 400, rejected.data)
        lease.refresh_from_db()
        self.assertEqual(str(lease.monthly_rent), initial)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(), 0)

    def test_document_extraction_requires_human_confirmation_and_does_not_update_rent(self):
        from django.core.files.base import ContentFile
        from pm_workspace.document_models import PMPropertyDocument
        lease = self.create_active_lease()
        self.client.force_authenticate(self.owner)
        document = PMPropertyDocument.objects.create(
            workspace=self.workspace, property=self.property, tenant=self.tenant,
            category="LEASE", title="Original lease", status="ACTIVE",
            document=ContentFile(b"Monthly Rent: $1,485.00\nSecurity Deposit: $1,500.00\nLease Start: 03/01/2026", name="signed-lease.txt"),
            created_by=self.owner)
        url = f"/api/v1/pm-hub/properties/{self.property.id}/documents/{document.id}/intake/"
        result = self.client.post(url, {}, format="json", **self.owner_headers())
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["suggestions"]["monthly_rent"]["value"], "1485.00")
        lease.refresh_from_db()
        self.assertNotEqual(lease.monthly_rent, Decimal("1485.00"))
        reviewed = self.client.patch(url, {"verified_fields":{"monthly_rent":"1485.00"}},
                                      format="json", **self.owner_headers())
        self.assertEqual(reviewed.status_code, 200, reviewed.data)
        lease.refresh_from_db()
        self.assertNotEqual(lease.monthly_rent, Decimal("1485.00"))


    def test_external_document_request_requires_send_then_evidence_to_verify(self):
        self.client.force_authenticate(self.owner)
        from pm_workspace.document_models import PMPropertyDocument
        url=f"/api/v1/pm-hub/properties/{self.property.id}/document-requests/"
        request_data={
            "title":"Recorded deed confirmation", "recipient_role":"ASSISTANCE_ADMINISTRATOR",
            "recipient_name":"Assistance desk","recipient_email":"housing@example.net",
            "action":"PROVIDE_DOCUMENT","instructions":"Please confirm which recorded deed is required.",
            "due_date":(timezone.localdate()+timedelta(days=10)).isoformat()
        }
        created=self.client.post(url,request_data,format="json",**self.owner_headers())
        self.assertEqual(created.status_code,201,created.data)
        record=created.data["request"]
        self.assertEqual(record["status"],"DRAFT")
        req_url=f"{url}{record['id']}/"
        unauthorized_status=self.client.patch(req_url,{"status":"VERIFIED"},format="json",**self.owner_headers())
        self.assertEqual(unauthorized_status.status_code,409,unauthorized_status.data)
        self.assertEqual(len(mail.outbox),0)
        sent=self.client.post(req_url,{"operation":"SEND"},format="json",**self.owner_headers())
        self.assertEqual(sent.status_code,200,sent.data)
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,["housing@example.net"])
        self.assertIn("not an electronic-signature",mail.outbox[0].body.lower())
        second=self.client.post(req_url,{"operation":"REMIND"},format="json",**self.owner_headers())
        self.assertEqual(second.status_code,429,second.data)
        # A received/signed/approved request cannot be verified from a bare click.
        no_evidence=self.client.patch(req_url,{"status":"VERIFIED"},format="json",**self.owner_headers())
        self.assertEqual(no_evidence.status_code,400,no_evidence.data)
        doc=PMPropertyDocument.objects.create(
            workspace=self.workspace,property=self.property,category="OWNERSHIP",
            title="Recorded deed",status="ACTIVE",created_by=self.owner
        )
        verified=self.client.patch(req_url,{
            "status":"VERIFIED","completion_document_id":doc.id,
            "completion_evidence":"Signed copy checked by property manager in official county register."
        },format="json",**self.owner_headers())
        self.assertEqual(verified.status_code,200,verified.data)
        self.assertEqual(verified.data["request"]["status"],"VERIFIED")
        resent=self.client.post(req_url,{"operation":"REMIND"},format="json",**self.owner_headers())
        self.assertEqual(resent.status_code,409,resent.data)
        self.client.force_authenticate(self.tenant_user)
        denied=self.client.get(url,**self.owner_headers())
        self.assertEqual(denied.status_code,403,denied.data)

    def test_email_document_suggestions_do_not_change_handoff_or_send_emails(self):
        self.client.force_authenticate(self.owner)
        url=f"/api/v1/pm-hub/properties/{self.property.id}/analyze-correspondence/"
        response=self.client.post(url,{
            "body":"We need proof of ownership and a recorded warranty deed. Please send an inspection report."
        },format="json",**self.owner_headers())
        self.assertEqual(response.status_code,200,response.data)
        self.assertFalse(response.data["stored"])
        keys=[row["checklist_key"] for row in response.data["suggestions"]]
        self.assertIn("ownership_authority",keys)
        self.assertIn("provider_inspection",keys)
        self.assertFalse(PMDocumentPacket.objects.filter(workspace=self.workspace,packet_type="PROPERTY_HANDOFF").exists())
        self.assertEqual(len(mail.outbox),0)


    def test_workspace_employee_permissions_are_property_scoped(self):
        other = PMProperty.objects.create(
            workspace=self.workspace,name="Other Property",address="400 Elsewhere",
            city="Montgomery",state="AL",zip="36104",created_by=self.owner
        )
        employee = User.objects.create_user(
            username="onboarding-employee",email="onboarding@example.com",password="safe-password-123"
        )
        self.client.force_authenticate(self.owner)
        url="/api/v1/pm-hub/access/team/"
        response=self.client.post(url,{"email":"onboarding@example.com","name":"Alex",
                    "role":"LEASING","permissions":["onboarding"],"property_ids":[self.property.id]},
                   format="json",**self.owner_headers())
        self.assertEqual(response.status_code,201,response.data)
        code=response.data["invitation_code"]
        self.client.force_authenticate(employee)
        blocked=self.client.get("/api/v1/pm-hub/dashboard/command-center/",**self.owner_headers())
        self.assertEqual(blocked.status_code,403,blocked.data)
        joined=self.client.post("/api/v1/pm-hub/access/team/accept/",{"code":code},format="json")
        self.assertEqual(joined.status_code,200,joined.data)
        self.client.force_authenticate(self.owner)
        wrong=self.client.post("/api/v1/pm-hub/access/tasks/",{
            "property_id":other.id,"assignee_id":response.data["member"]["id"],
            "title":"Start onboarding","category":"ONBOARDING"
        },format="json",**self.owner_headers())
        self.assertEqual(wrong.status_code,403,wrong.data)
        right=self.client.post("/api/v1/pm-hub/access/tasks/",{
            "property_id":self.property.id,"assignee_id":response.data["member"]["id"],
            "title":"Verify onboarding packet","category":"ONBOARDING"
        },format="json",**self.owner_headers())
        self.assertEqual(right.status_code,201,right.data)
        self.client.force_authenticate(employee)
        dashboard=self.client.get("/api/v1/pm-hub/access/team/dashboard/")
        self.assertEqual(dashboard.status_code,200,dashboard.data)
        self.assertEqual(len(dashboard.data["tasks"]),1)
        self.assertEqual(dashboard.data["properties"][0]["id"],self.property.id)
        self.assertFalse(dashboard.data["finance_access"])
        self.assertEqual(self.client.get("/api/v1/pm-hub/access/investors/statements/").status_code,403)

    def test_investor_cannot_see_draft_or_other_owner_statement(self):
        from pm_workspace.owner_models import PMPropertyOwner
        owner_record=PMPropertyOwner.objects.create(
            workspace=self.workspace,name="Oak Investor",email="inv@example.com",created_by=self.owner
        )
        owner_record.properties.add(self.property)
        investor=User.objects.create_user(username="test-investor",email="inv@example.com",password="safe-password-123")
        self.client.force_authenticate(self.owner)
        r=self.client.post("/api/v1/pm-hub/access/investors/",{"owner_id":owner_record.id},
                           format="json",**self.owner_headers())
        self.assertEqual(r.status_code,201,r.data)
        code=r.data["invitation_code"]
        payload={
            "owner_id":owner_record.id,"property_id":self.property.id,"period":"2026-09",
            "rent_received":"1000.00","management_fees":"100.00","expenses":"200.00",
            "reserve_change":"0.00","owner_payout":"700.00","status":"DRAFT",
        }
        saved=self.client.post("/api/v1/pm-hub/access/investors/statements/",payload,
                               format="json",**self.owner_headers())
        self.assertEqual(saved.status_code,201,saved.data)
        self.client.force_authenticate(investor)
        self.assertEqual(self.client.post("/api/v1/pm-hub/access/investors/accept/",{"code":code},
                                        format="json").status_code,200)
        start=self.client.get("/api/v1/pm-hub/access/investors/portfolio/")
        self.assertEqual(start.status_code,200,start.data)
        self.assertEqual(len(start.data["portfolios"]),1)
        self.assertEqual(start.data["portfolios"][0]["statements"],[])
        self.client.force_authenticate(self.owner)
        payload["status"]="SHARED"
        published=self.client.post("/api/v1/pm-hub/access/investors/statements/",payload,
                                   format="json",**self.owner_headers())
        self.assertEqual(published.status_code,200,published.data)
        self.client.force_authenticate(investor)
        shown=self.client.get("/api/v1/pm-hub/access/investors/portfolio/")
        self.assertEqual(len(shown.data["portfolios"][0]["statements"]),1)
        self.assertEqual(shown.data["portfolios"][0]["statements"][0]["status"],"SHARED")
        self.assertIsNone(shown.data["portfolios"][0]["statements"][0]["payout_date"])


    def test_property_360_flags_name_only_matches_until_confirmed_and_preserves_ledger(self):
        self.client.force_authenticate(self.owner)
        charge=PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,
            entry_date=timezone.localdate(),entry_type="CHARGE",category="RENT_TENANT",
            amount=Decimal("1250.00"),created_by=self.owner)
        receipt=PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,
            entry_date=timezone.localdate(),entry_type="PAYMENT",category="RENT_TENANT",
            amount=Decimal("500.00"),created_by=self.owner)
        url=f"/api/v1/pm-hub/properties/{self.property.id}/360/"
        before=self.client.get(url,**self.owner_headers())
        self.assertEqual(before.status_code,200,before.data)
        self.assertEqual(before.data["tenants"][0]["link_status"],"REVIEW_NAME_MATCH")
        self.assertEqual(before.data["accounting"]["posted_tenant_unpaid"],"750.00")
        link_url=f"/api/v1/pm-hub/properties/{self.property.id}/link-tenant/{self.tenant.id}/"
        rejected=self.client.post(link_url,{},format="json",**self.owner_headers())
        self.assertEqual(rejected.status_code,400,rejected.data)
        linked=self.client.post(link_url,{"confirmed":True},format="json",**self.owner_headers())
        self.assertEqual(linked.status_code,200,linked.data)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.property_id,self.property.id)
        after=self.client.get(url,**self.owner_headers())
        self.assertEqual(after.status_code,200,after.data)
        self.assertEqual(after.data["tenants"][0]["link_status"],"VERIFIED_RELATION")
        self.assertEqual(after.data["accounting"]["posted_tenant_unpaid"],"750.00")
        self.assertEqual(PMLedgerEntry.objects.get(pk=charge.id).amount,Decimal("1250.00"))
        self.assertEqual(PMLedgerEntry.objects.get(pk=receipt.id).amount,Decimal("500.00"))

    def test_property_360_never_matches_name_when_duplicate_property_names_exist(self):
        PMProperty.objects.create(workspace=self.workspace,name=self.property.name,
            address="500 Different Avenue",city="Montgomery",state="AL",zip="36104",created_by=self.owner)
        self.client.force_authenticate(self.owner)
        result=self.client.get(f"/api/v1/pm-hub/properties/{self.property.id}/360/",**self.owner_headers())
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data["tenants"],[])
        self.assertEqual(result.data["links"]["property_name_unique"],False)

    def test_tenant_link_blocks_conflicting_existing_lease_and_other_portfolio(self):
        lease=self.create_active_lease()
        other=PMProperty.objects.create(workspace=self.workspace,name="Another Unit",
            address="100 Other St",city="Montgomery",state="AL",zip="36104",created_by=self.owner)
        self.client.force_authenticate(self.owner)
        wrong=self.client.post(f"/api/v1/pm-hub/properties/{other.id}/link-tenant/{self.tenant.id}/",
            {"confirmed":True},format="json",**self.owner_headers())
        self.assertEqual(wrong.status_code,409,wrong.data)
        self.tenant.refresh_from_db()
        self.assertIsNone(self.tenant.property_id)
        self.client.force_authenticate(self.tenant_user)
        denied=self.client.get(f"/api/v1/pm-hub/properties/{self.property.id}/360/",
             **self.owner_headers())
        self.assertEqual(denied.status_code,403,denied.data)


    def test_legacy_deposit_reversal_cannot_reduce_rent_due(self):
        self.client.force_authenticate(self.owner)
        PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,entry_date="2026-03-01",
            entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("1400.00"))
        PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,entry_date="2026-03-01",
            entry_type="CREDIT",category="SECURITY DEPOSIT",amount=Decimal("1500.00"),
            memo="Reversal of pre-transfer security deposit charge")
        summary=self.client.get("/api/v1/pm-hub/billing/summary/",**self.owner_headers())
        self.assertEqual(summary.status_code,200,summary.data)
        self.assertEqual(summary.data["tenants"][0]["balance"],"1400.00")
        payer=self.client.get(f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/payer-profile/",
                              **self.owner_headers())
        self.assertEqual(payer.status_code,200,payer.data)
        self.assertEqual(payer.data["buckets"]["tenant_owes"],"1400.00")
        allocation=self.client.get(f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/allocations/",
                                   **self.owner_headers())
        self.assertEqual(allocation.status_code,200,allocation.data)
        self.assertEqual(allocation.data["tenant_unpaid"],"1400.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),2)


    def test_deposit_transfer_discrepancy_notes_do_not_credit_rent(self):
        self.client.force_authenticate(self.owner)
        PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,entry_date="2026-03-01",
            entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("1485.00"))
        PMLedgerEntry.objects.create(
            workspace=self.workspace,tenant=self.tenant,entry_date="2026-03-01",
            entry_type="CREDIT",category="SECURITY DEPOSIT",amount=Decimal("1500.00"))
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/deposit-transfer-review/"
        before=self.client.get(f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/deposit-status/",**self.owner_headers())
        self.assertEqual(before.status_code,200,before.data)
        self.assertEqual(before.data["deposit_review"]["status"],"NOT_RECONCILED")
        note={
            "paperwork_amount":"1500.00","reported_transfer_amount":"1485.00",
            "description":"Original paperwork differs from PM statement.",
            "source_note":"Original proposed deposit $1500, former manager transfer $1485.",
            "confirmed":True,
        }
        saved=self.client.post(url,note,format="json",**self.owner_headers())
        self.assertEqual(saved.status_code,200,saved.data)
        self.assertEqual(saved.data["review"]["difference"],"15.00")
        self.assertFalse(saved.data["review"]["affects_rent_balance"])
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),2)
        summary=self.client.get("/api/v1/pm-hub/billing/summary/",**self.owner_headers())
        self.assertEqual(summary.data["tenants"][0]["balance"],"1485.00")
        again=self.client.post(url,note,format="json",**self.owner_headers())
        self.assertEqual(again.status_code,200,again.data)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),2)
        refreshed=self.client.get(url,**self.owner_headers())
        self.assertEqual(refreshed.data["review"]["paperwork_amount"],"1500.00")
        self.assertEqual(refreshed.data["review"]["reported_transfer_amount"],"1485.00")

    def test_tenant_cannot_modify_managers_deposit_review(self):
        self.client.force_authenticate(self.tenant_user)
        result=self.client.post(
            f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/deposit-transfer-review/",
            {"paperwork_amount":"1500.00","reported_transfer_amount":"1485.00","confirmed":True,
             "source_note":"The owner records and manager statement differ"},format="json")
        self.assertEqual(result.status_code,403,result.data)


    def test_lease_builder_reconciles_split_and_preserves_receipts_fees_and_escrow(self):
        from django.core.management import call_command
        import io
        lease=self.create_active_lease()
        lease.section8=True
        lease.monthly_rent=Decimal("1485.00")
        lease.tenant_portion=Decimal("1407.00")
        lease.assistance_portion=Decimal("78.00")
        lease.save()
        start=timezone.localdate().replace(day=1)
        # The fixture bills from the first of the current month; align the
        # synthetic lease start so date validation is stable every day.
        lease.start_date=start
        lease.save(update_fields=["start_date"])
        label=start.strftime("%Y-%m")
        for type_,category,amount in (
            ("CHARGE","RENT_TENANT","1400.00"),
            ("CHARGE","LATE_FEE","50.00"),
            ("CREDIT","SECURITY DEPOSIT","1500.00"),
            ("PAYMENT","RENT_TENANT","500.00")
        ):
            PMLedgerEntry.objects.create(
                workspace=self.workspace,tenant=self.tenant,lease=lease,
                entry_date=start,entry_type=type_,category=category,amount=Decimal(amount))
        self.client.force_authenticate(self.owner)
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/lease-builder/"
        setup={
            "active":True,"billing_start_date":str(start),"due_day":1,"grace_days":5,
            "late_fee_amount":"50.00","late_fee_verified":True,"auto_late_fees":False,
            "verified_through":label,"source_note":"Signed lease and MHA monthly allocation verified",
            "monthly_overrides":{label:{"tenant":"1407.00","housing":"78.00","abated":"0.00","note":"Voucher allocation"}}
        }
        saved=self.client.patch(url,setup,format="json",**self.owner_headers())
        self.assertEqual(saved.status_code,200,saved.data)
        preview=self.client.post(url,{},format="json",**self.owner_headers())
        self.assertEqual(preview.status_code,200,preview.data)
        line=preview.data["months"][0]
        self.assertEqual(line["adjust_tenant"],"7.00")
        self.assertEqual(line["adjust_housing"],"78.00")
        original_count=PMLedgerEntry.objects.filter(tenant=self.tenant).count()
        self.assertEqual(original_count,4)
        applied=self.client.post(url,{"apply":True,"confirmed":True,"preview_token":preview.data["preview_token"]},
            format="json",**self.owner_headers())
        self.assertEqual(applied.status_code,200,applied.data)
        self.assertEqual(len(applied.data["created_entry_ids"]),2)
        fresh=self.client.post(url,{},format="json",**self.owner_headers())
        second=self.client.post(url,{"apply":True,"confirmed":True,"preview_token":fresh.data["preview_token"]},
            format="json",**self.owner_headers())
        self.assertEqual(second.status_code,200,second.data)
        self.assertEqual(second.data["created_entry_ids"],[])
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),6)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant,entry_type="PAYMENT").count(),1)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant,category="LATE_FEE").count(),1)
        self.assertEqual(applied.data["totals"]["housing_paid_recorded"],"0")
        self.assertEqual(applied.data["totals"]["housing_owed"],"78.00")
        dry=io.StringIO()
        call_command("sync_pm_lease_billing",dry_run=True,stdout=dry)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),6)
        call_command("sync_pm_lease_billing",stdout=io.StringIO())
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),6)

    def test_fee_waiver_preserves_original_and_cannot_credit_rent_in_fifo(self):
        lease=self.create_active_lease()
        start=timezone.localdate().replace(day=1)
        charge=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            lease=lease,entry_date=start,entry_type="CHARGE",category="RENT_TENANT",
            amount=Decimal("1250.00"))
        fee=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            lease=lease,entry_date=start,entry_type="CHARGE",category="LATE_FEE",
            amount=Decimal("50.00"))
        self.client.force_authenticate(self.owner)
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/late-fees/{fee.id}/waive/"
        denied=self.client.post(url,{"reason":"Review","confirmed":False},
            format="json",**self.owner_headers())
        self.assertEqual(denied.status_code,400,denied.data)
        waived=self.client.post(url,{"reason":"Owner waived late fee","confirmed":True},
            format="json",**self.owner_headers())
        self.assertEqual(waived.status_code,201,waived.data)
        duplicated=self.client.post(url,{"reason":"Owner waived late fee","confirmed":True},
            format="json",**self.owner_headers())
        self.assertEqual(duplicated.status_code,409,duplicated.data)
        allocation=self.client.get(
            f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/allocations/",
            **self.owner_headers())
        self.assertEqual(allocation.status_code,200,allocation.data)
        self.assertEqual(allocation.data["tenant_unpaid"],"1250.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant,category="LATE_FEE").count(),2)
        self.assertEqual(PMLedgerEntry.objects.get(pk=fee.id).amount,Decimal("50.00"))


    def test_monthly_rent_draft_can_save_unverified_split_without_charging_tenant(self):
        self.client.force_authenticate(self.owner)
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/simple-schedule/"
        payload={"source_note":"Owner's draft schedule pending housing authority documentation",
            "months":[
                {"month":"2026-05","rent":"1485.00","mha":"78.00"},
                {"month":"2026-08","rent":"1485.00","mha":"344.00","status":"REQUIRES_VERIFICATION"},
            ]}
        first=self.client.patch(url,payload,format="json",**self.owner_headers())
        self.assertEqual(first.status_code,200,first.data)
        self.assertEqual(first.data["schedule"]["months"][0]["tenant"],"1407.00")
        self.assertEqual(first.data["schedule"]["months"][1]["tenant"],"1141.00")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),0)
        got=self.client.get(url,**self.owner_headers())
        self.assertEqual(got.status_code,200,got.data)
        self.assertEqual(got.data["schedule"]["months"][1]["source_status"],"REQUIRES_VERIFICATION")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),0)

    def test_monthly_schedule_keeps_partial_abatement_out_of_tenant_share(self):
        self.client.force_authenticate(self.owner)
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/simple-schedule/"
        payload={"source_note":"Verified gross assistance, partial agency abatement",
                 "months":[{"month":"2026-11","rent":"1485","mha":"377","abated":"377"},
                           {"month":"2026-12","rent":"1485","mha":"377","abated":"97"}]}
        res=self.client.patch(url,payload,format="json",**self.owner_headers())
        self.assertEqual(res.status_code,200,res.data)
        self.assertEqual([x["tenant"] for x in res.data["schedule"]["months"]],["1108.00","1108.00"])
        self.assertEqual(res.data["schedule"]["months"][1]["abated"],"97.00")
        payload["months"][1]["abated"]="378"
        self.assertEqual(self.client.patch(url,payload,format="json",**self.owner_headers()).status_code,400)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),0)

    def test_review_monthly_posted_amounts_include_legacy_rent_and_exclude_escrow(self):
        self.client.force_authenticate(self.owner)
        for category,amount,method in [("RENT","704","CASH"),("RENT_TENANT","500","CASH"),
                                       ("RENT_HOUSING","280","HOUSING_AUTHORITY"),("RENT","77","HOUSING_AUTHORITY"),
                                       ("SECURITY_DEPOSIT","1485","CASH"),("UTILITY","30","CASH"),("LATE_FEE","50","CASH")]:
            PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
                entry_date="2026-12-11",entry_type="PAYMENT",category=category,amount=Decimal(amount),
                payment_method=method)
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/owner-payment-review/"
        res=self.client.get(url,**self.owner_headers())
        self.assertEqual(res.status_code,200,res.data)
        self.assertEqual(res.data["posted_by_month"]["2026-12"],{"tenant":"1204.00","housing":"357.00"})

    def test_tagged_temporary_credit_is_not_a_receipt_or_double_subtracted(self):
        lease=self.create_active_lease()
        lease.section8=True
        lease.save()
        self.client.force_authenticate(self.owner)
        PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,
            packet_type="ROXANA_2026_OWNER_REPORTED_PAYMENT_REVIEW",template_name="Owner evidence",
            field_data={"monthly_payment_summary":[{"month":"2026-03","reported_tenant_paid":"200"}]})
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date="2026-03-01",entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("1000"))
        credit=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date="2026-03-01",entry_type="CREDIT",category="RENT_TENANT",amount=Decimal("200"),
            reference="OWNER-REPORTED-RENT-ADJUSTMENT-2026-03")
        url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/owner-payment-review/"
        recon_url=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/reconcile-month/"
        preview=self.client.post(recon_url,{"month":"2026-03","contract_rent":"1000",
            "tenant_portion":"1000","housing_portion":"0","source_note":"Verified fixture rent without assistance"},format="json",**self.owner_headers())
        self.assertEqual(preview.status_code,200,preview.data)
        self.assertEqual(preview.data["tenant_charge_adjustment"],"0.00")
        report=self.client.get(url,**self.owner_headers()).data["report"]
        self.assertEqual(report["posted_tenant_balance"],"800.00")
        self.assertEqual(report["provisional_tenant_balance_if_verified"],"800.00")
        self.assertEqual(Decimal(report["pending_tenant_receipts_without_dated_transactions"]),Decimal("200.00"))
        self.assertEqual(Decimal(report["months"][0]["tenant_paid_already_posted"]),Decimal("0"))
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date="2026-04-01",entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("200"),
            reference=f"REVERSAL-{credit.id}")
        report=self.client.get(url,**self.owner_headers()).data["report"]
        self.assertEqual(report["posted_tenant_balance"],"1000.00")
        self.assertEqual(report["provisional_tenant_balance_if_verified"],"800.00")
        self.assertEqual(Decimal(report["months"][0]["temporary_reconciliation_credit"]),Decimal("0"))

    def test_correct_ledger_validates_before_reversal_and_rejects_duplicate_replacement(self):
        self.client.force_authenticate(self.owner)
        entry=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date="2026-03-01",entry_type="CREDIT",amount=Decimal("200.00"),category="RENT_TENANT",
            reference="OWNER-REPORTED-RENT-ADJUSTMENT-2026-03")
        url=f"/api/v1/pm-hub/ledger/{entry.id}/correct/"
        correct={"correction_date":"2026-12-24","reason":"Owner confirmed actual receipt date",
                 "replacement":{"entry_date":"2026-03-01","entry_type":"PAYMENT","amount":"200.00",
                                "category":"RENT_TENANT","payment_method":"OTHER"}}
        for key,value in [("amount","NaN"),("amount","-20"),("entry_type","INVALID"),("entry_date","bad"),("payment_method","INVALID")]:
            payload={**correct,"replacement":{**correct["replacement"],key:value}}
            result=self.client.post(url,payload,format="json",**self.owner_headers())
            self.assertEqual(result.status_code,400,result.data)
            self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),1)
        result=self.client.post(url,correct,format="json",**self.owner_headers())
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data["reversal"]["reference"],f"REVERSAL-{entry.id}")
        self.assertTrue(result.data["replacement"]["reference"].startswith(f"CORRECTION-{entry.id}-"))
        self.assertEqual(result.data["replacement"]["entry_type"],"PAYMENT")
        self.assertEqual(result.data["replacement"]["entry_date"],"2026-03-01")
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),3)
        duplicate=self.client.post(url,correct,format="json",**self.owner_headers())
        self.assertEqual(duplicate.status_code,409,duplicate.data)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),3)
        other=User.objects.create_user(username="other-ledger-owner",email="other-ledger@example.com")
        other_workspace=PMWorkspace.objects.create(owner=other,name="Other portfolio")
        self.client.force_authenticate(other)
        denied=self.client.post(url,correct,format="json",HTTP_X_PM_WORKSPACE_ID=str(other_workspace.id))
        self.assertEqual(denied.status_code,404,denied.data)
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),3)

    def test_duplicate_manual_rent_charge_for_may_is_rejected_clearly(self):
        self.client.force_authenticate(self.owner)
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date="2026-05-01",entry_type="CHARGE",
            category="RENT",amount=Decimal("1400.00"))
        url="/api/v1/pm-hub/ledger/"
        duplicate=self.client.post(url,{"tenant":self.tenant.id,"entry_date":"2026-05-01",
              "entry_type":"CHARGE","category":"RENT_TENANT","amount":"1407.00"},format="json",**self.owner_headers())
        self.assertEqual(duplicate.status_code,400,duplicate.data)
        self.assertIn("already has a rent charge",str(duplicate.data))
        self.assertEqual(PMLedgerEntry.objects.filter(tenant=self.tenant).count(),1)

    def test_historical_fee_preview_uses_actual_receipt_not_reversed_provisional_credit(self):
        from datetime import date
        from pm_workspace.ledger_audit_views import _historical_provisional_pairs, _allocation
        from copy import copy
        self.client.force_authenticate(self.owner)
        for month in (3, 4, 5, 6, 7):
            PMLedgerEntry.objects.create(workspace=self.workspace, tenant=self.tenant,
                entry_date=date(2026,month,1), entry_type="CHARGE", category="RENT_TENANT",
                amount=Decimal("1407.00"), created_by=self.owner)
        # Synthetic owner-reported placeholder, then native atomic correction.
        original = PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date=date(2026,3,1), entry_type="CREDIT", category="RENT_TENANT",
            amount=Decimal("2706.00"),reference="OWNER-REPORTED-RENT-ADJUSTMENT-2026-03",created_by=self.owner)
        corrected = self.client.post(f"/api/v1/pm-hub/ledger/{original.id}/correct/",
            {"correction_date":"2026-12-25","reason":"Synthetic verified receipt replaces provisional owner credit",
             "replacement":{"entry_date":"2026-03-01","entry_type":"PAYMENT","amount":"2706.00",
                "category":"RENT_TENANT","payment_method":"OTHER"}}, format="json", **self.owner_headers())
        self.assertEqual(corrected.status_code,200,corrected.data)
        reversal = PMLedgerEntry.objects.get(reference=f"REVERSAL-{original.id}",tenant=self.tenant)
        replacement = PMLedgerEntry.objects.get(reference__startswith=f"CORRECTION-{original.id}-",tenant=self.tenant)
        housing = PMLedgerEntry.objects.create(workspace=self.workspace, tenant=self.tenant,
            entry_date=date(2026,5,1),entry_type="CHARGE",category="RENT_HOUSING",amount=Decimal("78.00"),created_by=self.owner)
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
            entry_date=date(2026,5,2),entry_type="PAYMENT",category="RENT_HOUSING",
            payment_method="HOUSING_AUTHORITY",amount=Decimal("78.00"),created_by=self.owner)
        for month in (5,6,7):
            PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,
                entry_date=date(2026,month,6),entry_type="CHARGE",category="LATE_FEE",
                amount=Decimal("50.00"),reference=f"VERIFIED-LATE-{self.tenant.id}-2026-{month:02d}-AFTER_5TH",created_by=self.owner)
        rows=list(self.tenant.ledger_entries.all())
        cutoff=date(2026,5,10)
        self.assertEqual(_historical_provisional_pairs(rows,cutoff),{original.id,reversal.id})
        self.assertEqual(_historical_provisional_pairs(rows,None),set())
        preview=_allocation(rows,cutoff=cutoff)
        self.assertNotIn(original.id,{p["source_id"] for p in preview["allocations"]})
        self.assertIn(replacement.id,{p["source_id"] for p in preview["allocations"]})
        self.assertEqual(next(x["remaining"] for x in preview["obligations"] if x["id"]==housing.id),Decimal("0"))
        before=list(self.tenant.ledger_entries.order_by("id").values())
        for month in (5,6,7):
            response=self.client.post(f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/verified-late-fee/",
              {"month":f"2026-{month:02d}","stage":"AFTER_10TH","amount":"50.00","due_day":1,
               "source_note":"Synthetic signed lease and dated receipt review"},format="json",**self.owner_headers())
            self.assertEqual(response.status_code,200,response.data)
            self.assertEqual(response.data["unpaid_tenant_rent_at_grace"],"1407.00")
            self.assertTrue(response.data["eligible_for_review"])
            self.assertFalse(response.data["applied"])
        self.assertEqual(before,list(self.tenant.ledger_entries.order_by("id").values()))
        # Exact original/reversal/replacement identity and atomic timestamp are
        # mandatory. Unmatched, ambiguous, malformed, foreign or ordinary
        # reversals never receive the special historical treatment.
        for target, field, value in [
            (original,"reference","ORDINARY-CREDIT"),(reversal,"reference","REVERSAL-other"),
            (reversal,"workspace_id",self.workspace.id+100),(reversal,"tenant_id",self.tenant.id+100),
            (reversal,"category","RENT_HOUSING"),(reversal,"amount",Decimal("1")),
            (replacement,"entry_date",date(2026,3,2)),(replacement,"payment_method","HOUSING_AUTHORITY"),
            (replacement,"created_by_id",None),(replacement,"lease_id",999),
            (replacement,"reference",f"CORRECTION-{original.id}-20260101000000000000"),
        ]:
            changed=copy(target);setattr(changed,field,value)
            self.assertEqual(_historical_provisional_pairs([changed if row.id==target.id else row for row in rows],cutoff),set(),field)
        self.assertEqual(_historical_provisional_pairs([row for row in rows if row.id!=replacement.id],cutoff),set())
        self.assertEqual(_historical_provisional_pairs(rows+[copy(reversal)],cutoff),set())

    def test_statement_existing_record_claim_scope_and_document_publication(self):
        from datetime import date
        lease=self.create_active_lease()
        # Historical account exists before the new resident claims it.
        charge=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,1),entry_type="CHARGE",category="RENT_TENANT",amount=Decimal("1000"),memo="Private owner note",created_by=self.owner)
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,3),entry_type="PAYMENT",category="RENT_TENANT",amount=Decimal("100"),payment_method="CASH",reference="Private receipt reference")
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,1),entry_type="CHARGE",category="RENT_HOUSING",amount=Decimal("78"))
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,5),entry_type="PAYMENT",category="RENT_HOUSING",amount=Decimal("78"),payment_method="HOUSING_AUTHORITY")
        fee=PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,6),entry_type="CHARGE",category="LATE_FEE",amount=Decimal("50"))
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,3,1),entry_type="CREDIT",category="LATE_FEE",amount=Decimal("50"),reference=f"LATE-WAIVE-{fee.id}")
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            entry_date=date(2026,2,1),entry_type="CHARGE",category="SECURITY_DEPOSIT",amount=Decimal("400"))
        PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            packet_type="PM_SIMPLE_MONTHLY_RENT_SCHEDULE",template_name="Private draft",field_data={"source_note":"Private manager note","months":[
              {"month":"2026-01","source_status":"HISTORICAL_REFERENCE","rent":"1078","tenant":"1000","mha":"78","abated":"0"}]})
        shared=PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            packet_type="LEASE",template_name="Shared lease",status=PMDocumentPacket.Status.SENT)
        PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            packet_type="LEASE",template_name="Private draft")
        PMDocumentPacket.objects.create(workspace=self.workspace,tenant=self.tenant,lease=lease,
            packet_type="IDENTITY_TAX",template_name="Private owner filing",status=PMDocumentPacket.Status.SENT)
        other_owner=User.objects.create_user(username="other-statement-owner",password="safe-password-123")
        other_workspace=PMWorkspace.objects.create(owner=other_owner,name="Private other portfolio")
        other_tenant=PMTenant.objects.create(workspace=other_workspace,first_name="Other",last_name="Resident",email="other@example.invalid")
        foreign_lease=PMLease.objects.create(workspace=other_workspace,tenant=other_tenant,start_date=date(2026,1,1),monthly_rent=Decimal("555"))
        PMLedgerEntry.objects.create(workspace=self.workspace,tenant=self.tenant,lease=foreign_lease,
            entry_date=date(2026,2,1),entry_type="CHARGE",category="RENT",amount=Decimal("9999"))
        resident=f"/api/v1/pm-hub/billing/my-account/{self.tenant.id}/statement/"
        owner=f"/api/v1/pm-hub/billing/tenants/{self.tenant.id}/statement/"
        self.client.force_authenticate(self.owner)
        expected=self.client.get(owner,**self.owner_headers())
        self.assertEqual(expected.status_code,200,expected.data)
        self.assertEqual(expected.data["totals"]["tenant_balance"],"900.00")
        self.assertEqual(expected.data["totals"]["housing_balance"],"0.00")
        self.assertEqual(expected.data["totals"]["escrow_balance"],"400.00")
        self.assertEqual(expected.data["totals"]["late_fees_waived"],"50.00")
        self.assertEqual(expected.data["reference_months"][0]["month"],"2026-01")
        self.assertFalse(expected.data["reference_months"][0]["affects_balance"])
        self.assertEqual(len(expected.data["rows"]),7)
        self.assertNotIn("Private owner",str(expected.data))
        self.assertNotIn("Private manager",str(expected.data))
        self.assertNotIn("Private receipt",str(expected.data))
        self.assertEqual(expected["Cache-Control"],"private, no-store")
        self.client.force_authenticate(self.tenant_user)
        self.assertEqual(self.client.get(resident).status_code,404)
        before=list(self.tenant.ledger_entries.order_by("id").values())
        self.connect_tenant()
        self.client.force_authenticate(self.tenant_user)
        actual=self.client.get(resident)
        self.assertEqual(actual.status_code,200,actual.data)
        self.assertEqual(actual.data,expected.data)
        self.assertEqual(self.client.get(f"/api/v1/pm-hub/billing/my-account/{other_tenant.id}/statement/").status_code,404)
        self.assertIn(self.client.get(owner,**self.owner_headers()).status_code,(403,404))
        self.assertEqual(self.client.post(resident,{},format="json").status_code,405)
        account=self.client.get("/api/v1/pm-hub/billing/my-account/").data
        self.assertEqual(account["account"]["amount_due"],"900.00")
        self.assertEqual({doc["id"] for doc in account["documents"]},{shared.id})
        self.assertNotIn("Private owner note",str(account["ledger"]))
        self.assertEqual(before,list(self.tenant.ledger_entries.order_by("id").values()))
        self.client.force_authenticate(other_owner)
        self.assertEqual(self.client.get(resident).status_code,404)
        self.assertIn(self.client.get(owner,HTTP_X_PM_WORKSPACE_ID=str(other_workspace.id)).status_code,(403,404))

    def test_resident_home_tenant_only_current_balance_and_no_checkout(self):
        lease = self.create_active_lease()
        self.tenant.user = self.tenant_user
        self.tenant.status = PMTenant.Status.CONNECTED
        self.tenant.save(update_fields=["user", "status"])
        day = timezone.localdate()
        row = lambda kind, category, amount, method="", when=day: PMLedgerEntry.objects.create(
            workspace=self.workspace, tenant=self.tenant, lease=lease,
            entry_date=when, entry_type=kind, category=category, amount=Decimal(amount),
            payment_method=method)
        row("CHARGE", "RENT_TENANT", "1000.00")
        row("PAYMENT", "RENT_TENANT", "100.00", "OTHER", day-timedelta(days=1))
        row("CHARGE", "RENT_HOUSING", "400.00")
        row("PAYMENT", "RENT", "80.00", "HOUSING_AUTHORITY")
        row("CHARGE", "SECURITY_DEPOSIT", "250.00")
        row("CHARGE", "LATE_FEE", "50.00")
        row("CHARGE", "RENT_TENANT", "1000.00", when=day+timedelta(days=31))
        row("PAYMENT", "RENT_TENANT", "500.00", "OTHER", day+timedelta(days=30))
        before=list(self.tenant.ledger_entries.values())
        self.client.force_authenticate(self.tenant_user)
        response=self.client.get("/api/v1/pm-hub/billing/my-account/")
        self.assertEqual(response.status_code,200,response.data)
        account=response.data["account"]
        self.assertEqual(account["balance_scope"],"TENANT_ONLY")
        self.assertIsNone(account["verified_next_rent_date"])
        self.assertEqual(account["amount_due"],"950.00")
        self.assertEqual(account["current_balance"],"950.00")
        self.assertEqual(account["last_payment_amount"],"100.00")
        self.assertEqual(account["last_payment_date"],(day-timedelta(days=1)).isoformat())
        self.assertFalse(response.data["payment_collection"]["online_enabled"])
        communication=self.client.get("/api/v1/pm-hub/tenant-portal/communications/")
        self.assertEqual(communication.status_code,200)
        self.assertEqual(communication.data["tenant"]["id"],self.tenant.id)
        order_count=PMWorkOrder.objects.count()
        self.assertEqual(self.client.post("/api/v1/pm-hub/tenant-portal/communications/",{"action":"MAINTENANCE","tenant_id":self.tenant.id+999,"description":"Synthetic scope rejection"},format="json").status_code,409)
        self.assertEqual(self.client.post("/api/v1/pm-hub/tenant-portal/communications/",{"action":"MAINTENANCE","tenant_id":self.tenant.id,"occupancy_id":999999,"description":"Synthetic scope rejection"},format="json").status_code,409)
        self.assertEqual(PMWorkOrder.objects.count(),order_count)
        self.assertEqual(response["Cache-Control"],"private, no-store")
        self.assertEqual(before,list(self.tenant.ledger_entries.values()))
        from pm_workspace.billing_views import _tenant_account
        self.assertEqual(_tenant_account(self.tenant)["amount_due"],"1270.00")
        self.workspace.is_active=False
        self.workspace.save(update_fields=["is_active"])
        self.assertEqual(self.client.get("/api/v1/pm-hub/billing/my-account/").status_code,404)
        self.assertEqual(self.client.get("/api/v1/pm-hub/tenant-portal/communications/").status_code,404)

    def test_resident_weekly_schedule_only_linked_and_confirmed(self):
        self.tenant.user = self.tenant_user
        self.tenant.status = PMTenant.Status.CONNECTED
        self.tenant.save(update_fields=["user", "status"])
        scheduled = timezone.now() + timedelta(days=2)
        base = dict(workspace=self.workspace, property=self.property, unit=self.unit, category="GENERAL", description="Synthetic only")
        linked = PMWorkOrder.objects.create(**base, tenant=self.tenant, title="Linked repair", status=PMWorkOrder.Status.SCHEDULED, scheduled_for=scheduled)
        unscheduled = PMWorkOrder.objects.create(**base, tenant=self.tenant, title="Unconfirmed repair", status=PMWorkOrder.Status.NEW, scheduled_for=scheduled)
        PMWorkOrder.objects.create(**base, title="Unrelated repair", status=PMWorkOrder.Status.SCHEDULED, scheduled_for=scheduled)
        self.client.force_authenticate(self.tenant_user)
        response = self.client.get("/api/v1/pm-hub/tenant-portal/communications/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["maintenance_schedule_verified"])
        records = {r["id"]: r for r in response.data["maintenance"]}
        self.assertEqual(set(records), {linked.id, unscheduled.id})
        self.assertIsNotNone(records[linked.id]["scheduled_for"])
        self.assertIsNone(records[unscheduled.id]["scheduled_for"])

    def test_resident_weekly_rent_uses_explicit_verified_terms_not_default(self):
        from pm_workspace.billing_views import _verified_resident_due_date
        from pm_workspace.lease_billing_engine import normalize_setup, PACKET
        lease = self.create_active_lease()
        today = timezone.localdate()
        lease.start_date = today.replace(day=1)
        lease.end_date = today + timedelta(days=365)
        lease.section8 = False
        lease.save()
        self.assertIsNone(_verified_resident_due_date(self.tenant, today))
        config = normalize_setup({"active": True, "billing_start_date": str(lease.start_date), "due_day": 10, "source_note": "Verified signed lease monthly rent"}, lease)
        packet = PMDocumentPacket.objects.create(workspace=self.workspace, tenant=self.tenant, lease=lease, packet_type=PACKET, template_name="Lease schedule", field_data=config)
        due = _verified_resident_due_date(self.tenant, today)
        self.assertIsNotNone(due)
        self.assertTrue(due.endswith("-10"))
        packet.field_data = {**config, "active": False}
        packet.save(update_fields=["field_data"])
        self.assertIsNone(_verified_resident_due_date(self.tenant, today))
