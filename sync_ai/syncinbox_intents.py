"""Deterministic business intent signals. Email content is evidence, never authority."""
import re

PATTERNS = {
    "SALES_INQUIRY": r"\b(request (?:a |for a )?quote|quote request|sales inquiry|request for pricing|interested in (?:your|purchasing)|request for proposal)\b",
    "INVOICE": r"\b(invoice(?: number| attached| #| no\.?| due)?|bill attached)\b",
    "PAYMENT_REQUEST": r"\b(payment (?:required|due|requested|reminder)|please (?:pay|remit)|past due|overdue balance)\b",
    "PAYMENT_CONFIRMATION": r"\b(payment (?:received|successful|confirmed|completed)|paid in full|remittance advice)\b",
    "REFUND_DISPUTE": r"\b(refund|chargeback|payment dispute|payment failed|payment declined|payment reversed)\b",
    "SUPPORT": r"\b(support ticket|customer complaint|service issue|technical issue|help request)\b",
    "APPOINTMENT": r"\b(appointment confirmation|meeting invitation|appointment scheduled|booking confirmation)\b",
    "DOCUMENT_REQUEST": r"\b(request for documents|please provide (?:the )?documents|documentation required)\b",
    "PROMOTION": r"\b(newsletter|flash sale|discount code|weekly digest|promotional offer)\b",
    "SECURITY": r"\b(security alert|password reset|unusual sign.in|verify your account|fraud alert)\b",
}

def classify_intents(message):
    subject=str(message.get("subject") or "")[:500]
    preview=str(message.get("bodyPreview") or "")[:1000]
    evidence=[]
    for intent, pattern in PATTERNS.items():
        for field, value in (("subject",subject),("bodyPreview",preview)):
            match=re.search(pattern,value,re.I)
            if match:
                evidence.append({"intent":intent,"field":field,"match":match.group(0)})
                break
    intents=[e["intent"] for e in evidence]
    conflicting=(
        ("PAYMENT_CONFIRMATION" in intents and any(i in intents for i in ("PAYMENT_REQUEST","REFUND_DISPUTE")))
        or ("PROMOTION" in intents and len(intents)>1)
    )
    sensitive=any(i in intents for i in ("INVOICE","PAYMENT_REQUEST","PAYMENT_CONFIRMATION","REFUND_DISPUTE","SECURITY"))
    return {"intents":intents,"evidence":evidence,"conflicting":conflicting,
            "keep_visible":sensitive or conflicting or message.get("importance")!="normal" or message.get("hasAttachments") is not False,
            "verified_financial_event":False,"model_calls":0}
