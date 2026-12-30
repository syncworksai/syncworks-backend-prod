"""Held, pure selected-contact contract; no route, storage or messaging."""
import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email

VERSION = "syncworks_contact_methods_v2"
METHODS = ("email", "call", "text")
REQUIRED = {"version","contact_methods","share_selected_contacts"}


class ContactReviewError(ValueError):
    pass


def reviewed_contact(value):
    """Return explicit selected channels only; never recover an account contact.

    Input is the separate nested reviewed-contact envelope, not entire intake.
    Syntax only: neither email address nor phone ownership is verified.
    """
    if not isinstance(value,dict) or not REQUIRED<=set(value) or value.get("version")!=VERSION or value.get("share_selected_contacts") is not True:
        raise ContactReviewError("Review your selected contact methods and sharing choice.")
    choices=value["contact_methods"]
    if (not isinstance(choices,list) or not 1<=len(choices)<=len(METHODS)
            or any(not isinstance(item,str) or item not in METHODS for item in choices)
            or len(set(choices))!=len(choices)):
        raise ContactReviewError("Choose one or more distinct supported contact methods.")
    selected=[item for item in METHODS if item in choices]
    needs_email="email" in selected
    needs_phone=bool({"call","text"}&set(selected))
    fields=REQUIRED|({"contact_email"} if needs_email else set())|({"contact_phone"} if needs_phone else set())
    if set(value)!=fields:
        raise ContactReviewError("Provide only the contacts that match your reviewed choices.")
    result={"version":VERSION,"contact_methods":selected,"share_selected_contacts":True}
    if needs_email:
        email=value["contact_email"]
        if not isinstance(email,str) or not 1<=len(email.strip())<=254 or any(not c.isprintable() for c in email):
            raise ContactReviewError("Enter a valid selected contact email.")
        email=email.strip()
        try:validate_email(email)
        except DjangoValidationError:raise ContactReviewError("Enter a valid selected contact email.") from None
        result["contact_email"]=email
    if needs_phone:
        phone=value["contact_phone"]
        # Explicit international number: no inferred country, no lookup/SMS.
        if not isinstance(phone,str) or not re.fullmatch(r"\+[1-9][0-9]{7,14}",phone.strip()):
            raise ContactReviewError("Enter a selected phone in international format.")
        result["contact_phone"]=phone.strip()
    return result


@dataclass(frozen=True)
class ContactAccessEvidence:
    """Must be built from trusted server authorization, never client fields."""
    viewer_user_id: int
    customer_user_id: int
    customer_visible: bool
    selected_business_id: int | None = None
    assigned_business_id: int | None = None
    explicitly_accepted: bool = False
    authorized_business_participant: bool = False
    scope: str = "CUSTOMER"


def _id(value):
    return type(value) is int and value>0


def project_reviewed_contact(value, evidence):
    """Only own visible request or exact accepted business participant.

    This pure projection does NOT itself authenticate any viewer or call DB.
    Future API must construct evidence after actual role/workspace/assignment
    checks and deny all unknown, unassigned, stale or unauthorized scopes.
    """
    if (not isinstance(evidence,ContactAccessEvidence) or not _id(evidence.viewer_user_id)
            or not _id(evidence.customer_user_id) or evidence.customer_visible is not True):
        return None
    own=evidence.scope=="CUSTOMER" and evidence.viewer_user_id==evidence.customer_user_id
    business=(evidence.scope=="BUSINESS" and _id(evidence.selected_business_id) and _id(evidence.assigned_business_id)
              and evidence.selected_business_id==evidence.assigned_business_id
              and evidence.explicitly_accepted is True and evidence.authorized_business_participant is True)
    if not own and not business:return None
    try:contact=reviewed_contact(value)
    except ContactReviewError:return None
    return {**contact,"contacts_verified":False,"automatic_contact_authorized":False}
