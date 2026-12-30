"""Business-confirmed tax treatment, never an automatic tax calculation."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json

from user_accounts.models import Invoice, InvoiceEvent

REVIEW_VERSION = "invoice_tax_review.v1"
MAX_MONEY = Decimal("99999999.99")


def _amount(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > MAX_MONEY or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Use a non-negative amount expressed in cents.")


def invoice_tax_snapshot(invoice):
    """Hash the actual service/line/tax values that the merchant reviewed."""
    subtotal, tax, total = map(_amount, (invoice.subtotal, invoice.tax, invoice.total))
    if subtotal + tax != total or total <= 0:
        raise ValueError("Invoice subtotal plus tax must equal a positive total.")
    lines = list(invoice.line_items.order_by("id"))
    if lines and sum((_amount(line.line_subtotal) for line in lines), Decimal("0.00")) != subtotal:
        raise ValueError("Invoice line totals must match the subtotal before review.")
    for line in lines:
        quantity, price, extension = map(_amount, (line.quantity, line.unit_price, line.line_subtotal))
        if quantity <= 0 or (quantity * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != extension:
            raise ValueError("Review line quantity, unit price and total before issue.")
    ticket = invoice.ticket
    data = {
        "invoice": invoice.id,
        "business": getattr(ticket, "assigned_business_id", None),
        "category": getattr(ticket, "category_id", None),
        "work_title": getattr(ticket, "work_title", ""),
        "title": invoice.title,
        "notes": invoice.notes,
        "subtotal": str(subtotal), "tax": str(tax), "total": str(total),
        "lines": [[line.id, line.name, line.description, line.item_type,
                   str(line.quantity), str(line.unit_price), str(line.line_subtotal)] for line in lines],
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def review_invoice_tax(invoice, actor, *, confirmed, treatment, tax_amount, reference):
    if invoice.status != Invoice.Status.DRAFT or _amount(invoice.amount_paid) != 0:
        raise ValueError("Only unpaid draft invoices can be reviewed.")
    if confirmed is not True:
        raise ValueError("The authorized business operator must explicitly confirm tax treatment.")
    tax = _amount(tax_amount)
    treatment = str(treatment or "").upper()
    if treatment not in {"TAXABLE", "NON_TAXABLE", "EXEMPT", "ZERO_RATE"}:
        raise ValueError("Choose the tax treatment already verified by the business.")
    if treatment == "TAXABLE" and tax <= 0 or treatment != "TAXABLE" and tax != 0:
        raise ValueError("Enter the merchant-confirmed tax amount that matches its verified treatment.")
    reference = str(reference or "").strip()
    if not reference or len(reference) > 255:
        raise ValueError("Enter a short internal tax-review reference or reason.")
    invoice.tax = tax
    invoice.total = _amount(_amount(invoice.subtotal) + tax)
    digest = invoice_tax_snapshot(invoice)
    invoice.save(update_fields=["tax", "total", "updated_at"])
    InvoiceEvent.objects.create(
        invoice=invoice, event_type=InvoiceEvent.EventType.UPDATED, actor=actor,
        message="Authorized business operator reviewed invoice tax treatment; SyncWorks did not determine tax.",
        metadata={"review_version": REVIEW_VERSION, "snapshot": digest,
                  "treatment": treatment, "internal_reference": reference},
    )
    return digest


def invoice_tax_reviewed(invoice):
    try:
        digest = invoice_tax_snapshot(invoice)
    except ValueError:
        return False
    # The latest review is the only valid approval, tied to exact values.
    event = invoice.events.filter(
        metadata__review_version=REVIEW_VERSION, actor__isnull=False,
    ).order_by("-occurred_at", "-id").first()
    return bool(event and event.metadata.get("snapshot") == digest)


def require_invoice_tax_review(invoice):
    if invoice.status != Invoice.Status.DRAFT or _amount(invoice.amount_paid) != 0:
        raise ValueError("Only an unpaid draft invoice can be issued.")
    if not invoice_tax_reviewed(invoice):
        raise ValueError("Authorized business tax review is required before invoice issue.")
