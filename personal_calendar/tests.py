from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from user_accounts.models.tickets import Ticket, TicketMessage
from user_accounts.models.workforce import TicketOperationalProfile

from .models import PersonalCalendarEvent, PersonalCalendarEventAudit


User = get_user_model()


class PersonalCalendarApiTests(APITestCase):
    def make_user(self, email):
        username = email.split("@", 1)[0]
        user = User.objects.create_user(username=username, email=email, password="test-password-123")
        token, _ = Token.objects.get_or_create(user=user)
        return user, token

    def authenticate(self, token):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    def event_payload(self, **overrides):
        start = timezone.now() + timedelta(days=1)
        payload = {
            "title": "Softball tournament",
            "description": "First game",
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=2)).isoformat(),
            "timezone": "America/Chicago",
            "location_name": "Cullman Sports Complex",
            "address_line1": "1500 Sportsman Lake Rd",
            "city": "Cullman",
            "state": "AL",
            "postal_code": "35055",
            "arrival_buffer_minutes": 45,
            "reminder_minutes": 30,
        }
        payload.update(overrides)
        return payload

    def test_home_snapshot_is_bounded_owner_only_and_keeps_task_metadata(self):
        from datetime import datetime, timezone as utc
        owner, token = self.make_user("home-snapshot-owner@example.test")
        other, _ = self.make_user("home-snapshot-other@example.test")
        now = timezone.now()
        start = now.replace(hour=0,minute=0,second=0,microsecond=0)
        end = start + timedelta(days=1)
        for who,title,stamp,metadata in (
            (owner,"Today meeting",now,{}),
            (owner,"Older open task",now-timedelta(days=40),{"entity_type":"TASK","task_status":"OPEN","task_deadline":(now-timedelta(days=2)).isoformat(),"planning_area":"Finance"}),
            (owner,"Done task",now,{"entity_type":"TASK","task_status":"DONE"}),
            (owner,"Undated task",now,{"entity_type":"TASK","task_unscheduled":True}),
            (owner,"Old event",now-timedelta(days=40),{}),
            (other,"Private other",now,{"entity_type":"TASK"}),
        ):
            PersonalCalendarEvent.objects.create(owner=who,title=title,description="private description",start_at=stamp,end_at=stamp+timedelta(minutes=30),metadata=metadata)
        self.authenticate(token)
        url="/api/v1/personal-calendar/events/home-snapshot/"
        result=self.client.get(url,{"start":start.isoformat(),"end":end.isoformat()})
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data["user_id"],owner.pk)
        self.assertEqual([r["title"] for r in result.data["events"]],["Today meeting"])
        self.assertEqual([r["title"] for r in result.data["tasks"]],["Older open task","Undated task"])
        self.assertEqual(result.data["tasks"][0]["metadata"]["planning_area"],"Finance")
        self.assertNotIn("description",result.data["events"][0])
        self.assertTrue(result.data["tasks_complete"])
        self.assertEqual(self.client.get(url,{"start":"invalid","end":end.isoformat()}).status_code,400)
        self.assertEqual(self.client.post(url,{},format="json").status_code,405)

    def test_user_can_create_and_list_own_event(self):
        user, token = self.make_user("calendar-owner@example.com")
        self.authenticate(token)
        response = self.client.post("/api/v1/personal-calendar/events/", self.event_payload(), format="json")
        self.assertEqual(response.status_code, 201)
        event = PersonalCalendarEvent.objects.get(owner=user)
        self.assertEqual(event.audit_entries.count(), 1)
        self.assertEqual(event.audit_entries.first().action, PersonalCalendarEventAudit.Action.CREATED)
        response = self.client.get("/api/v1/personal-calendar/events/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_personal_task_creation_completion_refresh_and_owner_isolation(self):
        from rest_framework.test import APIClient
        owner, token = self.make_user("task-owner@example.test")
        _, outsider_token = self.make_user("task-outsider@example.test")
        self.authenticate(token)
        start = timezone.now()
        payload = {
            "title": "TEST COMPLETE", "description": "", "source": "MANUAL",
            "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=30)).isoformat(),
            "timezone": "America/Chicago", "all_day": False,
            "metadata": {"entity_type": "TASK", "task_status": "OPEN",
                         "task_priority": "HIGH", "planning_area": "Finance",
                         "task_unscheduled": True, "fixed": False},
        }
        response = self.client.post("/api/v1/personal-calendar/events/", payload, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        task_id = response.data["id"]
        detail = f"/api/v1/personal-calendar/events/{task_id}/"
        self.assertEqual(response.data["metadata"]["task_status"], "OPEN")
        completed = self.client.patch(detail, {
            "metadata": {**response.data["metadata"], "task_status": "DONE"}
        }, format="json")
        self.assertEqual(completed.status_code, 200, completed.data)
        self.assertEqual(completed.data["metadata"]["task_status"], "DONE")

        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        reopened = fresh.get("/api/v1/personal-calendar/events/", {"status": "ACTIVE", "page_size": 200})
        self.assertEqual(reopened.status_code, 200, reopened.data)
        row = next(row for row in reopened.data["results"] if row["id"] == task_id)
        self.assertEqual(row["metadata"]["task_status"], "DONE")
        self.assertEqual(row["metadata"]["planning_area"], "Finance")
        self.assertEqual(row["metadata"]["task_priority"], "HIGH")
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=owner, pk=task_id).count(), 1)
        task = PersonalCalendarEvent.objects.get(pk=task_id)
        self.assertEqual(task.audit_entries.count(), 2)

        outsider = APIClient()
        outsider.credentials(HTTP_AUTHORIZATION=f"Token {outsider_token.key}")
        self.assertEqual(outsider.get(detail).status_code, 404)
        self.assertEqual(outsider.patch(detail, {"metadata": {"task_status": "OPEN"}}, format="json").status_code, 404)

    def test_personal_projects_and_tasks_are_private_to_each_account(self):
        from rest_framework.test import APIClient
        owner, token = self.make_user("project-owner@example.test")
        other, other_token = self.make_user("project-other@example.test")
        self.authenticate(token)
        start = timezone.now()
        payload = self.event_payload(start_at=start.isoformat(), end_at=(start + timedelta(minutes=30)).isoformat())
        payload.update(title="Synthetic home project", metadata={"entity_type": "PROJECT", "project_type": "HOME", "project_status": "ACTIVE", "task_unscheduled": True})
        url = "/api/v1/personal-calendar/events/"
        created = self.client.post(url,payload,format="json")
        self.assertEqual(created.status_code,201,created.data)
        pid=created.data["id"]
        task_payload={**payload,"title":"Synthetic project task","metadata":{"entity_type":"TASK","project_id":str(pid),"task_status":"OPEN","task_unscheduled":True}}
        task=self.client.post(url,task_payload,format="json")
        self.assertEqual(task.status_code,201,task.data)
        tid=task.data["id"]
        fresh=APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        rows=fresh.get(url,{"page_size":200}).data["results"]
        self.assertEqual({r["id"] for r in rows},{pid,tid})
        done=fresh.patch(f"{url}{tid}/",{"metadata":{**task.data["metadata"],"task_status":"DONE"}},format="json")
        self.assertEqual(done.status_code,200,done.data)
        self.assertEqual(done.data["metadata"]["task_status"],"DONE")
        outsider=APIClient()
        outsider.credentials(HTTP_AUTHORIZATION=f"Token {other_token.key}")
        self.assertEqual(outsider.get(url).data["count"],0)
        for rec_id in (pid,tid):
            self.assertEqual(outsider.get(f"{url}{rec_id}/").status_code,404)
            self.assertEqual(outsider.patch(f"{url}{rec_id}/",{"title":"Not allowed"},format="json").status_code,404)
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=owner,pk__in=(pid,tid)).count(),2)
        self.assertEqual(PersonalCalendarEvent.objects.filter(owner=other).count(),0)

    def test_events_are_strictly_owner_scoped(self):
        first_user, _ = self.make_user("first@example.com")
        _, second_token = self.make_user("second@example.com")
        event = PersonalCalendarEvent.objects.create(owner=first_user, title="Private event", start_at=timezone.now() + timedelta(days=1))
        self.authenticate(second_token)
        response = self.client.get("/api/v1/personal-calendar/events/")
        self.assertEqual(response.data["count"], 0)
        response = self.client.get(f"/api/v1/personal-calendar/events/{event.id}/")
        self.assertEqual(response.status_code, 404)

    def test_end_time_before_start_is_rejected(self):
        _, token = self.make_user("invalid-event@example.com")
        self.authenticate(token)
        start = timezone.now() + timedelta(days=2)
        response = self.client.post(
            "/api/v1/personal-calendar/events/",
            self.event_payload(start_at=start.isoformat(), end_at=(start - timedelta(hours=1)).isoformat()),
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("end_at", response.data)

    def test_archive_cancel_and_restore_are_audited(self):
        user, token = self.make_user("event-actions@example.com")
        event = PersonalCalendarEvent.objects.create(owner=user, title="Appointment", start_at=timezone.now() + timedelta(days=1))
        self.authenticate(token)
        for action, expected in (
            ("cancel", PersonalCalendarEvent.Status.CANCELLED),
            ("restore", PersonalCalendarEvent.Status.ACTIVE),
            ("archive", PersonalCalendarEvent.Status.ARCHIVED),
        ):
            response = self.client.post(f"/api/v1/personal-calendar/events/{event.id}/{action}/", {}, format="json")
            self.assertEqual(response.status_code, 200)
            event.refresh_from_db()
            self.assertEqual(event.status, expected)
        self.assertEqual(event.audit_entries.count(), 3)

    def test_date_range_and_status_filters(self):
        user, token = self.make_user("filters@example.com")
        now = timezone.now()
        PersonalCalendarEvent.objects.create(owner=user, title="Soon", start_at=now + timedelta(days=1))
        PersonalCalendarEvent.objects.create(owner=user, title="Later", start_at=now + timedelta(days=30), status=PersonalCalendarEvent.Status.ARCHIVED)
        self.authenticate(token)
        response = self.client.get(
            "/api/v1/personal-calendar/events/",
            {"start": now.isoformat(), "end": (now + timedelta(days=7)).isoformat(), "status": "ACTIVE"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["title"], "Soon")

    def test_service_schedule_response_is_written_back_to_ticket_conversation(self):
        user, token = self.make_user("service-calendar@example.com")
        first = timezone.now() + timedelta(days=2)
        ticket = Ticket.objects.create(
            customer=user,
            work_title="HVAC service repair",
            service_address="123 Main St",
            service_zip="36104",
            status=Ticket.Status.SCHEDULED,
            scheduled_at=first,
        )
        event = PersonalCalendarEvent.objects.get(
            owner=user,
            source=PersonalCalendarEvent.Source.TICKET,
            external_event_id=str(ticket.pk),
        )
        moved = first + timedelta(hours=3)
        TicketOperationalProfile.objects.create(
            ticket=ticket,
            scheduled_start=moved,
            scheduled_end=moved + timedelta(minutes=90),
        )
        event.refresh_from_db()
        self.assertTrue(event.metadata["schedule_change"]["requires_response"])

        self.authenticate(token)
        response = self.client.post(
            f"/api/v1/personal-calendar/events/{event.id}/schedule-response/",
            {"response": "REQUEST_CHANGE", "note": "Afternoon works better."},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        event.refresh_from_db()
        self.assertEqual(event.metadata["schedule_change"]["status"], "REQUESTED_DIFFERENT_TIME")
        self.assertFalse(event.metadata["schedule_change"]["requires_response"])
        message = TicketMessage.objects.get(ticket=ticket)
        self.assertEqual(message.sender, user)
        self.assertEqual(message.type, TicketMessage.MessageType.SYSTEM)
        self.assertIn("requested a different service time", message.body)
        self.assertIn("Afternoon works better", message.body)

        duplicate = self.client.post(
            f"/api/v1/personal-calendar/events/{event.id}/schedule-response/",
            {"response": "ACCEPT"},
            format="json",
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(TicketMessage.objects.filter(ticket=ticket).count(), 1)

    def test_calendar_page_size_is_bounded_and_owner_scoped(self):
        user, token = self.make_user("calendar-page@example.com")
        other, _ = self.make_user("calendar-other@example.com")
        now = timezone.now()
        PersonalCalendarEvent.objects.bulk_create([
            PersonalCalendarEvent(owner=user, title=f"Event {i}", start_at=now + timedelta(minutes=i))
            for i in range(205)
        ])
        PersonalCalendarEvent.objects.create(owner=other, title="Private other", start_at=now)
        self.authenticate(token)
        url = "/api/v1/personal-calendar/events/"
        response = self.client.get(url, {"page_size": 1000, "status": "ACTIVE"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 205)
        self.assertEqual(len(response.data["results"]), 200)
        self.assertNotIn("Private other", [r["title"] for r in response.data["results"]])
        second = self.client.get(url, {"page_size": 1000, "status": "ACTIVE", "page": 2})
        self.assertEqual(len(second.data["results"]), 5)
        self.assertIsNone(second.data["next"])
