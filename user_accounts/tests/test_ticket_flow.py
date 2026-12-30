from django.test import TransactionTestCase
from rest_framework.test import APITestCase
from rest_framework.authtoken.models import Token
from user_accounts.models import User, ServiceCategory
from user_accounts.models.roles import Roles


class TestTicketFlow(APITestCase):
    def setUp(self):
        self.customer = User.objects.create_user(
            username="c@test.com",
            email="c@test.com",
            password="Password123!",
            role=Roles.CUSTOMER,
        )
        self.token = Token.objects.create(user=self.customer)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.cat = ServiceCategory.objects.create(key="plumbing", name="Plumbing")

    def test_create_request_creates_ticket(self):
        r = self.client.post(
            "/api/v1/service-requests/",
            {"category": self.cat.id, "title": "Fix faucet", "description": "Leak"},
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertIn("ticket_id", r.data)

        r2 = self.client.get("/api/v1/tickets/")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.data["count"], 1)


    def test_email_only_intake_validates_and_persists(self):
        import json
        from user_accounts.models import ServiceRequest
        intake = {"schema": "syncworks_universal_ticket_intake_v1",
                  "contact_preference": "email", "customer_email": "customer@example.com",
                  "best_phone": ""}
        def submit():
            return self.client.post("/api/v1/service-requests/", {
                "category": self.cat.id, "title": "Email contact test",
                "description": "Synthetic request\\nSyncWorks Intake: " + json.dumps(intake),
            }, format="json")
        intake["customer_email"] = "not-an-email"
        self.assertEqual(submit().status_code, 400)
        intake["customer_email"] = "customer@example.com"
        intake["best_phone"] = "5550100"
        self.assertEqual(submit().status_code, 400)
        intake["best_phone"] = ""
        self.assertEqual(submit().status_code, 201)
        row = ServiceRequest.objects.get(customer=self.customer)
        self.assertEqual(row.intake_payload["contact_preference"], "email")
        self.assertEqual(row.intake_payload["customer_email"], "customer@example.com")
        self.assertEqual(row.intake_payload["best_phone"], "")

    def test_unsupported_structured_contact_preference_rejected(self):
        import json
        response = self.client.post("/api/v1/service-requests/", {
            "category": self.cat.id, "title": "Invalid contact preference",
            "description": "SyncWorks Intake: " + json.dumps({
                "schema": "syncworks_universal_ticket_intake_v1",
                "contact_preference": "unsupported",
            }),
        }, format="json")
        self.assertEqual(response.status_code, 400)


    def test_legacy_brace_recovery_cannot_bypass_contact_validation(self):
        import json
        response = self.client.post("/api/v1/service-requests/", {
            "category": self.cat.id, "title": "Invalid recovered contact",
            "description": "SyncWorks Intake: legacy prefix " + json.dumps({
                "schema": "syncworks_universal_ticket_intake_v1",
                "contact_preference": "email",
                "customer_email": "invalid",
            }) + " legacy suffix",
        }, format="json")
        self.assertEqual(response.status_code, 400)


    def test_missing_direct_provider_does_not_create_ticket(self):
        from user_accounts.models import Business, ServiceRequest, Ticket
        missing_id = (Business.objects.order_by("-id").values_list("id", flat=True).first() or 0) + 1
        for field in ("target_business", "business_id"):
            response = self.client.post("/api/v1/service-requests/", {
                "category": self.cat.id, "title": "Synthetic direct routing",
                field: missing_id,
            }, format="json")
            self.assertEqual(response.status_code, 400)
        self.assertFalse(ServiceRequest.objects.filter(customer=self.customer).exists())
        self.assertFalse(Ticket.objects.filter(customer=self.customer).exists())

    def test_unavailable_category_does_not_create_ticket(self):
        from user_accounts.models import ServiceRequest, Ticket
        self.cat.is_active = False
        self.cat.save(update_fields=["is_active"])
        response = self.client.post("/api/v1/service-requests/", {
            "category": self.cat.id, "title": "Synthetic inactive service",
        }, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ServiceRequest.objects.filter(customer=self.customer).exists())
        self.assertFalse(Ticket.objects.filter(customer=self.customer).exists())


    def _routing_business(self):
        from user_accounts.models import Business
        owner = User.objects.create_user(
            username="routing-owner@example.com",
            email="routing-owner@example.com",
            password="SyntheticPassword123!",
        )
        return Business.objects.create(name="Synthetic routing provider", owner=owner)

    def test_direct_routing_receipt_matches_persisted_assignment(self):
        from user_accounts.models import ServiceRequest, Ticket
        business = self._routing_business()
        response = self.client.post("/api/v1/service-requests/", {
            "category": self.cat.id, "title": "Synthetic direct request",
            "target_business": business.id,
        }, format="json")
        self.assertEqual(response.status_code, 201)
        row = ServiceRequest.objects.get(customer=self.customer)
        ticket = Ticket.objects.get(customer=self.customer)
        self.assertEqual(row.target_business_id, business.id)
        self.assertEqual(ticket.assigned_business_id, business.id)
        self.assertFalse(ticket.is_marketplace)
        self.assertEqual(response.data["ticket_id"], ticket.id)

    def test_assignment_failure_rolls_back_request_and_ticket(self):
        from unittest.mock import patch
        from user_accounts.models import ServiceRequest, Ticket, TicketMessage
        business = self._routing_business()
        original_save = Ticket.save

        def fail_assignment(instance, *args, **kwargs):
            if instance.pk and instance.assigned_business_id:
                raise RuntimeError("Synthetic assignment failure")
            return original_save(instance, *args, **kwargs)

        with patch.object(Ticket, "save", fail_assignment):
            with self.assertRaisesMessage(RuntimeError, "Synthetic assignment failure"):
                self.client.post("/api/v1/service-requests/", {
                    "category": self.cat.id, "title": "Synthetic rollback request",
                    "target_business": business.id,
                }, format="json")
        self.assertFalse(ServiceRequest.objects.filter(customer=self.customer).exists())
        self.assertFalse(Ticket.objects.filter(customer=self.customer).exists())
        self.assertFalse(TicketMessage.objects.filter(sender=self.customer).exists())


    def test_keyed_request_replays_original_ticket_and_rejects_changed_content(self):
        from uuid import uuid4
        from user_accounts.models import ServiceRequest, Ticket
        key = str(uuid4())
        payload = {"category": self.cat.id, "title": "Synthetic retry"}
        def submit(data, token=key):
            return self.client.post("/api/v1/service-requests/", data, format="json", HTTP_IDEMPOTENCY_KEY=token)
        first = submit(payload)
        self.assertEqual(first.status_code, 201)
        replay = submit(payload)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data["ticket_id"], first.data["ticket_id"])
        self.assertEqual(submit({**payload, "title": "Changed"}).status_code, 409)
        self.assertEqual(ServiceRequest.objects.filter(customer=self.customer).count(), 1)
        self.assertEqual(Ticket.objects.filter(customer=self.customer).count(), 1)
        self.assertEqual(submit(payload, str(uuid4())).status_code, 201)

    def test_keyed_request_is_customer_scoped_and_invalid_key_rejected(self):
        from uuid import uuid4
        from user_accounts.models import Ticket
        key = str(uuid4())
        payload = {"category": self.cat.id, "title": "Synthetic scoped retry"}
        def submit(token):
            return self.client.post("/api/v1/service-requests/", payload, format="json", HTTP_IDEMPOTENCY_KEY=token)
        self.assertEqual(submit("bad-key").status_code, 400)
        first = submit(key)
        self.assertEqual(first.status_code, 201)
        second_user = User.objects.create_user(username="retry-other@example.com", email="retry-other@example.com", password="SyntheticPassword123!", role=Roles.CUSTOMER)
        token = Token.objects.create(user=second_user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        second = submit(key)
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(first.data["ticket_id"], second.data["ticket_id"])
        self.assertEqual(Ticket.objects.filter(customer=second_user).count(), 1)

    def test_deleted_request_does_not_recreate_on_keyed_retry(self):
        from uuid import uuid4
        from user_accounts.models import ServiceRequest, Ticket
        key = str(uuid4())
        payload = {"category": self.cat.id, "title": "Synthetic deleted request"}
        def submit():
            return self.client.post("/api/v1/service-requests/", payload, format="json", HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(submit().status_code, 201)
        ServiceRequest.objects.filter(customer=self.customer).delete()
        self.assertEqual(submit().status_code, 409)
        self.assertFalse(Ticket.objects.filter(customer=self.customer).exists())


    def test_direct_request_acceptance_persists_in_only_selected_dashboard(self):
        from rest_framework.test import APIClient
        from user_accounts.models import Business, Ticket

        owner = User.objects.create_user(username="pilot-scope-owner", role=Roles.SBO)
        other_owner = User.objects.create_user(username="pilot-scope-other", role=Roles.SBO)
        default = Business.objects.create(name="Synthetic default", owner=owner, is_active=True)
        target = Business.objects.create(name="Synthetic target", owner=owner, is_active=True)
        unrelated = Business.objects.create(name="Synthetic unrelated", owner=other_owner, is_active=True)
        created = self.client.post("/api/v1/service-requests/", {
            "category": self.cat.id, "title": "Synthetic direct scope request",
            "target_business": target.pk,
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        ticket_id = created.data["ticket_id"]
        detail = f"/api/v1/tickets/{ticket_id}/"
        scope = {"HTTP_X_BUSINESS_ID": str(target.pk)}
        provider = APIClient()
        provider.force_authenticate(owner)
        before = provider.get("/api/v1/tickets/my/", **scope)
        self.assertEqual(before.status_code, 200, before.data)
        self.assertIn(ticket_id, [row["id"] for row in before.data])
        result = provider.post(detail + "accept/", {}, format="json", **scope)
        self.assertEqual(result.status_code, 200, result.data)
        fresh = APIClient()
        fresh.force_authenticate(owner)
        after = fresh.get("/api/v1/tickets/my/", **scope)
        self.assertEqual(after.status_code, 200, after.data)
        ticket_row = next(row for row in after.data if row["id"] == ticket_id)
        self.assertEqual(ticket_row["status"], Ticket.Status.ACCEPTED)
        normal_list = fresh.get("/api/v1/tickets/?archived=false", **scope)
        self.assertEqual(normal_list.status_code, 200, normal_list.data)
        rows = normal_list.data.get("results", []) if isinstance(normal_list.data, dict) else normal_list.data
        self.assertIn(ticket_id, [row["id"] for row in rows])
        wrong = fresh.get("/api/v1/tickets/my/", HTTP_X_BUSINESS_ID=str(default.pk))
        self.assertEqual(wrong.status_code, 200, wrong.data)
        self.assertNotIn(ticket_id, [row["id"] for row in wrong.data])
        for invalid in (str(unrelated.pk), "bad"):
            # Middleware can reject malformed header values with 400
            # before the view's explicit-scope guard returns 403.
            expected = (400, 403) if invalid == "bad" else (403,)
            self.assertIn(fresh.get("/api/v1/tickets/my/", HTTP_X_BUSINESS_ID=invalid).status_code, expected)
            self.assertIn(fresh.get(detail, HTTP_X_BUSINESS_ID=invalid).status_code, expected)
        self.assertEqual(fresh.get("/api/v1/tickets/?business_id=bad").status_code, 403)
        outsider = APIClient()
        outsider.force_authenticate(other_owner)
        self.assertIn(outsider.get(detail, HTTP_X_BUSINESS_ID=str(unrelated.pk)).status_code, (403, 404))
        customer = APIClient()
        customer.force_authenticate(self.customer)
        reopened = customer.get(detail)
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertEqual(reopened.data["status"], Ticket.Status.ACCEPTED)
        ticket = Ticket.objects.get(pk=ticket_id)
        self.assertEqual(ticket.assigned_business_id, target.pk)


class TestConcurrentServiceRequestSubmission(TransactionTestCase):
    """Exercise real independent PostgreSQL transactions rather than SQLite locks."""

    def test_two_simultaneous_requests_share_one_ticket(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from uuid import uuid4
        from django.db import connection, connections
        from rest_framework.test import APIClient
        from user_accounts.models import ServiceRequest, Ticket
        from user_accounts.models.service_requests import ServiceRequestSubmission

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locking is required")

        customer = User.objects.create_user(
            username="parallel-customer@example.com",
            email="parallel-customer@example.com",
            password="SyntheticPassword123!",
            role=Roles.CUSTOMER,
        )
        token = Token.objects.create(user=customer)
        category = ServiceCategory.objects.create(key="parallel-plumbing", name="Parallel plumbing")
        key = str(uuid4())
        barrier = Barrier(2)

        def submit():
            try:
                client = APIClient()
                client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
                barrier.wait(timeout=10)
                response = client.post(
                    "/api/v1/service-requests/",
                    {"category": category.id, "title": "Synthetic parallel submission"},
                    format="json",
                    HTTP_IDEMPOTENCY_KEY=key,
                )
                return response.status_code, response.data.get("ticket_id")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            results = [future.result(timeout=30) for future in futures]

        self.assertEqual(sorted(status for status, _ in results), [200, 201])
        self.assertIsNotNone(results[0][1])
        self.assertEqual(results[0][1], results[1][1])
        self.assertEqual(ServiceRequest.objects.filter(customer=customer).count(), 1)
        self.assertEqual(Ticket.objects.filter(customer=customer).count(), 1)
        self.assertEqual(ServiceRequestSubmission.objects.filter(customer=customer).count(), 1)


class TestPilotMarketplaceClaim(TransactionTestCase):
    """One customer request, two eligible providers, one winning claim."""

    def test_competing_providers_claim_one_customer_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connection, connections
        from rest_framework.test import APIClient
        from user_accounts.models import Business, Ticket

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locking is required")
        customer = User.objects.create_user(username="pilot-claim-customer", role=Roles.CUSTOMER)
        category = ServiceCategory.objects.create(key="pilot-claim-service", name="Pilot claim service")
        providers = []
        for i in range(2):
            owner = User.objects.create_user(username=f"pilot-claim-owner-{i}", role=Roles.SBO)
            business = Business.objects.create(owner=owner, name=f"Pilot provider {i}", is_active=True,
                accepts_marketplace_tickets=True, base_zip="36117", state="AL", service_radius_miles=25)
            business.services_offered.add(category)
            providers.append((owner, business))
        client = APIClient()
        client.force_authenticate(customer)
        response = client.post("/api/v1/service-requests/", {
            "category": category.id, "title": "Synthetic pilot claim",
            "service_zip": "36117", "is_marketplace": True,
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        ticket_id = response.data["ticket_id"]
        url = f"/api/v1/tickets/{ticket_id}/accept/"
        self.assertEqual(client.post(url, {}, format="json").status_code, 403)
        barrier = Barrier(2)

        def claim(provider):
            owner, business = provider
            try:
                api = APIClient()
                api.force_authenticate(owner)
                barrier.wait(timeout=10)
                result = api.post(url, {}, format="json", HTTP_X_BUSINESS_ID=str(business.pk))
                return result.status_code, business.pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, provider) for provider in providers]
            results = [future.result(timeout=30) for future in futures]
        winners = [business_id for status, business_id in results if status == 200]
        self.assertEqual(len(winners), 1, results)
        self.assertTrue(all(status in (200, 403, 404, 409) for status, _ in results), results)
        ticket = Ticket.objects.get(pk=ticket_id)
        self.assertEqual(ticket.assigned_business_id, winners[0])
        self.assertEqual(Ticket.objects.filter(customer=customer).count(), 1)
        winner = next(pair for pair in providers if pair[1].pk == winners[0])
        client.force_authenticate(winner[0])
        self.assertEqual(client.post(url, {}, format="json", HTTP_X_BUSINESS_ID=str(winners[0])).status_code, 409)

        # Fresh API clients model reopening the app, not cached UI state.
        detail = f"/api/v1/tickets/{ticket_id}/"
        for actor in (customer, winner[0]):
            reopened = APIClient()
            reopened.force_authenticate(actor)
            result = reopened.get(detail)
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual(result.data["status"], Ticket.Status.ACCEPTED)
        loser = next(pair for pair in providers if pair[1].pk != winners[0])
        outsider = APIClient()
        outsider.force_authenticate(loser[0])
        self.assertIn(outsider.get(detail).status_code, (403, 404))
        for action in ("start", "complete"):
            self.assertIn(outsider.post(detail + action + "/", {}, format="json").status_code, (403, 404))
        for action, expected in (("start", Ticket.Status.IN_PROGRESS), ("complete", Ticket.Status.COMPLETED)):
            result = client.post(detail + action + "/", {}, format="json", HTTP_X_BUSINESS_ID=str(winners[0]))
            self.assertEqual(result.status_code, 200, result.data)
            ticket.refresh_from_db()
            self.assertEqual(ticket.status, expected)
        reopened = APIClient()
        reopened.force_authenticate(customer)
        result = reopened.get(detail)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["status"], Ticket.Status.COMPLETED)

        # Continue the same synthetic job into invoicing, with no payment call.
        from user_accounts.models import Invoice
        invoice_payload = {"title": "Synthetic pilot invoice", "subtotal": "100.00",
                           "tax": "0.00", "total": "100.00", "payment_method": "CARD"}
        scope = {"HTTP_X_BUSINESS_ID": str(winners[0])}
        created = client.post(detail + "create_invoice/", invoice_payload, format="json", **scope)
        self.assertEqual(created.status_code, 201, created.data)
        invoice_id = created.data["id"]
        duplicate = client.post(detail + "create_invoice/", invoice_payload, format="json", **scope)
        self.assertEqual(duplicate.status_code, 409, duplicate.data)
        review = client.post(f"/api/v1/sync-ai/business/invoices/{invoice_id}/review-tax/", {"confirmed":True,"treatment":"NON_TAXABLE","tax":"0.00","reference":"Fictional review"}, format="json", **scope)
        self.assertEqual(review.status_code,200,review.data)
        sent = client.post(detail + "send_invoice/", {"invoice_id": invoice_id}, format="json", **scope)
        self.assertEqual(sent.status_code, 200, sent.data)
        invoice = Invoice.objects.get(pk=invoice_id)
        self.assertEqual(invoice.status, Invoice.Status.SENT)
        self.assertEqual(invoice.ticket_id, ticket_id)
        self.assertEqual(Invoice.objects.filter(ticket_id=ticket_id).count(), 1)
        result = reopened.get(detail)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["status"], Ticket.Status.INVOICED)
        self.assertEqual(result.data["latest_invoice"]["id"], invoice_id)
        self.assertIn(outsider.post(detail + "send_invoice/", {"invoice_id": invoice_id}, format="json").status_code, (403, 404))

        # Simulate the signed-provider boundary without contacting Stripe.
        from unittest.mock import patch
        from django.test import override_settings
        from user_accounts.models import InvoiceEvent, Notification
        from decimal import Decimal
        from types import SimpleNamespace
        from rest_framework.authtoken.models import Token
        token, _ = Token.objects.get_or_create(user=customer)
        payer = APIClient()
        payer.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        checkout_url = f"/api/v1/billing/invoices/{invoice_id}/checkout/"
        session = SimpleNamespace(id="cs_test_pilot", url="https://checkout.stripe.test/pilot",
                                  status="open", amount_total=int(invoice.total * 100), currency="usd")
        with override_settings(STRIPE_SECRET_KEY="sk_test_pilot"):
            with patch("user_accounts.viewsets.invoice_checkout.stripe.checkout.Session.create", return_value=session) as create:
                with patch("user_accounts.viewsets.invoice_checkout.stripe.checkout.Session.retrieve", return_value=session):
                    first = payer.post(checkout_url, {}, format="json")
                    second = payer.post(checkout_url, {}, format="json")
                    self.assertEqual(first.status_code, 409, first.data)
                    self.assertEqual(second.status_code, 409, second.data)
                    create.assert_not_called()
        invoice.refresh_from_db()
        self.assertFalse(invoice.stripe_checkout_session_id)
        # Existing pre-hold provider session is a synthetic fixture, not a new Checkout.
        invoice.stripe_checkout_session_id = "cs_test_pilot"
        invoice.save(update_fields=["stripe_checkout_session_id"])
        webhook = APIClient()
        event_object = {"id": "cs_test_pilot", "payment_intent": "pi_test_pilot",
                        "metadata": {"invoice_id": str(invoice_id)}, "currency": "usd",
                        "amount_total": int(invoice.total * 100), "payment_status": "paid"}

        def deliver(event_type, obj):
            with override_settings(STRIPE_SECRET_KEY="sk_test_pilot", STRIPE_INVOICE_WEBHOOK_SECRET="whsec_test_pilot"):
                with patch("user_accounts.viewsets.invoice_checkout.stripe.Webhook.construct_event",
                           return_value={"type": event_type, "data": {"object": obj}}):
                    return webhook.post("/api/v1/billing/invoices/webhook/", data=b"{}",
                                        content_type="application/json", HTTP_STRIPE_SIGNATURE="test")

        for event_type, obj in (
            ("payment_intent.payment_failed", event_object),
            ("checkout.session.completed", dict(event_object, amount_total=1)),
            ("checkout.session.completed", dict(event_object, currency="eur")),
            ("checkout.session.completed", dict(event_object, id="cs_wrong")),
            ("checkout.session.completed", dict(event_object, payment_status="unpaid")),
        ):
            response = deliver(event_type, obj)
            self.assertEqual(response.status_code, 200, response.data)
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, Invoice.Status.SENT)

        # An intent may arrive before the checkout completion event.
        invoice.stripe_payment_intent_id = ""
        invoice.save(update_fields=["stripe_payment_intent_id"])
        intent = {"id": "pi_test_pilot", "metadata": {"invoice_id": str(invoice_id)},
                  "currency": "usd", "amount_received": 10000}
        self.assertEqual(invoice.total, Decimal("100.00"))
        session.payment_intent = "pi_test_other"
        with patch("user_accounts.viewsets.invoice_checkout.stripe.checkout.Session.retrieve", return_value=session):
            response = deliver("payment_intent.succeeded", intent)
            self.assertEqual(response.status_code, 200, response.data)
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, Invoice.Status.SENT)
            session.payment_intent = "pi_test_pilot"
            response = deliver("payment_intent.succeeded", dict(intent, amount_received=1))
            self.assertEqual(response.status_code, 200, response.data)
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, Invoice.Status.SENT)
            response = deliver("payment_intent.succeeded", intent)
            self.assertEqual(response.status_code, 200, response.data)
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, Invoice.Status.PAID)

        for _ in range(2):
            response = deliver("checkout.session.completed", event_object)
            self.assertEqual(response.status_code, 200, response.data)
        invoice.refresh_from_db()
        ticket.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.PAID)
        self.assertEqual(invoice.amount_paid, invoice.total)
        self.assertEqual(ticket.status, Ticket.Status.PAID)
        self.assertEqual(InvoiceEvent.objects.filter(invoice=invoice, event_type=InvoiceEvent.EventType.PAID).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=customer, data__invoice_id=invoice_id,
                                                     data__event="INVOICE_PAID").count(), 1)
        result = reopened.get(detail)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["status"], Ticket.Status.PAID)


class CustomerTicketScopeTests(APITestCase):
    def setUp(self):
        from user_accounts.models import Business, Ticket
        self.customer=User.objects.create_user(username="scope-customer",email="scope-customer@example.com",role=Roles.CUSTOMER)
        self.admin=User.objects.create_user(username="scope-admin",email="scope-admin@example.com",is_superuser=True)
        self.other=User.objects.create_user(username="scope-other",email="scope-other@example.com",role=Roles.CUSTOMER)
        self.business=Business.objects.create(name="Scope provider",owner=self.admin)
        self.customer_ticket=Ticket.objects.create(customer=self.customer,work_title="Customer fixture")
        self.admin_ticket=Ticket.objects.create(customer=self.admin,work_title="Admin fixture")
        self.other_ticket=Ticket.objects.create(customer=self.other,assigned_business=self.business,work_title="Other fixture")
        self.hidden=Ticket.objects.create(customer=self.admin,customer_visible=False,work_title="Internal fixture")

    def personal_ids(self,user,**headers):
        self.client.force_authenticate(user)
        response=self.client.get("/api/v1/tickets/?scope=customer",**headers)
        self.assertEqual(response.status_code,200)
        return {row["id"] for row in response.data["results"]}

    def test_customer_scope_is_exactly_own_visible_rows_on_account_switch(self):
        self.assertEqual(self.personal_ids(self.customer),{self.customer_ticket.pk})
        self.assertEqual(self.personal_ids(self.other),{self.other_ticket.pk})

    def test_admin_personal_scope_never_returns_others_or_hidden_business_rows(self):
        self.assertEqual(self.personal_ids(self.admin),{self.admin_ticket.pk})
        self.assertEqual(self.personal_ids(self.admin,HTTP_X_BUSINESS_ID=str(self.business.pk)),{self.admin_ticket.pk})
        response=self.client.get("/api/v1/tickets/")
        self.assertEqual(response.status_code,200)
        self.assertTrue({self.customer_ticket.pk,self.admin_ticket.pk,self.other_ticket.pk,self.hidden.pk}.issubset({row["id"] for row in response.data["results"]}))

    def test_personal_retrieve_requires_same_visible_customer_and_ignores_stale_business(self):
        for user, own, denied in (
            (self.customer, self.customer_ticket, [self.admin_ticket, self.other_ticket, self.hidden]),
            (self.other, self.other_ticket, [self.customer_ticket, self.admin_ticket, self.hidden]),
            (self.admin, self.admin_ticket, [self.customer_ticket, self.other_ticket, self.hidden]),
        ):
            self.client.force_authenticate(user)
            detail = self.client.get(f"/api/v1/tickets/{own.pk}/?scope=customer", HTTP_X_BUSINESS_ID=str(self.business.pk))
            self.assertEqual(detail.status_code, 200, detail.data)
            self.assertEqual(detail.data["id"], own.pk)
            self.assertEqual(detail.data["customer"], user.pk)
            permissions = detail.data["workflow"]["permissions"]
            self.assertTrue(permissions["is_customer"])
            self.assertFalse(permissions["is_business_actor"])
            self.assertFalse(permissions["can_manage"])
            for ticket in denied:
                response = self.client.get(f"/api/v1/tickets/{ticket.pk}/?scope=customer", HTTP_X_BUSINESS_ID=str(self.business.pk))
                self.assertEqual(response.status_code, 404, response.data)
        # No changes to the separate authorized admin route.
        self.client.force_authenticate(self.admin)
        response = self.client.get(f"/api/v1/tickets/{self.other_ticket.pk}/")
        self.assertEqual(response.status_code, 200, response.data)

    def test_business_owner_personal_retrieve_matches_list(self):
        from user_accounts.models import Business, Ticket
        sbo = User.objects.create_user(username="scope-sbo", email="scope-sbo@example.com", role=Roles.SBO)
        own_business = Business.objects.create(name="Scope SBO provider", owner=sbo)
        own_ticket = Ticket.objects.create(customer=sbo, work_title="Personal SBO fixture")
        assigned_ticket = Ticket.objects.create(customer=self.other, assigned_business=own_business, work_title="Business only fixture")
        self.assertEqual(self.personal_ids(sbo, HTTP_X_BUSINESS_ID=str(own_business.pk)), {own_ticket.pk})
        detail = self.client.get(f"/api/v1/tickets/{own_ticket.pk}/?scope=customer", HTTP_X_BUSINESS_ID=str(own_business.pk))
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data["customer"], sbo.pk)
        denied = self.client.get(f"/api/v1/tickets/{assigned_ticket.pk}/?scope=customer", HTTP_X_BUSINESS_ID=str(own_business.pk))
        self.assertEqual(denied.status_code, 404, denied.data)
        business_detail = self.client.get(f"/api/v1/tickets/{assigned_ticket.pk}/", HTTP_X_BUSINESS_ID=str(own_business.pk))
        self.assertEqual(business_detail.status_code, 200, business_detail.data)

    def test_native_customer_cannot_bypass_hidden_ticket_scope_or_mutate_related_records(self):
        from user_accounts.models import Ticket, TicketMessage
        hidden = Ticket.objects.create(customer=self.customer, customer_visible=False, work_title="Hidden customer fixture")
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(f"/api/v1/tickets/{self.customer_ticket.pk}/").status_code, 200)
        listed = self.client.get("/api/v1/tickets/")
        self.assertNotIn(hidden.pk,{row["id"] for row in listed.data["results"]})
        path=f"/api/v1/tickets/{hidden.pk}/"
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(path+"?scope=customer").status_code, 404)
        self.assertEqual(self.client.patch(path,{"status":"CANCELLED"},format="json").status_code, 404)
        self.assertEqual(self.client.post(path+"cancel/",{},format="json").status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/ticket-messages/?ticket={hidden.pk}").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/ticket-messages/",{"ticket":hidden.pk,"body":"Not authorized"},format="json").status_code, 403)
        hidden.refresh_from_db()
        self.assertEqual(hidden.status,Ticket.Status.NEW)
        self.assertFalse(TicketMessage.objects.filter(ticket=hidden).exists())
