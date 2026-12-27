"""Manual founder review is separate from account email challenge proof."""
from user_accounts.models import BusinessVerification


def manual_review_ready(business, verification):
    return bool(
        verification
        and business.owner.is_active
        and business.owner.email_verified
        and (business.business_email or "").strip()
        and verification.email_verified
        and verification.identity_verified
        and verification.business_details_verified
        and len((verification.review_notes or "").strip()) >= 15
    )


def effective_review_status(business, verification):
    if not verification:
        return BusinessVerification.Status.UNVERIFIED
    if verification.status == BusinessVerification.Status.VERIFIED and not manual_review_ready(business, verification):
        return "REVIEW_REQUIRED"
    return verification.status
