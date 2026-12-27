from rest_framework.test import APITestCase
from rest_framework.authtoken.models import Token

from user_accounts.models import User, ServiceCategory
from user_accounts.models.roles import Roles
from user_accounts.services.tickets import create_request_and_ticket


class TestMessagePermissions(APITestCase):
    def setUp(self):
        self.customer = User.objects.create_user(
            username="cust@test.com",
            email="cust@test.com",
            password="Password123!",
            role=Roles.CUSTOMER,
        )
        self.token = Token.objects.create(user=self.customer)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")

        self.cat = ServiceCategory.objects.create(key="plumbing", name="Plumbing")
        sr = create_request_and_ticket(self.customer, self.cat, "Fix", "Leak")
        self.ticket = sr.ticket

    def test_customer_cannot_post_internal(self):
        r = self.client.post(
            "/api/v1/ticket-messages/",
            {"ticket": self.ticket.id, "body": "internal", "type": "INTERNAL"},
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["type"], "USER")

    def test_message_list_requires_ticket_scope(self):
        from user_accounts.models import TicketMessage
        TicketMessage.objects.create(ticket=self.ticket,sender=self.customer,type="USER",body="private customer note")
        res=self.client.get("/api/v1/ticket-messages/")
        # TicketParticipantRequired intentionally refuses unscoped list access.
        # Do not weaken this to a successful broad inbox response.
        self.assertEqual(res.status_code,403)
        self.assertNotIn("private customer note", str(res.data))

    def test_message_list_is_accessible_for_own_ticket(self):
        from user_accounts.models import TicketMessage
        TicketMessage.objects.create(ticket=self.ticket,sender=self.customer,type="USER",body="job conversation")
        res=self.client.get("/api/v1/ticket-messages/",{"ticket":self.ticket.pk})
        self.assertEqual(res.status_code,200)
        messages=res.data.get("results",[]) if isinstance(res.data,dict) else res.data
        self.assertGreaterEqual(len(messages),1)
