"""Opt-in customer satisfaction receipts, no delivery or payment side effect.

The existing server-only audit store is used with a locked ticket row, not a
user-written conversation or local saved form. No historical score is inferred.
"""
from datetime import timedelta
from collections.abc import Mapping
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import AuditLog, Ticket
from user_accounts.viewsets.ticket_conversations import _business_context

ACTION = "customer_request.satisfaction.v1"
LIFECYCLE_ACTION = "customer_request.lifecycle.v1"
COMPLETED_STATUSES = {Ticket.Status.COMPLETED, Ticket.Status.INVOICED, Ticket.Status.PAID, Ticket.Status.CLOSED}
MIN_AGGREGATE_RESPONSES = 3


def _owned_ticket(user, ticket_id, *, lock=False):
    base = Ticket.objects.filter(pk=ticket_id, customer=user, customer_visible=True,
                                 archived_at__isnull=True)
    if lock:
        base = base.select_for_update()
    ticket = base.first()
    if ticket is None:
        raise Http404
    return ticket


def _verified_completed_service(ticket):
    if (ticket.status not in COMPLETED_STATUSES or not ticket.completed_at
        or not ticket.assigned_business_id or not ticket.category_id
        or not ticket.service_request_id or ticket.is_imported
        or ticket.exclude_from_operational_kpis):
        return False
    request = ticket.service_request
    if request.customer_id != ticket.customer_id or request.category_id != ticket.category_id:
        return False
    # Require the actual server-authored completion event for this provider.
    # Legacy mutable timestamps or conversation text alone cannot establish
    # which business actually completed the requested service.
    event = AuditLog.objects.filter(action=LIFECYCLE_ACTION,
        metadata__ticket_id=ticket.pk, metadata__event="completed",
        metadata__new_status=Ticket.Status.COMPLETED).order_by("-created_at","-pk").first()
    return bool(event and event.metadata.get("business_id")==ticket.assigned_business_id
                and event.metadata.get("service_id")==ticket.category_id
                and event.metadata.get("service_request_id")==ticket.service_request_id)


def _existing(ticket):
    rows = list(AuditLog.objects.filter(action=ACTION, metadata__ticket_id=ticket.pk).order_by("pk")[:2])
    if not rows:
        return None
    m = rows[0].metadata
    if (len(rows)!=1 or not isinstance(m,dict) or m.get("customer_id")!=ticket.customer_id
        or m.get("service_id")!=ticket.category_id or type(m.get("rating")) is not int
        or not 1<=m["rating"]<=5):
        return "conflict"
    return m["rating"]


def _receipt(ticket, existing):
    return {"ticket_id":ticket.pk, "eligible":existing is None and _verified_completed_service(ticket),
            "submitted":type(existing) is int, "rating":existing if type(existing) is int else None}


class TicketCustomerSatisfactionAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, ticket_id):
        ticket = _owned_ticket(request.user, ticket_id)
        event = _existing(ticket)
        if event=="conflict":
            return Response({"detail":"Rating record could not be verified. Contact support."},status=409)
        return Response(_receipt(ticket,event))

    @transaction.atomic
    def post(self, request, ticket_id):
        ticket = _owned_ticket(request.user, ticket_id, lock=True)
        if not isinstance(request.data, Mapping) or set(request.data)!={"rating"}:
            raise ValidationError({"rating":"Provide only an optional service rating of 1–5."})
        rating = request.data.get("rating")
        if type(rating) is not int or not 1<=rating<=5:
            raise ValidationError({"rating":"Choose a whole-number rating from 1 to 5."})
        existing = _existing(ticket)
        if existing=="conflict" or (existing is not None and existing!=rating):
            return Response({"detail":"A rating has already been submitted or the receipt requires review."},status=409)
        if existing==rating:
            return Response(_receipt(ticket,existing))
        if not _verified_completed_service(ticket):
            return Response({"detail":"Rating is only available after verified completion of your exact service."},status=409)
        AuditLog.objects.create(actor=request.user, action=ACTION,metadata={
            "ticket_id":ticket.pk, "customer_id":ticket.customer_id,
            "business_id":ticket.assigned_business_id,"service_id":ticket.category_id,
            "rating":rating,
        })
        # No message, email, public review, invoice, charge or solicitation.
        return Response(_receipt(ticket,rating),status=201)


class BusinessSatisfactionAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self,request):
        business,_,_ = _business_context(request)
        if business.owner_id != request.user.id:
            raise PermissionDenied("Only the owner of this business may view its satisfaction aggregate.")
        try:
            days=int(request.query_params.get("days",90))
        except (TypeError,ValueError):
            raise ValidationError({"days":"Choose 30, 90, or 365 days."})
        if days not in (30,90,365):
            raise ValidationError({"days":"Choose 30, 90, or 365 days."})
        now=timezone.now()
        start=now-timedelta(days=days)
        rows=[] if business.is_demo or business.exclude_from_kpis else list(AuditLog.objects.filter(
            action=ACTION,metadata__business_id=business.pk,created_at__gte=start,created_at__lt=now
        ).order_by("pk").values_list("metadata",flat=True))
        ids={m.get("ticket_id") for m in rows if isinstance(m,dict) and type(m.get("ticket_id")) is int}
        tickets={t.pk:t for t in Ticket.objects.filter(pk__in=ids,is_imported=False,exclude_from_operational_kpis=False).only(
            "pk","customer_id","category_id","service_request_id")}
        scores={}
        conflicts=set()
        for m in rows:
            if not isinstance(m,dict):
                continue
            tid=m.get("ticket_id"); score=m.get("rating")
            if type(tid) is not int:
                continue
            t=tickets.get(tid)
            if not t or not t.service_request_id or m.get("customer_id")!=t.customer_id or m.get("service_id")!=t.category_id:
                continue
            if type(score) is not int or not 1<=score<=5:
                continue
            if tid in scores:
                conflicts.add(tid)
            scores[tid]=score
        valid=[score for tid,score in scores.items() if tid not in conflicts]
        average=None
        if len(valid)>=MIN_AGGREGATE_RESPONSES:
            average=float((Decimal(sum(valid))/Decimal(len(valid))).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP))
        return Response({"business_id":business.pk,"window_start":start.isoformat(),"window_end_exclusive":now.isoformat(),
            "response_count":len(valid),"average_rating":average,"rating_scale_max":5,
            "minimum_responses_for_average":MIN_AGGREGATE_RESPONSES,
            "definition":"Voluntary verified completed-service responses only. Average withheld when fewer than three responses. Not representative of all customers."})
