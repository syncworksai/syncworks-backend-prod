from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.exceptions import PermissionDenied

from user_accounts.services.customer_request_lifecycle_kpis import summarize_recorded_events
from user_accounts.viewsets.business_kpis import BusinessKpiViewSet


class LifecycleKpiTests(SimpleTestCase):
    def test_scope_attempt_pairs_and_observed_decision_denominator(self):
        now = timezone.now()
        start = now - timedelta(days=30)
        def row(i, ticket, business, event, minute, route="DIRECT"):
            return {"id": i, "created_at": start + timedelta(minutes=minute),
                    "metadata": {"ticket_id": ticket, "business_id": business,
                                 "event": event, "route_origin": route, "private_note": "not returned"}}
        rows = [
            row(1, 11, 1, "direct_assigned", 1),
            row(2, 11, 1, "provider_accepted", 3),
            row(3, 11, 1, "provider_declined", 4),
            row(4, 11, 2, "provider_accepted", 5, "MARKETPLACE"),
            row(5, 11, 2, "completed", 60, "MARKETPLACE"),
            row(6, 12, 1, "provider_accepted", 10, "MARKETPLACE"),
            row(7, 12, 1, "scheduled", 15, "MARKETPLACE"),
            row(8, 12, 1, "en_route", 20, "MARKETPLACE"),
            row(9, 12, 1, "on_site", 28, "MARKETPLACE"),
            row(10, 12, 1, "started", 30, "MARKETPLACE"),
            row(11, 12, 1, "completed", 60, "MARKETPLACE"),
            row(12, 12, 1, "completed", 61, "MARKETPLACE"), # duplicate, no new sample
            row(13, 13, 1, "marketplace_passed", 22, "MARKETPLACE"),
            row(14, 14, 1, "completed", 31), # no actual work-start event
            row(15, 15, 1, "provider_accepted", -20), # outside window
        ]
        result = summarize_recorded_events(rows, business_id=1, starts_at=start, ends_at=now)
        self.assertEqual(result["recorded_ticket_count"], 4)
        self.assertEqual(result["recorded_post_accept_declines"], 1)
        self.assertEqual(result["durations"]["assignment_to_accept"]["median_seconds"], 120)
        self.assertEqual(result["durations"]["accept_to_schedule"]["median_seconds"], 300)
        self.assertEqual(result["durations"]["dispatch_to_arrival"]["median_seconds"], 480)
        self.assertEqual(result["durations"]["work_start_to_completion"], {"sample_count": 1, "median_seconds": 1800, "mean_seconds": 1800})
        self.assertEqual(result["durations"]["accept_to_completion"]["sample_count"], 1)
        self.assertEqual(result["recorded_marketplace_decisions"]["denominator_distinct_tickets_with_first_recorded_decision"], 2)
        self.assertEqual(result["recorded_marketplace_decisions"]["accept_share_of_recorded_decisions"], 0.5)
        self.assertEqual(result["event_counts"]["completed"], 2)
        self.assertIn("lead_acceptance_rate", result["unavailable"])
        self.assertNotIn("private_note", str(result))

    def test_missing_pairs_do_not_become_zero_duration(self):
        now=timezone.now()
        result=summarize_recorded_events([],business_id=1,starts_at=now-timedelta(days=7),ends_at=now)
        self.assertIsNone(result["durations"]["dispatch_to_arrival"]["median_seconds"])
        self.assertIsNone(result["recorded_marketplace_decisions"]["accept_share_of_recorded_decisions"])

    def test_owner_only_and_window_validation_before_read(self):
        view = BusinessKpiViewSet.as_view({"get": "recorded_lifecycle"})
        factory=APIRequestFactory()
        business=SimpleNamespace(pk=8,owner_id=1)
        with patch("user_accounts.viewsets.business_kpis._business_context", return_value=(business,None,True)), patch("user_accounts.viewsets.business_kpis.owner_lifecycle_snapshot", return_value={"business_id":8}) as read:
            request=factory.get("/business-kpis/recorded-lifecycle/?days=30")
            force_authenticate(request, user=SimpleNamespace(id=2,is_authenticated=True))
            self.assertEqual(view(request).status_code,403)
            read.assert_not_called()
            request=factory.get("/business-kpis/recorded-lifecycle/?days=3000")
            force_authenticate(request, user=SimpleNamespace(id=1,is_authenticated=True))
            self.assertEqual(view(request).status_code,400)
            read.assert_not_called()
            request=factory.get("/business-kpis/recorded-lifecycle/?days=7")
            force_authenticate(request, user=SimpleNamespace(id=1,is_authenticated=True))
            self.assertEqual(view(request).status_code,200)
            read.assert_called_once_with(business,days=7)

from django.test import TestCase
from user_accounts.models import AuditLog, Business, BusinessMember, ServiceCategory, ServiceRequest, Ticket, User
from user_accounts.models.roles import Roles
from user_accounts.services.customer_request_lifecycle_kpis import ACTION, owner_lifecycle_snapshot


class LifecycleKpiQueryTests(TestCase):
    def test_owner_scope_historical_assignment_and_excluded_data(self):
        customer=User.objects.create_user(username="kpi-customer",role=Roles.CUSTOMER)
        owner=User.objects.create_user(username="kpi-owner",role=Roles.SBO)
        outsider=User.objects.create_user(username="kpi-other",role=Roles.SBO)
        employee=User.objects.create_user(username="kpi-employee",role=User.ROLE_EMPLOYEE)
        business=Business.objects.create(owner=owner,name="Fictional first business",base_zip="36104",
            business_presence_mode=Business.PRESENCE_ON_SITE,accepts_marketplace_tickets=True)
        other=Business.objects.create(owner=outsider,name="Fictional second business",base_zip="36104",
            business_presence_mode=Business.PRESENCE_ON_SITE,accepts_marketplace_tickets=True)
        BusinessMember.objects.create(business=business,user=employee,is_active=True)
        service=ServiceCategory.objects.create(name="Synthetic outlet",key="kpi-fixture-outlet")
        business.services_offered.add(service); other.services_offered.add(service)
        def ticket(**kw):
            req=ServiceRequest.objects.create(customer=customer,category=service,title="Synthetic request")
            return Ticket.objects.create(service_request=req,customer=customer,category=service,
                service_zip="36104",**kw)
        prior=ticket(assigned_business=other,status=Ticket.Status.ACCEPTED)
        imported=ticket(assigned_business=business,is_imported=True)
        excluded=ticket(assigned_business=business,exclude_from_operational_kpis=True)
        foreign=ticket(assigned_business=other)
        open_ticket=ticket(is_marketplace=True)
        for t,b,event in [(prior,business,"provider_accepted"),(prior,business,"provider_declined"),
                          (prior,other,"provider_accepted"),(imported,business,"completed"),
                          (excluded,business,"completed"),(foreign,other,"completed")]:
            AuditLog.objects.create(actor=owner,action=ACTION,metadata={"ticket_id":t.id,"business_id":b.id,
                "event":event,"route_origin":"MARKETPLACE","business_name":b.name})
        with patch("user_accounts.services.tickets._zip_within_radius", return_value=False):
            report=owner_lifecycle_snapshot(business,days=30)
        self.assertEqual(report["recorded_ticket_count"],1)
        self.assertEqual(report["event_counts"]["provider_accepted"],1)
        self.assertEqual(report["event_counts"]["provider_declined"],1)
        self.assertEqual(report["event_counts"]["completed"],0)
        self.assertEqual(report["eligible_open_requests_now"],1)
        self.assertNotIn(other.name,str(report))
        factory=APIRequestFactory(); view=BusinessKpiViewSet.as_view({"get":"recorded_lifecycle"})
        for actor in (outsider,employee,customer):
            req=factory.get("/business-kpis/recorded-lifecycle/",HTTP_X_BUSINESS_ID=str(business.id))
            force_authenticate(req,user=actor)
            self.assertEqual(view(req).status_code,403)
        req=factory.get("/business-kpis/recorded-lifecycle/",HTTP_X_BUSINESS_ID=str(business.id))
        force_authenticate(req,user=owner)
        with patch("user_accounts.services.tickets._zip_within_radius",return_value=False):
            result=view(req)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["business_id"],business.id)
