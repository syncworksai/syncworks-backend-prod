from __future__ import annotations

from collections.abc import Mapping
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import AuditLog, Business, BusinessVerification
from user_accounts.permissions import IsGodMode
from user_accounts.services.business_verification import effective_review_status, manual_review_ready


CHECK_FIELDS = {
    "email_verified", "phone_verified", "identity_verified", "business_details_verified",
    "payment_verified", "license_verified", "insurance_verified", "background_verified",
}


def _payload(business, verification):
    checks = verification.public_checks()
    return {
        "business": {
            "id": business.id, "name": business.name, "business_email": business.business_email,
            "phone": business.phone, "owner_id": business.owner_id, "city": business.city,
            "state": business.state, "website": business.website,
            "logo_url": business.logo.url if business.logo else None,
        },
        "status": effective_review_status(business, verification),
        "recorded_status": verification.status,
        "owner_account_email_verified": business.owner.email_verified,
        "business_email_review_method": "MANUAL_REVIEW" if verification.email_verified else "NOT_REVIEWED",
        "manual_review_ready": manual_review_ready(business, verification),
        "checks": checks, "verified_count": sum(1 for value in checks.values() if value),
        "total_checks": len(checks), "review_notes": verification.review_notes,
        "submitted_at": verification.submitted_at.isoformat() if verification.submitted_at else None,
        "verified_at": verification.verified_at.isoformat() if verification.verified_at else None,
        "updated_at": verification.updated_at.isoformat() if verification.updated_at else None,
        "disclaimer": "Business checks are manual founder review, not email challenge verification or a guarantee of service quality.",
    }


class PlatformBusinessVerificationQueueAPIView(APIView):
    permission_classes = [IsAuthenticated, IsGodMode]

    def get(self, request):
        status_filter = str(request.query_params.get("status") or "IN_REVIEW").upper()
        allowed = {choice[0] for choice in BusinessVerification.Status.choices}
        if status_filter != "ALL" and status_filter not in allowed:
            return Response({"detail": "Unknown verification status."}, status=status.HTTP_400_BAD_REQUEST)
        rows = BusinessVerification.objects.select_related("business__owner").filter(business__is_active=True)
        if status_filter != "ALL":
            rows = rows.filter(status=status_filter)
        rows = rows.order_by("-submitted_at", "-updated_at")[:250]
        counts = {key: BusinessVerification.objects.filter(status=key, business__is_active=True).count() for key in allowed}
        return Response({"results": [_payload(row.business, row) for row in rows], "counts": counts,
                         "status": status_filter, "count_basis": "RECORDED_STATUS"})


class PlatformBusinessTrustAPIView(APIView):
    """Founder-only manual review; never grant a badge from business self-report."""
    permission_classes = [IsAuthenticated, IsGodMode]

    def get(self, request, business_id):
        business = Business.objects.select_related("owner").filter(id=business_id, is_active=True).first()
        if not business:
            return Response({"detail": "Business not found."}, status=status.HTTP_404_NOT_FOUND)
        verification = BusinessVerification.objects.filter(business=business).first() or BusinessVerification(business=business)
        return Response(_payload(business, verification))

    @transaction.atomic
    def patch(self, request, business_id):
        if not isinstance(request.data, Mapping):
            return Response({"detail": "Expected a review object."}, status=status.HTTP_400_BAD_REQUEST)
        business = Business.objects.select_for_update().filter(id=business_id, is_active=True).first()
        if not business:
            return Response({"detail": "Business not found."}, status=status.HTTP_404_NOT_FOUND)
        verification = BusinessVerification.objects.select_for_update().filter(business=business).first() or BusinessVerification(business=business)
        old_status, old_checks, old_notes = verification.status, verification.public_checks(), verification.review_notes
        for field in CHECK_FIELDS:
            if field in request.data:
                if type(request.data[field]) is not bool:
                    return Response({"detail": f"{field} must be a boolean."}, status=status.HTTP_400_BAD_REQUEST)
                setattr(verification, field, request.data[field])
        if "review_notes" in request.data:
            if not isinstance(request.data["review_notes"], str):
                return Response({"detail": "Review notes must be text."}, status=status.HTTP_400_BAD_REQUEST)
            verification.review_notes = request.data["review_notes"].strip()[:5000]
        requested = request.data.get("status")
        allowed = {choice[0] for choice in BusinessVerification.Status.choices}
        if requested is not None and (not isinstance(requested, str) or requested not in allowed):
            return Response({"detail": "Unknown verification status."}, status=status.HTTP_400_BAD_REQUEST)
        if requested == BusinessVerification.Status.VERIFIED:
            if not manual_review_ready(business, verification):
                return Response({"detail": "Verify the owner's account email, manually review the business email, owner identity and business details, and record review evidence (at least 15 characters)."}, status=status.HTTP_400_BAD_REQUEST)
            verification.status = requested
            verification.verified_at = timezone.now()
        elif requested is not None:
            verification.status = requested
            verification.verified_at = None
        elif verification.status == BusinessVerification.Status.VERIFIED and not manual_review_ready(business, verification):
            verification.status = BusinessVerification.Status.IN_REVIEW
            verification.verified_at = None
        changes = verification.public_checks() != old_checks or verification.status != old_status or verification.review_notes != old_notes or requested == BusinessVerification.Status.VERIFIED
        if changes:
            verification.save()
            AuditLog.objects.create(actor=request.user, action="FOUNDER_BUSINESS_MANUAL_REVIEW", metadata={
                "business_id": business.pk, "old_status": old_status, "new_status": verification.status,
                "old_checks": old_checks, "new_checks": verification.public_checks(),
                "review_notes_changed": verification.review_notes != old_notes,
                "owner_account_email_verified": business.owner.email_verified, "review_method": "MANUAL_REVIEW",
            })
        return Response(_payload(business, verification))
