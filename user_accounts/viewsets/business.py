# backend/user_accounts/viewsets/business.py
from __future__ import annotations

import os
import uuid
import smtplib
from django.core.mail import BadHeaderError
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.text import get_valid_filename
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import AuditLog, Business, BusinessMember, BusinessVerification, InviteCode
from user_accounts.serializers.business import BusinessMemberSerializer, BusinessSerializer
from user_accounts.services.zip_territory import explicit_zip_codes, replace_explicit_territory, validated_zip_codes
from user_accounts.serializers.employees import (
    EmployeeInviteAcceptSerializer,
    EmployeeInviteCreateSerializer,
    EmployeeInviteResponseSerializer,
)
from user_accounts.services.employees import (
    accept_employee_invite,
    invite_employee,
    terminate_member,
)


MAX_LOGO_UPLOAD_MB = 5
ALLOWED_LOGO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}


def _is_platform_admin(user) -> bool:
    return bool(
        getattr(user, "is_platform_admin", False)
        or getattr(user, "is_superuser", False)
        or getattr(user, "is_staff", False)
    )


def _can_access_business(user, business: Business) -> bool:
    if _is_platform_admin(user):
        return True

    if getattr(business, "owner_id", None) == getattr(user, "id", None):
        return True

    return BusinessMember.objects.filter(
        business=business,
        user=user,
        is_active=True,
    ).exists()


def _can_manage_business(user, business: Business) -> bool:
    if _is_platform_admin(user):
        return True

    if getattr(business, "owner_id", None) == getattr(user, "id", None):
        return True

    member = BusinessMember.objects.filter(
        business=business,
        user=user,
        is_active=True,
    ).first()

    if not member:
        return False

    # Business administration is an explicit permission, independent of job title.
    return bool(getattr(member, "can_manage_settings", False))


def _can_manage_team(user, business: Business) -> bool:
    if _is_platform_admin(user):
        return True

    if getattr(business, "owner_id", None) == getattr(user, "id", None):
        return True

    member = BusinessMember.objects.filter(
        business=business,
        user=user,
        is_active=True,
    ).first()

    if not member:
        return False

    # Roles are labels/default presets, not permanent authorization.
    # Only the actual business owner and explicitly permitted members manage team access.
    return bool(getattr(member, "can_manage_team", False))


def _require_business_access(user, business: Business) -> None:
    if not _can_access_business(user, business):
        raise PermissionDenied("You do not have access to this business.")


def _require_business_manage_access(user, business: Business) -> None:
    if not _can_manage_business(user, business):
        raise PermissionDenied("You do not have permission to manage this business.")


def _require_team_manage_access(user, business: Business) -> None:
    if not _can_manage_team(user, business):
        raise PermissionDenied(
            "You do not have permission to manage team members for this business."
        )


def _owner_role_value() -> str:
    if hasattr(BusinessMember, "ROLE_OWNER"):
        return BusinessMember.ROLE_OWNER

    member_role = getattr(BusinessMember, "MemberRole", None)
    if member_role and hasattr(member_role, "OWNER"):
        return member_role.OWNER

    return "OWNER"


def _validate_logo_file(file_obj) -> None:
    if not file_obj:
        raise ValidationError({"logo": ["No logo file was uploaded."]})

    size = int(getattr(file_obj, "size", 0) or 0)
    max_bytes = MAX_LOGO_UPLOAD_MB * 1024 * 1024

    if size > max_bytes:
        raise ValidationError(
            {"logo": [f"Logo must be {MAX_LOGO_UPLOAD_MB}MB or smaller."]}
        )

    filename = str(getattr(file_obj, "name", "") or "").strip()
    _, ext = os.path.splitext(filename.lower())

    if ext not in ALLOWED_LOGO_EXTENSIONS:
        raise ValidationError(
            {"logo": ["Logo must be a PNG, JPG, JPEG, WEBP, or SVG file."]}
        )


def _build_logo_url(request, business: Business) -> str | None:
    try:
        logo = getattr(business, "logo", None)
        if not logo:
            return None

        if request:
            return request.build_absolute_uri(logo.url)

        return logo.url
    except Exception:
        return None


class BusinessViewSet(viewsets.ModelViewSet):
    """
    Routes:
      GET    /businesses/
      POST   /businesses/
      GET    /businesses/{id}/
      PATCH  /businesses/{id}/
      GET    /businesses/me/
      POST   /businesses/{id}/upload-logo/

    Supports:
      - JSON PATCH for normal settings
      - multipart POST for business logo uploads
    """

    serializer_class = BusinessSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_queryset(self):
        user = self.request.user

        base_qs = Business.objects.prefetch_related("services_offered")

        if _is_platform_admin(user):
            return base_qs.all().order_by("-created_at")

        return (
            base_qs.filter(
                Q(owner=user) | Q(members__user=user, members__is_active=True)
            )
            .distinct()
            .order_by("-created_at")
        )

    @transaction.atomic
    def perform_create(self, serializer):
        business = serializer.save(owner=self.request.user,accepts_marketplace_tickets=serializer.validated_data.get("accepts_marketplace_tickets",False) is True)
        owner_role = _owner_role_value()

        membership, created = BusinessMember.objects.get_or_create(
            business=business,
            user=self.request.user,
            defaults={"role": owner_role, "is_active": True},
        )

        if created or str(getattr(membership, "role", "")) != str(owner_role):
            membership.role = owner_role
            membership.is_active = True

            if hasattr(membership, "apply_role_defaults"):
                membership.apply_role_defaults()

            membership.save()

    @transaction.atomic
    def perform_update(self, serializer):
        # This is the routed BusinessViewSet, not the similarly named legacy file.
        business = Business.objects.select_for_update().get(pk=self.get_object().pk)
        _require_business_manage_access(self.request.user, business)
        serializer.instance = business
        prior = {field: getattr(business, field) for field in ("business_email", "owner_name", "name", "phone")}
        updated = serializer.save()
        changed = [field for field, value in prior.items() if getattr(updated, field) != value]
        if changed:
            verification = BusinessVerification.objects.select_for_update().filter(business=updated).first()
            if verification:
                if "business_email" in changed:
                    verification.email_verified = False
                if "owner_name" in changed:
                    verification.identity_verified = False
                if "name" in changed:
                    verification.business_details_verified = False
                if "phone" in changed:
                    verification.phone_verified = False
                if set(changed) & {"business_email", "owner_name", "name"} and verification.status == BusinessVerification.Status.VERIFIED:
                    verification.status = BusinessVerification.Status.IN_REVIEW
                    verification.verified_at = None
                verification.save()
                AuditLog.objects.create(actor=self.request.user, action="BUSINESS_CONTACT_REVIEW_INVALIDATED", metadata={"business_id": updated.pk, "changed_fields": changed})

    def destroy(self, request, *args, **kwargs):
        # Generic cascade deletion is never an authorized workspace cleanup path.
        # Return before object lookup so even unrelated IDs reveal nothing.
        return Response({"detail": "Business deletion is disabled to preserve workspace records."}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def perform_destroy(self, instance):
        raise PermissionDenied("Business deletion is disabled to preserve workspace records.")

    def retrieve(self, request, *args, **kwargs):
        business = self.get_object()
        _require_business_access(request.user, business)
        return super().retrieve(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return super().partial_update(request, *args, **kwargs)

    @action(detail=True, methods=['get', 'patch'], url_path='territory')
    @transaction.atomic
    def territory(self, request, pk=None):
        business = self.get_object()
        # Actual owner only, not broad platform admin or a manager permission.
        if business.owner_id != request.user.pk:
            raise PermissionDenied('Only the business owner can edit explicit ZIP territory.')
        if request.method == 'PATCH':
            business = Business.objects.select_for_update().get(pk=business.pk)
            if business.owner_id != request.user.pk:
                raise PermissionDenied('Only the business owner can edit explicit ZIP territory.')
            if not isinstance(request.data, dict) or set(request.data) != {'zip_codes'}:
                raise ValidationError({'zip_codes': 'Provide only the explicit ZIP list.'})
            try:
                codes = validated_zip_codes(request.data['zip_codes'])
            except ValueError as exc:
                raise ValidationError({'zip_codes': str(exc)})
            prior = explicit_zip_codes(business)
            replacement = replace_explicit_territory(business.service_areas, codes)
            if replacement != business.service_areas:
                business.service_areas = replacement
                business.save(update_fields=['service_areas'])
                AuditLog.objects.create(actor=request.user, action='BUSINESS_EXPLICIT_ZIP_TERRITORY_UPDATED', metadata={'business_id': business.pk, 'prior_mode': 'LEGACY' if prior is None else 'EXPLICIT_ZIP', 'zip_count': len(codes)})
        codes = explicit_zip_codes(business)
        return Response({'business_id': business.pk, 'mode': 'LEGACY' if codes is None else 'EXPLICIT_ZIP', 'zip_codes': codes or [], 'can_edit': True, 'base_zip': business.base_zip, 'service_radius_miles': business.service_radius_miles, 'coverage_availability_verified': False}, headers={'Cache-Control': 'private, no-store'})

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request):
        qs = self.get_queryset()
        page = self.paginate_queryset(qs)

        if page is not None:
            ser = self.get_serializer(page, many=True)
            return self.get_paginated_response(ser.data)

        ser = self.get_serializer(qs, many=True)
        return Response(ser.data, status=status.HTTP_200_OK)

    @action(
        detail=True,
        methods=["post"],
        url_path="upload-logo",
        parser_classes=[MultiPartParser, FormParser],
    )
    def upload_logo(self, request, pk=None):
        business = self.get_object()
        _require_business_manage_access(request.user, business)

        file_obj = request.FILES.get("logo") or request.FILES.get("file")
        _validate_logo_file(file_obj)

        try:
            media_root = Path(settings.MEDIA_ROOT)
            upload_dir = media_root / "business_logos"
            upload_dir.mkdir(parents=True, exist_ok=True)

            original_name = str(getattr(file_obj, "name", "") or "logo.png")
            safe_name = get_valid_filename(original_name)
            _, ext = os.path.splitext(safe_name.lower())

            if not ext:
                ext = ".png"

            filename = f"business_{business.id}_{uuid.uuid4().hex[:12]}{ext}"
            relative_path = f"business_logos/{filename}"
            absolute_path = upload_dir / filename

            with absolute_path.open("wb+") as destination:
                for chunk in file_obj.chunks():
                    destination.write(chunk)

            # Important:
            # Store the relative path only. This avoids Django's storage layer
            # trying to write to the old /var/data path.
            business.logo.name = relative_path
            business.save(update_fields=["logo"])

        except Exception as exc:
            return Response(
                {
                    "detail": "Logo upload failed while saving the file.",
                    "error": str(exc),
                    "media_root": str(settings.MEDIA_ROOT),
                    "env_django_media_root": os.environ.get("DJANGO_MEDIA_ROOT", ""),
                    "media_root_writable": os.access(settings.MEDIA_ROOT, os.W_OK),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {
                "id": business.id,
                "name": business.name,
                "logo_url": _build_logo_url(request, business),
            },
            status=status.HTTP_200_OK,
        )


class BusinessTeamViewSet(viewsets.ViewSet):
    """
    Routes:
      POST /businesses/{id}/invite-employee/
      GET  /businesses/{id}/members/
    """

    permission_classes = [IsAuthenticated]

    def _get_business(self, pk: int) -> Business:
        try:
            return Business.objects.get(pk=pk)
        except Business.DoesNotExist:
            raise ValidationError({"detail": "Business not found."})

    @action(detail=True, methods=["get"], url_path="members")
    def members(self, request, pk=None):
        business = self._get_business(pk)
        _require_business_access(request.user, business)

        qs = (
            BusinessMember.objects.filter(business=business)
            .select_related("user")
            .order_by("id")
        )

        return Response(
            BusinessMemberSerializer(qs, many=True).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="invite-employee")
    def invite_employee(self, request, pk=None):
        business = self._get_business(pk)
        _require_team_manage_access(request.user, business)

        ser = EmployeeInviteCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        try:
            res = invite_employee(
                business=business,
                invited_by=request.user,
                email=ser.validated_data["email"],
                seat_role=ser.validated_data["role"],
                permissions=ser.validated_data.get("permissions") or None,
            )
        except (RuntimeError, OSError, smtplib.SMTPException, BadHeaderError):
            return Response(
                {"detail": "SyncWorks email delivery is unavailable. No invitation was sent; please retry later or contact support."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {**EmployeeInviteResponseSerializer(res.invite).data, "email_sent": True},
            status=status.HTTP_201_CREATED,
        )


class BusinessMemberViewSet(viewsets.ModelViewSet):
    """
    Routes:
      PATCH /business-members/{id}/
      POST  /business-members/{id}/terminate/
    """

    serializer_class = BusinessMemberSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = BusinessMember.objects.select_related("user", "business")
        if _is_platform_admin(user):
            return qs.order_by("-created_at")

        # A user may view their own membership; team managers can also
        # review records for businesses they are explicitly permitted to manage.
        owner_ids = Business.objects.filter(owner=user).values_list("id", flat=True)
        manager_ids = BusinessMember.objects.filter(
            user=user, is_active=True, can_manage_team=True
        ).values_list("business_id", flat=True)
        return qs.filter(
            Q(user=user) | Q(business_id__in=owner_ids) | Q(business_id__in=manager_ids)
        ).distinct().order_by("-created_at")

    @action(detail=True, methods=['get', 'patch'], url_path='territory')
    @transaction.atomic
    def territory(self, request, pk=None):
        business = self.get_object()
        # Actual owner only, not broad platform admin or a manager permission.
        if business.owner_id != request.user.pk:
            raise PermissionDenied('Only the business owner can edit explicit ZIP territory.')
        if request.method == 'PATCH':
            business = Business.objects.select_for_update().get(pk=business.pk)
            if business.owner_id != request.user.pk:
                raise PermissionDenied('Only the business owner can edit explicit ZIP territory.')
            if not isinstance(request.data, dict) or set(request.data) != {'zip_codes'}:
                raise ValidationError({'zip_codes': 'Provide only the explicit ZIP list.'})
            try:
                codes = validated_zip_codes(request.data['zip_codes'])
            except ValueError as exc:
                raise ValidationError({'zip_codes': str(exc)})
            prior = explicit_zip_codes(business)
            replacement = replace_explicit_territory(business.service_areas, codes)
            if replacement != business.service_areas:
                business.service_areas = replacement
                business.save(update_fields=['service_areas'])
                AuditLog.objects.create(actor=request.user, action='BUSINESS_EXPLICIT_ZIP_TERRITORY_UPDATED', metadata={'business_id': business.pk, 'prior_mode': 'LEGACY' if prior is None else 'EXPLICIT_ZIP', 'zip_count': len(codes)})
        codes = explicit_zip_codes(business)
        return Response({'business_id': business.pk, 'mode': 'LEGACY' if codes is None else 'EXPLICIT_ZIP', 'zip_codes': codes or [], 'can_edit': True, 'base_zip': business.base_zip, 'service_radius_miles': business.service_radius_miles, 'coverage_availability_verified': False})

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request):
        # No user-supplied ID: always resolve using the authenticated account.
        memberships = BusinessMember.objects.filter(
            user=request.user, is_active=True
        ).select_related("user", "business").order_by("business_id")
        raw_business = request.headers.get("X-Business-Id") or request.query_params.get("business_id")
        if raw_business:
            memberships = memberships.filter(business_id=raw_business)
        return Response(self.get_serializer(memberships, many=True).data)

    # Permission updates must go through our business-scoped PATCH policy.
    # ModelViewSet's default PUT/POST/DELETE handlers bypassed it.
    def update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.partial_update(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        return Response({"detail": "Invite employees through the business invite workflow."}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def destroy(self, request, *args, **kwargs):
        return Response({"detail": "Deactivate a membership instead of deleting it."}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def partial_update(self, request, *args, **kwargs):
        member = self.get_object()
        _require_team_manage_access(request.user, member.business)

        allowed = {
            "role",
            "is_active",
            "can_view_invoices",
            "can_send_quotes",
            "can_assign_tickets",
            "can_manage_team",
            "can_post_internal_messages",
            "can_manage_schedule",
            "can_close_tickets",
            "can_manage_invoices",
            "can_manage_settings",
            "can_view_financials",
            "can_create_tickets",
            "can_manage_categories",
            "can_manage_properties",
            "can_manage_connections",
        }

        payload = {k: v for k, v in request.data.items() if k in allowed}

        # Owner role belongs only to the actual owner, never to a promoted member.
        if payload.get("role") == "OWNER" and member.user_id != member.business.owner_id:
            raise PermissionDenied("Only the business owner may have owner access.")
        # Do not let an employee change another owner's permissions.
        if getattr(member.business, "owner_id", None) == member.user_id and not _is_platform_admin(request.user):
            raise PermissionDenied("The business owner's access cannot be changed here.")

        # Never permit role/permission escalation through a form just because
        # a user happens to hold an elevated job title.
        for k, v in payload.items():
            setattr(member, k, v)

        if (
            payload.get("is_active") is False
            and getattr(member, "terminated_at", None) is None
        ):
            terminate_member(member=member, terminated_by=request.user)

        member.save()

        return Response(self.get_serializer(member).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="terminate")
    def terminate(self, request, pk=None):
        member = self.get_object()
        _require_team_manage_access(request.user, member.business)

        terminate_member(member=member, terminated_by=request.user)

        return Response(self.get_serializer(member).data, status=status.HTTP_200_OK)


class EmployeeInviteAcceptViewSet(viewsets.ViewSet):
    """
    Route:
      POST /auth/employee-invites/accept/
    """

    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=["post"], url_path="accept")
    def accept(self, request):
        ser = EmployeeInviteAcceptSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        try:
            out = accept_employee_invite(
                code=ser.validated_data["code"],
                accepting_user=request.user,
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        except InviteCode.DoesNotExist as exc:
            raise ValidationError({"detail": "This invitation link is invalid or no longer available."}) from exc

        return Response(out, status=status.HTTP_200_OK)