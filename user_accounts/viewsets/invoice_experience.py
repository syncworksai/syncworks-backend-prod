from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re

from django.db import transaction
from django.utils import timezone
from django.conf import settings
from django.core.mail import send_mail
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import Business, BusinessMember, Invoice, InvoiceAutomationSettings, InvoiceEvent, Notification, Ticket
from user_accounts.serializers.tickets import InvoiceSerializer
from user_accounts.services.marketplace_payment_policy import PILOT_FEE_PREVIEW_VERSION


CLOSED_INVOICE_STATUSES = {Invoice.Status.PAID, Invoice.Status.VOID}


def _money(value, default="0.00") -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _business_context(request):
    raw = request.headers.get("X-Business-Id") or request.headers.get("X-Business-ID") or request.query_params.get("business_id")
    try:
        business_id = int(raw) if raw else None
    except (TypeError, ValueError):
        business_id = None

    owned = Business.objects.filter(owner=request.user, is_active=True)
    memberships = BusinessMember.objects.filter(user=request.user, is_active=True, business__is_active=True).select_related("business")
    if business_id:
        business = Business.objects.filter(pk=business_id, is_active=True).first()
        if not business:
            raise LookupError("Business not found.")
        if business.owner_id == request.user.id:
            return business, None
        member = memberships.filter(business=business).first()
        if not member:
            raise PermissionError("You do not have access to this Business.")
        return business, member
    business = owned.order_by("id").first()
    if business:
        return business, None
    member = memberships.order_by("business_id").first()
    if member:
        return member.business, member
    raise LookupError("No active Business found.")


def _can_view_finance(business, member, user):
    if business.owner_id == user.id:
        return True
    return bool(member and (member.can_view_financials or member.can_manage_invoices))


def _can_manage_invoices(business, member, user):
    if business.owner_id == user.id:
        return True
    return bool(member and member.can_manage_invoices)


def _invoice_queryset(business):
    return (
        Invoice.objects.select_related("ticket", "ticket__customer", "ticket__service_request")
        .prefetch_related("line_items", "events")
        .filter(ticket__assigned_business=business)
        .order_by("-created_at")
    )


def _derived_state(invoice: Invoice):
    today = timezone.localdate()
    paid = _money(invoice.amount_paid)
    total = _money(invoice.total)
    if invoice.status == Invoice.Status.VOID:
        return "VOID"
    if invoice.status == Invoice.Status.PAID or (total > 0 and paid >= total):
        return "PAID"
    if paid > 0:
        return "PARTIALLY_PAID"
    if invoice.status == Invoice.Status.SENT and invoice.due_date and invoice.due_date < today:
        return "OVERDUE"
    if invoice.status == Invoice.Status.SENT:
        return "SENT"
    return "DRAFT"


def _customer_name(ticket):
    if not ticket:
        return "Customer"
    customer = getattr(ticket, "customer", None)
    if customer:
        try:
            full = (customer.get_full_name() or "").strip()
            if full:
                return full
        except Exception:
            pass
        return getattr(customer, "email", "") or "Customer"
    return "Customer"


def _notify_customer(invoice: Invoice, *, title: str, body: str, event: str, actor=None) -> None:
    ticket = getattr(invoice, "ticket", None)
    recipient = getattr(ticket, "customer", None) if ticket else None
    if not recipient:
        return
    Notification.objects.create(
        recipient=recipient,
        actor=actor,
        type=Notification.TYPE_BILLING,
        title=title,
        body=body,
        data={"invoice_id": invoice.id, "ticket_id": invoice.ticket_id, "event": event, "route": f"/customer/invoices?invoice_id={invoice.id}"},
    )


def _send_invoice(invoice: Invoice, business: Business, *, actor=None, automated=False) -> None:
    if invoice.status == Invoice.Status.VOID:
        raise ValueError("A void invoice cannot be sent.")
    invoice.status = Invoice.Status.SENT
    invoice.save(update_fields=["status", "updated_at"])
    if invoice.ticket_id and invoice.ticket:
        ticket = invoice.ticket
        fields = []
        if not ticket.invoiced_at:
            ticket.invoiced_at = timezone.now()
            fields.append("invoiced_at")
        if ticket.status != Ticket.Status.INVOICED:
            ticket.status = Ticket.Status.INVOICED
            fields.append("status")
        if fields:
            ticket.save(update_fields=fields)
    InvoiceEvent.objects.create(
        invoice=invoice,
        event_type=InvoiceEvent.EventType.SENT,
        actor=actor,
        message="Invoice automatically issued and customer notified within SyncWorks." if automated else "Invoice issued and customer notified within SyncWorks.",
        metadata={"automated": bool(automated)},
    )
    _notify_customer(
        invoice,
        title=f"Invoice #{invoice.id} is ready",
        body=f"{business.name} sent you an invoice for ${_money(invoice.total)}. Open SyncWorks to review and pay.",
        event="INVOICE_SENT",
        actor=actor,
    )


def _invoice_payload(invoice: Invoice, include_events=False, request=None):
    data = dict(InvoiceSerializer(invoice, context={"request": request, "invoice_business_access": True}).data)
    ticket = invoice.ticket
    data.update({
        "derived_state": _derived_state(invoice),
        "balance_due": str(max(Decimal("0.00"), _money(invoice.total) - _money(invoice.amount_paid))),
        "ticket_code": getattr(ticket, "ticket_code", "") if ticket else "",
        "ticket_status": getattr(ticket, "status", "") if ticket else "",
        "customer_name": _customer_name(ticket),
        "customer_email": str(getattr(getattr(ticket, "customer", None), "email", "") or ""),
        "marketplace_origin": bool(getattr(ticket, "is_marketplace", False)) if ticket else False,
        "service_title": (getattr(ticket, "work_title", "") or getattr(getattr(ticket, "service_request", None), "title", "") or invoice.title) if ticket else invoice.title,
    })
    if include_events:
        data["events"] = [{
            "id": event.id,
            "event_type": event.event_type,
            "message": event.message,
            "amount": str(event.amount) if event.amount is not None else None,
            "payment_source": event.payment_source,
            "external_reference": event.external_reference,
            "occurred_at": event.occurred_at.isoformat(),
            "actor_id": event.actor_id,
        } for event in invoice.events.all()]
    return data


def _get_invoice(business, invoice_id):
    invoice = _invoice_queryset(business).filter(pk=invoice_id).first()
    if not invoice:
        raise LookupError("Invoice not found for this Business.")
    return invoice


class BusinessInvoiceCenterView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            business, member = _business_context(request)
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=404)
        except PermissionError as exc:
            return Response({"detail": str(exc)}, status=403)
        if not _can_view_finance(business, member, request.user):
            return Response({"detail": "Financial access required."}, status=403)

        invoices = list(_invoice_queryset(business))
        state = str(request.query_params.get("state") or "").strip().upper()
        if state:
            invoices = [invoice for invoice in invoices if _derived_state(invoice) == state]

        today = timezone.localdate()
        month_start = today.replace(day=1)
        all_invoices = list(_invoice_queryset(business))
        outstanding = sum((max(Decimal("0.00"), _money(i.total) - _money(i.amount_paid)) for i in all_invoices if i.status not in CLOSED_INVOICE_STATUSES), Decimal("0.00"))
        overdue = [i for i in all_invoices if _derived_state(i) == "OVERDUE"]
        due_soon = [i for i in all_invoices if i.status == Invoice.Status.SENT and i.due_date and today <= i.due_date <= today + timedelta(days=7)]
        paid_month = sum((_money(i.amount_paid) for i in all_invoices if i.paid_at and i.paid_at.date() >= month_start), Decimal("0.00"))
        invoiced_ticket_ids = {i.ticket_id for i in all_invoices if i.ticket_id and i.status != Invoice.Status.VOID}
        ready_tickets = list(Ticket.objects.select_related("customer", "service_request").filter(assigned_business=business, status=Ticket.Status.COMPLETED).exclude(id__in=invoiced_ticket_ids).order_by("-created_at")[:50])

        suggestions = []
        if ready_tickets:
            suggestions.append({"type": "READY_TO_BILL", "count": len(ready_tickets), "message": f"{len(ready_tickets)} completed job(s) are ready to invoice."})
        if overdue:
            suggestions.append({"type": "OVERDUE", "count": len(overdue), "message": f"{len(overdue)} invoice(s) are overdue and need follow-up."})
        if due_soon:
            suggestions.append({"type": "DUE_SOON", "count": len(due_soon), "message": f"{len(due_soon)} invoice(s) are due in the next 7 days."})

        automation, _ = InvoiceAutomationSettings.objects.get_or_create(business=business)
        return Response({
            "business_id": business.id,
            "business_name": business.name,
            "permissions": {"can_manage_invoices": _can_manage_invoices(business, member, request.user)},
            "summary": {"invoice_count": len(all_invoices), "outstanding": str(outstanding.quantize(Decimal("0.01"))), "overdue_count": len(overdue), "due_soon_count": len(due_soon), "paid_this_month": str(paid_month.quantize(Decimal("0.01"))), "ready_to_bill_count": len(ready_tickets)},
            "automation": {"auto_send_invoices": automation.auto_send_invoices, "auto_reminders_enabled": automation.auto_reminders_enabled, "due_terms": automation.due_terms},
            "suggestions": suggestions,
            "ready_to_bill": [{"ticket_id": ticket.id, "ticket_code": ticket.ticket_code, "title": ticket.work_title or getattr(ticket.service_request, "title", "") or "Completed job", "customer_name": _customer_name(ticket), "marketplace_origin": bool(ticket.is_marketplace), "total_amount_cents": ticket.total_amount_cents} for ticket in ready_tickets],
            "results": [_invoice_payload(invoice, request=request) for invoice in invoices],
        })


class BusinessInvoiceDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, invoice_id: int):
        try:
            business, member = _business_context(request)
            invoice = _get_invoice(business, invoice_id)
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=404)
        except PermissionError as exc:
            return Response({"detail": str(exc)}, status=403)
        if not _can_view_finance(business, member, request.user):
            return Response({"detail": "Financial access required."}, status=403)
        data = _invoice_payload(invoice, include_events=True, request=request)
        # Limited card metadata only. Never return or store raw PAN, expiry or CVC.
        data["card_last4"] = None
        data["card_brand"] = None
        if invoice.stripe_payment_intent_id:
            try:
                import stripe
                stripe.api_key = settings.STRIPE_SECRET_KEY
                intent = stripe.PaymentIntent.retrieve(invoice.stripe_payment_intent_id, expand=["latest_charge"])
                charge = intent.get("latest_charge") or {}
                if not isinstance(charge, dict):
                    charge = stripe.Charge.retrieve(charge) if charge else {}
                card = ((charge.get("payment_method_details") or {}).get("card") or {})
                data["card_last4"] = card.get("last4")
                data["card_brand"] = card.get("brand")
            except Exception:
                # Invoice access must not depend on Stripe metadata availability.
                pass
        data["refund_eligible_for_review"] = bool(invoice.stripe_payment_intent_id and _money(invoice.amount_paid) > 0)
        data["can_manage_invoices"] = _can_manage_invoices(business, member, request.user)
        return Response(data)

    @transaction.atomic
    def patch(self, request, invoice_id: int):
        try:
            business, member = _business_context(request)
            invoice = _get_invoice(business, invoice_id)
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=404)
        except PermissionError as exc:
            return Response({"detail": str(exc)}, status=403)
        if not _can_manage_invoices(business, member, request.user):
            return Response({"detail": "Invoice management permission required."}, status=403)
        if invoice.status != Invoice.Status.DRAFT or _money(invoice.amount_paid) > 0:
            return Response({"detail": "Only unpaid draft invoices can be edited."}, status=409)
        changes = []
        for field, limit in (("title", 255), ("notes", 4000)):
            if field in request.data:
                value = str(request.data.get(field) or "").strip()
                if len(value) > limit:
                    return Response({"detail": f"{field} is too long."}, status=400)
                setattr(invoice, field, value)
                changes.append(field)
        if "due_date" in request.data:
            try:
                raw = str(request.data["due_date"] or "")
                parsed = date.fromisoformat(raw)
            except ValueError:
                return Response({"detail": "Use YYYY-MM-DD for the due date."}, status=400)
            invoice.due_date = parsed
            changes.append("due_date")
        if not changes:
            return Response({"detail": "No supported invoice fields supplied."}, status=400)
        invoice.save(update_fields=changes + ["updated_at"])
        InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.UPDATED,
                                    actor=request.user, message="Draft invoice edited.",
                                    metadata={"fields": changes})
        return Response(_invoice_payload(invoice, include_events=True, request=request))


class BusinessInvoiceFromTicketView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, ticket_id: int):
        try:
            business, member = _business_context(request)
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=404)
        except PermissionError as exc:
            return Response({"detail": str(exc)}, status=403)
        if not _can_manage_invoices(business, member, request.user):
            return Response({"detail": "Invoice management permission required."}, status=403)

        ticket = Ticket.objects.select_related("customer", "service_request").filter(pk=ticket_id, assigned_business=business).first()
        if not ticket:
            return Response({"detail": "Ticket not found for this Business."}, status=404)
        existing = Invoice.objects.filter(ticket=ticket).exclude(status=Invoice.Status.VOID).order_by("-created_at").first()
        if existing:
            return Response(_invoice_payload(existing, include_events=True, request=request), status=200)

        automation, _ = InvoiceAutomationSettings.objects.get_or_create(business=business)
        cents = int(ticket.total_amount_cents or 0)
        total = (Decimal(cents) / Decimal("100")).quantize(Decimal("0.01"))
        title = str(request.data.get("title") or ticket.work_title or getattr(ticket.service_request, "title", "") or f"Service invoice #{ticket.id}")
        due_days = request.data.get("due_days", None)
        if due_days is None:
            due_days = automation.due_days()
        try:
            due_days = max(0, min(365, int(due_days)))
        except (TypeError, ValueError):
            due_days = automation.due_days()
        invoice = Invoice.objects.create(ticket=ticket, title=title, notes=str(request.data.get("notes") or ""), subtotal=total, tax=Decimal("0.00"), total=total, due_date=timezone.localdate() + timedelta(days=due_days), payment_method=Invoice.PaymentMethod.CARD)
        InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.CREATED, actor=request.user, message="Invoice draft created from completed job.", metadata={"due_days": due_days, "auto_send_enabled": automation.auto_send_invoices})
        if automation.auto_send_invoices:
            _send_invoice(invoice, business, actor=request.user, automated=True)
        return Response(_invoice_payload(invoice, include_events=True, request=request), status=201)


class BusinessInvoiceActionView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, invoice_id: int, action_name: str):
        try:
            business, member = _business_context(request)
            invoice = _get_invoice(business, invoice_id)
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=404)
        except PermissionError as exc:
            return Response({"detail": str(exc)}, status=403)
        if not _can_manage_invoices(business, member, request.user):
            return Response({"detail": "Invoice management permission required."}, status=403)

        action_name = str(action_name or "").lower()
        if action_name == "send":
            try:
                _send_invoice(invoice, business, actor=request.user, automated=False)
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=409)
        elif action_name == "email":
            # Mail is sent only for an already-issued invoice. Never email a
            # draft that the customer's own portal intentionally hides.
            if invoice.status not in {Invoice.Status.SENT, Invoice.Status.PAID}:
                return Response({"detail": "Issue the invoice in SyncWorks before emailing it."}, status=409)
            recipient = getattr(getattr(invoice.ticket, "customer", None), "email", "") if invoice.ticket else ""
            if not recipient:
                return Response({"detail": "Customer has no email address. Use the manual mail draft or update their profile."}, status=409)
            from user_accounts.models import CommunicationPreference
            pref = CommunicationPreference.objects.filter(user=invoice.ticket.customer, business=None).first()
            if pref and not pref.email_notifications_enabled:
                return Response({"detail": "Customer email notifications are disabled."}, status=409)
            backend = str(getattr(settings, "EMAIL_BACKEND", "") or "").lower()
            if any(marker in backend for marker in ("console", "locmem", "dummy", "filebased")):
                return Response({"detail": "Transactional email provider is not configured. Use the prefilled email draft."}, status=503)
            if InvoiceEvent.objects.filter(invoice=invoice, event_type=InvoiceEvent.EventType.SENT,
                    metadata__channel="email", occurred_at__gte=timezone.now()-timedelta(seconds=60)).exists():
                return Response({"detail": "Invoice email was recently submitted. Review the timeline before sending again."}, status=409)
            frontend = (getattr(settings, "FRONTEND_URL", "https://syncworksapp.com") or "https://syncworksapp.com").rstrip("/")
            url = f"{frontend}/customer/invoices?invoice_id={invoice.id}"
            total = _money(invoice.total)
            balance = max(Decimal("0.00"), total - _money(invoice.amount_paid))
            due = invoice.due_date.isoformat() if invoice.due_date else "See invoice"
            subject = f"Invoice #{invoice.id} from {business.name}"
            body = (
                f"Hello,\n\n{business.name} has issued invoice #{invoice.id}.\n"
                f"Service: {invoice.title or 'Services'}\nInvoice date: {invoice.created_at.date().isoformat()}\nTotal: ${total}\n"
                f"Balance due: ${balance}\nDue date: {due}\n\n"
                f"View your invoice or pay securely by card in SyncWorks:\n{url}\n\n"
                "You may be asked to sign in to view your invoice.\nThank you."
            )
            if not getattr(settings, "DEFAULT_FROM_EMAIL", None):
                return Response({"detail": "Transactional sender address is not configured. Use the prefilled email draft."}, status=503)
            try:
                accepted = send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False)
            except Exception:
                return Response({"detail": "Email provider could not accept the invoice. Use the prefilled email draft."}, status=503)
            if accepted != 1:
                return Response({"detail": "Email provider did not accept the invoice. Use the prefilled email draft."}, status=503)
            InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.SENT, actor=request.user,
                message="Invoice email accepted by the configured provider; recipient delivery is not confirmed.",
                metadata={"channel":"email", "provider_accepted":True})
        elif action_name == "request-refund":
            if _money(invoice.amount_paid) <= 0:
                return Response({"detail": "There is no recorded payment to refund."}, status=409)
            try:
                requested = Decimal(str(request.data.get("amount") or "0")).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError, TypeError):
                return Response({"detail": "Enter a valid refund amount."}, status=400)
            if requested <= 0 or requested > _money(invoice.amount_paid):
                return Response({"detail": "Refund request must be positive and not exceed the recorded payment."}, status=400)
            reason = str(request.data.get("reason") or "").strip()[:300]
            if not reason:
                return Response({"detail": "A refund reason is required."}, status=400)
            if InvoiceEvent.objects.filter(invoice=invoice, payment_source="REFUND_REQUEST", metadata__refund_status="REVIEW_REQUIRED").exists():
                return Response({"detail": "A refund review is already pending for this invoice."}, status=409)
            InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.NOTE, actor=request.user,
                message="Refund review requested; no funds have been returned.", amount=requested,
                payment_source="REFUND_REQUEST", metadata={"reason":reason,"refund_status":"REVIEW_REQUIRED","processor":"STRIPE" if invoice.stripe_payment_intent_id else "EXTERNAL"})
        elif action_name == "reminder":
            if invoice.status != Invoice.Status.SENT:
                return Response({"detail": "Only sent invoices can receive a payment reminder."}, status=409)
            InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.REMINDER, actor=request.user, message="Payment reminder sent from Invoice Center.")
            _notify_customer(invoice, title=f"Payment reminder · Invoice #{invoice.id}", body=f"${max(Decimal('0.00'), _money(invoice.total) - _money(invoice.amount_paid))} remains due to {business.name}.", event="PAYMENT_REMINDER", actor=request.user)
        elif action_name == "void":
            if invoice.status == Invoice.Status.PAID:
                return Response({"detail": "Paid invoices must be reconciled, not voided."}, status=409)
            invoice.status = Invoice.Status.VOID
            invoice.save(update_fields=["status", "updated_at"])
            InvoiceEvent.objects.create(invoice=invoice, event_type=InvoiceEvent.EventType.VOIDED, actor=request.user, message=str(request.data.get("reason") or "Invoice voided."))
        elif action_name == "record-payment":
            # Serialize business-scoped reference checks and invoice balance
            # updates. No external processor, fee charge, or payment request.
            business = Business.objects.select_for_update().get(pk=business.pk)
            member = BusinessMember.objects.filter(business=business, user=request.user, is_active=True).first()
            if not business.is_active or not _can_manage_invoices(business, member, request.user):
                return Response({"detail": "Invoice management permission required."}, status=403)
            invoice = Invoice.objects.select_for_update().filter(pk=invoice_id, ticket__assigned_business=business).first()
            if not invoice:
                return Response({"detail": "Invoice not found for this Business."}, status=404)
            try:
                raw_amount = Decimal(str(request.data.get("amount") or "0"))
                if not raw_amount.is_finite() or raw_amount <= 0 or raw_amount != raw_amount.quantize(Decimal("0.01")):
                    raise ValueError("Invalid decimal.")
                amount = raw_amount.quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError, TypeError):
                return Response({"detail": "Enter a positive payment amount in cents."}, status=400)
            source = str(request.data.get("source") or "OTHER").upper()
            if source not in {"CASH","CHECK","VENMO","CASH_APP","EXTERNAL_POS","OTHER"}:
                return Response({"detail": "Only independently arranged external payments may be recorded here. SyncWorks checkout must be confirmed by its processor."}, status=400)
            reference = str(request.data.get("reference") or "").strip()
            key = str(request.data.get("idempotency_key") or request.headers.get("Idempotency-Key") or "").strip()
            if len(reference) > 120 or len(key) > 120 or (key and not re.fullmatch(r"[A-Za-z0-9:_.-]+", key)):
                return Response({"detail": "Use a short receipt or transaction identifier and a valid retry key; never enter card details."}, status=400)
            if reference and re.fullmatch(r"[0-9 -]{12,25}", reference):
                return Response({"detail": "Do not enter card/account numbers. Use a receipt identifier instead."}, status=400)
            if source in {"CHECK","VENMO","CASH_APP","EXTERNAL_POS"} and not reference:
                return Response({"detail": "A receipt or transaction reference is required for this payment method."}, status=400)
            if not reference and not key:
                return Response({"detail": "Use the receipt reference or a stable cash receipt retry key before recording payment."}, status=400)
            generated_reference = not reference
            if reference.startswith("recorded-receipt:"):
                return Response({"detail": "Use the original receipt ID or retry key, not the reserved generated-reference prefix."}, status=400)
            reference = reference or ("recorded-receipt:" + key)
            prior = InvoiceEvent.objects.filter(
                invoice__ticket__assigned_business=business,
                event_type__in=(InvoiceEvent.EventType.PAID, InvoiceEvent.EventType.PAYMENT_RECORDED),
            )
            from django.db.models import Q
            identity = Q(payment_source=source, external_reference__iexact=reference)
            if key:
                identity |= Q(invoice=invoice, metadata__idempotency_key=key)
            existing = prior.filter(identity).first()
            if existing:
                same = (
                    existing.invoice_id == invoice.id and existing.payment_source == source
                    and existing.amount == amount and existing.external_reference.lower() == reference.lower()
                )
                if not same:
                    return Response({"detail": "This receipt or retry key already belongs to a different recorded payment."}, status=409)
                payload = _invoice_payload(invoice, include_events=True, request=request)
                payload["payment_record_status"] = "ALREADY_RECORDED"
                payload["recorded_receipt_id"] = existing.id
                payload["fee_preview_if_eligible_cents"] = None
                payload["fee_preview_status"] = "HELD_ENTITLEMENT_NOT_VERIFIED"
                return Response(payload)
            if invoice.status != Invoice.Status.SENT:
                return Response({"detail": "External payments can only be recorded on issued, open invoices."}, status=409)
            if invoice.stripe_checkout_session_id or invoice.stripe_payment_intent_id or invoice.stripe_charge_id or invoice.platform_fee_collected:
                return Response({"detail": "A processor payment record exists. Reconcile it before recording an external payment."}, status=409)
            balance = max(Decimal("0.00"), _money(invoice.total) - _money(invoice.amount_paid))
            if amount > balance:
                return Response({"detail": "Payment exceeds the outstanding balance."}, status=400)
            new_paid = _money(invoice.amount_paid) + amount
            invoice.amount_paid = new_paid
            fully_paid = _money(invoice.total) > 0 and new_paid >= _money(invoice.total)
            if fully_paid:
                invoice.mark_paid(method=Invoice.PaymentMethod.CASH if source == "CASH" else Invoice.PaymentMethod.OTHER)
                invoice.platform_fee_collected = False
                invoice.platform_fee_collected_at = None
            else:
                invoice.status = Invoice.Status.SENT
            invoice.save()
            evidence = "BUSINESS_REPORTED_CASH_RECEIPT_ID" if generated_reference else "BUSINESS_REPORTED_REFERENCE"
            # The new Full+percentage plan and flat plan entitlements are not
            # yet verified. Do not assign any actual fee or preview liability.
            fee_preview = None
            event = InvoiceEvent.objects.create(
                invoice=invoice, event_type=InvoiceEvent.EventType.PAID if fully_paid else InvoiceEvent.EventType.PAYMENT_RECORDED,
                actor=request.user, message="External payment recorded for reconciliation; SyncWorks did not process this payment.",
                amount=amount, payment_source=source, external_reference=reference,
                metadata={"idempotency_key": key, "payment_evidence": evidence,
                          "processor_verified": False, "fee_preview_if_eligible_cents": fee_preview,
                          "fee_preview_policy": PILOT_FEE_PREVIEW_VERSION, "fee_status": "HELD_ENTITLEMENT_NOT_VERIFIED"},
            )
            _notify_customer(invoice, title=f"Payment reported · Invoice #{invoice.id}",
                body=("Your business provider has recorded the invoice as paid in full; SyncWorks did not process the payment."
                      if fully_paid else f"Your business provider recorded a payment of ${amount}. Remaining balance: ${max(Decimal('0.00'), _money(invoice.total)-new_paid)}. SyncWorks did not process this payment."),
                event="PAYMENT_RECORDED", actor=request.user)

        else:
            return Response({"detail": "Unknown invoice action."}, status=404)

        invoice.refresh_from_db()
        payload = _invoice_payload(invoice, include_events=True, request=request)
        if action_name == "record-payment":
            payload["payment_record_status"] = "BUSINESS_REPORTED_NOT_PROCESSOR_VERIFIED"
            payload["recorded_receipt_id"] = event.id
            payload["fee_preview_if_eligible_cents"] = fee_preview
            payload["fee_preview_status"] = "HELD_ENTITLEMENT_NOT_VERIFIED"
        if action_name == "email":
            payload["email_status"] = "PROVIDER_ACCEPTED_NOT_CONFIRMED_DELIVERED"
        return Response(payload)
