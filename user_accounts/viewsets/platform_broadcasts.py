from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.db.models import Count, Exists, OuterRef, Q
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser

from user_accounts.models import (
    AuditLog, Business, CommunicationPreference, Notification, PlatformNewsItem,
)
from user_accounts.permissions import IsGodMode
from user_accounts.models.user_classification import PlatformUserClassification, PlatformBusinessOutreachClassification
from user_accounts.services.business_verification import effective_review_status
from user_accounts.serializers.notifications import PlatformNewsItemSerializer

User = get_user_model()
PREVIEW_SALT = "syncworks-founder-outreach-v1"
PREVIEW_MAX_AGE_SECONDS = 300
AUDIT_ACTION = "FOUNDER_INBOX_BROADCAST"
PAGE_SIZE = 50
MAX_TARGETS = 10000


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _personal_optout(user_id):
    return CommunicationPreference.objects.filter(
        user_id=user_id, scope=CommunicationPreference.Scope.PERSONAL,
        business__isnull=True, internal_inbox_enabled=False,
    )


def _users():
    return User.objects.select_related("platform_classification").annotate(
        inbox_disabled=Exists(_personal_optout(OuterRef("pk"))),
        owned_count=Count("owned_businesses", distinct=True),
        member_count=Count("business_memberships", filter=Q(business_memberships__is_active=True, business_memberships__business__is_active=True), distinct=True),
    )


def _businesses():
    return Business.objects.select_related("owner", "owner__platform_classification", "outreach_classification", "verification", "billing_profile").annotate(
        owner_inbox_disabled=Exists(_personal_optout(OuterRef("owner_id"))),
        business_inbox_disabled=Exists(CommunicationPreference.objects.filter(
            user_id=OuterRef("owner_id"), business_id=OuterRef("pk"),
            scope=CommunicationPreference.Scope.BUSINESS, internal_inbox_enabled=False,
        )),
        member_count=Count("members", filter=Q(members__is_active=True, members__user__is_active=True), distinct=True),
        customer_count=Count("business_customers", filter=Q(business_customers__exclude_from_kpis=False), distinct=True),
    )


def _classification(row, business=False):
    record = getattr(row, "outreach_classification" if business else "platform_classification", None)
    return {
        "classification": record.kind if record else "UNCLASSIFIED",
        "classification_revision": record.classified_at.isoformat() if record and record.classified_at else None,
        "classification_reviewed": bool(record and record.classified_by_id and record.classified_at and record.note.strip()),
    }


def _classified_for_outreach(row, business=False):
    review = _classification(row, business)
    return review["classification_reviewed"] and review["classification"] in (
        ("REAL_BUSINESS", "PILOT") if business else ("REAL_USER", "BETA_TESTER")
    )


def _user_reason(user):
    if not user.is_active:
        return "Inactive account"
    if user.is_test_account:
        return "Test account"
    if not user.email_verified:
        return "Account email not verified"
    if user.inbox_disabled:
        return "Internal inbox disabled"
    if not _classified_for_outreach(user):
        return "Account not reviewed for operational outreach"
    return ""


def _business_reason(business):
    if not business.is_active:
        return "Inactive business"
    if business.is_demo:
        return "Demo workspace"
    if not business.owner.is_active:
        return "Inactive owner"
    if business.owner.is_test_account:
        return "Test owner"
    if not business.owner.email_verified:
        return "Owner account email not verified"
    if business.owner_inbox_disabled or business.business_inbox_disabled:
        return "Owner internal inbox disabled"
    if not _classified_for_outreach(business.owner):
        return "Owner not reviewed for operational outreach"
    if not _classified_for_outreach(business, True):
        return "Business not reviewed for operational outreach"
    return ""


def _user_row(user):
    reason = _user_reason(user)
    return {
        **_classification(user),
        "id": user.pk, "name": user.get_full_name() or user.email or user.username,
        "email": user.email, "role": user.role, "active": user.is_active,
        "email_verified": user.email_verified, "test_account": user.is_test_account,
        "is_platform_admin": user.is_platform_admin, "is_staff": user.is_staff, "is_superuser": user.is_superuser,
        "date_joined": user.date_joined, "last_login": user.last_login,
        "owned_businesses_count": user.owned_count, "active_memberships_count": user.member_count,
        "eligible": not reason, "exclusion_reason": reason,
    }


def _business_row(business):
    reason = _business_reason(business)
    verification = getattr(business, "verification", None)
    billing = getattr(business, "billing_profile", None)
    return {
        **_classification(business, True),
        "id": business.pk, "name": business.name, "active": business.is_active,
        "demo": business.is_demo, "business_email": business.business_email,
        "owner_id": business.owner_id, "owner_email": business.owner.email,
        "owner_email_verified": business.owner.email_verified,
        "business_email_verified": bool(verification and verification.email_verified),
        "verification_status": effective_review_status(business, verification),
        "recorded_verification_status": verification.status if verification else "UNVERIFIED",
        "business_email_review_method": "MANUAL_REVIEW" if verification and verification.email_verified else "NOT_REVIEWED",
        "active_members_count": business.member_count, "customer_records_count": business.customer_count,
        "marketplace_opt_in": business.accepts_marketplace_tickets,
        "billing_profile": None if not billing else {"stripe_setup_complete": billing.stripe_setup_complete,
            "is_locked": billing.is_locked, "lock_reason": billing.lock_reason, "next_due_date": billing.next_due_date,
            "grace_until": billing.grace_until, "subscription_status": billing.subscription_status},
        "eligible": not reason, "exclusion_reason": reason,
    }


class PlatformBroadcastAudienceAPIView(APIView):
    """Founder-only directory of registered people and businesses, not their private records."""
    permission_classes = [IsAuthenticated, IsGodMode]

    def get(self, request):
        audience = request.query_params.get("audience", "")
        if audience not in ("USERS", "BUSINESSES"):
            raise ValidationError({"detail": "Choose USERS or BUSINESSES."})
        query = str(request.query_params.get("q", "")).strip()[:120]
        try:
            page = int(request.query_params.get("page", 1))
        except (TypeError, ValueError):
            raise ValidationError({"detail": "Invalid directory page."})
        if page < 1 or page > 1000000:
            raise ValidationError({"detail": "Invalid directory page."})
        qs = _users() if audience == "USERS" else _businesses()
        total = qs.count()
        if query:
            if audience == "USERS":
                qs = qs.filter(Q(email__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(username__icontains=query))
            else:
                qs = qs.filter(Q(name__icontains=query) | Q(business_email__icontains=query) | Q(owner__email__icontains=query))
        count = qs.count()
        start = (page - 1) * PAGE_SIZE
        serializer = _user_row if audience == "USERS" else _business_row
        rows = [serializer(row) for row in qs.order_by("pk")[start:start + PAGE_SIZE]]
        return Response({"audience": audience, "total": total, "count": count, "page": page,
                         "next_page": page + 1 if start + PAGE_SIZE < count else None, "results": rows})


class PlatformOutreachClassificationAPIView(APIView):
    permission_classes = [IsAuthenticated, IsGodMode]

    def post(self, request, audience, target_id):
        if audience not in ("USERS", "BUSINESSES") or not isinstance(request.data, Mapping):
            raise ValidationError({"detail": "Choose a single registered user or business."})
        business = audience == "BUSINESSES"
        model = PlatformBusinessOutreachClassification if business else PlatformUserClassification
        kind = request.data.get("classification")
        note = request.data.get("note")
        expected = request.data.get("expected_revision")
        expected_kind = request.data.get("expected_classification")
        if kind not in model.Kind.values or expected_kind not in model.Kind.values or not isinstance(note, str) or not 15 <= len(note.strip()) <= 1000 or "expected_revision" not in request.data:
            raise ValidationError({"detail": "Choose a classification and provide specific review evidence (15–1000 characters)."})
        if request.data.get("confirm") is not True:
            raise ValidationError({"detail": "Explicitly confirm this classification."})
        with transaction.atomic():
            actor = User.objects.select_for_update().get(pk=request.user.pk)
            from user_accounts.services.god_mode import is_god_mode
            if not is_god_mode(actor):
                return Response({"detail": "Not allowed."}, status=403)
            target = get_object_or_404((Business if business else User).objects.select_for_update(), pk=target_id)
            before = _classification(target, business)
            if expected != before["classification_revision"] or expected_kind != before["classification"]:
                return Response({"detail": "Classification changed. Refresh and review again."}, status=409)
            key = "business" if business else "user"
            record, _ = model.objects.get_or_create(**{key: target})
            record.kind = kind
            record.note = note.strip()
            record.classified_by = actor
            record.classified_at = timezone.now()
            record.save(update_fields=["kind", "note", "classified_by", "classified_at"] + ([] if business else ["updated_at"]))
            AuditLog.objects.create(actor=actor, action="FOUNDER_OUTREACH_CLASSIFICATION", metadata={
                "audience": audience, "target_id": target.pk, "previous": before["classification"],
                "classification": kind, "evidence": note.strip(),
            })
            return Response({"classification": kind, "classification_revision": record.classified_at.isoformat(), "classification_reviewed": True})


def _request_content(data):
    audience = data.get("audience")
    selection = data.get("selection")
    ids = data.get("ids")
    if audience not in ("USERS", "BUSINESSES") or selection not in ("ALL", "SELECTED"):
        raise ValidationError({"detail": "Explicit audience and selection are required."})
    if data.get("purpose") != "OPERATIONAL":
        raise ValidationError({"detail": "Operational notices only. Marketing outreach is not enabled."})
    if not isinstance(ids, list) or len(ids) > 1000 or any(type(value) is not int or value < 1 for value in ids):
        raise ValidationError({"detail": "Invalid target IDs."})
    ids = sorted(set(ids))
    if (selection == "ALL" and ids) or (selection == "SELECTED" and not ids):
        raise ValidationError({"detail": "Choose specific IDs or explicitly select all, not both."})
    title, body = data.get("title"), data.get("body")
    if not isinstance(title, str) or not isinstance(body, str):
        raise ValidationError({"detail": "A title and message are required."})
    title, body = title.strip(), body.strip()
    if not title or len(title) > 180 or not body or len(body) > 5000:
        raise ValidationError({"detail": "Title must be 1–180 characters; message 1–5000."})
    return {"audience": audience, "selection": selection, "ids": ids, "title": title, "body": body, "purpose": "OPERATIONAL"}


def _resolve(content):
    users = content["audience"] == "USERS"
    qs = _users() if users else _businesses()
    ids = content["ids"]
    if content["selection"] == "SELECTED":
        qs = qs.filter(pk__in=ids)
    total = qs.count()
    if content["selection"] == "SELECTED" and total != len(ids):
        raise ValidationError({"detail": "One or more selected targets no longer exist."})
    if total > MAX_TARGETS:
        raise ValidationError({"detail": "Too many targets for one reviewed send. Choose smaller groups."})
    recipients, target_ids, eligible_targets, excluded = {}, [], [], []
    for row in qs.order_by("pk"):
        target_ids.append(row.pk)
        reason = _user_reason(row) if users else _business_reason(row)
        if reason:
            excluded.append({"id": row.pk, "reason": reason})
        else:
            eligible_targets.append(row.pk)
            user = row if users else row.owner
            recipients[user.pk] = {"id": user.pk, "email": user.email}
    # A changed recipient or changed business eligibility forces a new preview.
    fingerprint = _digest([target_ids, eligible_targets, [recipients[key] for key in sorted(recipients)]])
    return {
        "target_count": total, "recipient_count": len(recipients),
        "excluded_count": len(excluded), "duplicate_owner_count": len(eligible_targets) - len(recipients),
        "excluded_sample": excluded[:20], "recipient_sample": [recipients[key] for key in sorted(recipients)[:20]],
        "recipient_ids": sorted(recipients), "fingerprint": fingerprint,
    }


def _preview_receipt(result):
    return {key: value for key, value in result.items() if key not in ("recipient_ids", "fingerprint")}


class PlatformBroadcastAPIView(APIView):
    """Internal inbox notices only. No default scope, email, SMS, or automatic send."""
    permission_classes = [IsAuthenticated, IsGodMode]

    def post(self, request):
        if not isinstance(request.data, Mapping):
            raise ValidationError({"detail": "Expected a message object."})
        operation = request.data.get("operation")
        if operation not in ("PREVIEW", "SEND"):
            raise ValidationError({"detail": "Preview recipients before explicitly confirming a send."})
        content = _request_content(request.data)
        content_hash = _digest(content)
        if operation == "PREVIEW":
            result = _resolve(content)
            receipt = _preview_receipt(result)
            token = signing.dumps({
                "actor": request.user.pk, "content": content_hash,
                "fingerprint": result["fingerprint"], "campaign": uuid.uuid4().hex,
            }, salt=PREVIEW_SALT)
            return Response({**receipt, "preview_token": token, "expires_in": PREVIEW_MAX_AGE_SECONDS,
                             "channel": "INTERNAL_INBOX", "sent": False})
        if request.data.get("confirm") is not True:
            raise ValidationError({"detail": "Explicit confirmation is required."})
        token = request.data.get("preview_token")
        if not isinstance(token, str) or len(token) > 4096:
            raise ValidationError({"detail": "A current recipient preview is required."})
        try:
            signed = signing.loads(token, salt=PREVIEW_SALT, max_age=PREVIEW_MAX_AGE_SECONDS)
        except signing.BadSignature:
            raise ValidationError({"detail": "Preview expired or invalid. Review the audience again."})
        if signed.get("actor") != request.user.pk or signed.get("content") != content_hash:
            raise ValidationError({"detail": "Message or audience changed. Review it again."})
        campaign = signed.get("campaign")
        with transaction.atomic():
            # Serialize founder sends and prevent retrying a consumed preview.
            actor = User.objects.select_for_update().get(pk=request.user.pk)
            from user_accounts.services.god_mode import is_god_mode
            if not is_god_mode(actor):
                return Response({"detail": "Not allowed."}, status=status.HTTP_403_FORBIDDEN)
            existing = AuditLog.objects.filter(actor=actor, action=AUDIT_ACTION, metadata__campaign_id=campaign).first()
            if existing:
                return Response({"sent": True, "already_sent": True, "recipients": existing.metadata["recipient_count"], "campaign_id": campaign})
            result = _resolve(content)
            if signed.get("fingerprint") != result["fingerprint"]:
                return Response({"detail": "Recipients or preferences changed. Preview again."}, status=status.HTTP_409_CONFLICT)
            if not result["recipient_ids"]:
                raise ValidationError({"detail": "There are no eligible recipients."})
            Notification.objects.bulk_create([
                Notification(recipient_id=uid, actor=actor, type=Notification.TYPE_BROADCAST,
                             title=content["title"], body=content["body"],
                             data={"campaign_id": campaign, "audience": content["audience"], "channel": "INTERNAL_INBOX"})
                for uid in result["recipient_ids"]
            ], batch_size=500)
            AuditLog.objects.create(actor=actor, action=AUDIT_ACTION, metadata={
                "campaign_id": campaign, "content_digest": content_hash,
                "audience": content["audience"], "selection": content["selection"], "selected_ids": content["ids"],
                "recipient_count": result["recipient_count"], "target_count": result["target_count"],
                "excluded_count": result["excluded_count"], "recipient_fingerprint": result["fingerprint"],
                "channel": "INTERNAL_INBOX", "purpose": content["purpose"],
            })
        return Response({"sent": True, "already_sent": False, "recipients": result["recipient_count"],
                         "campaign_id": campaign}, status=status.HTTP_201_CREATED)


class PlatformNewsReelAdminViewSet(ModelViewSet):
    """
    God Mode CRUD for the news reel.
    /api/v1/platform/news-reel/
    Supports multipart file upload: image=<file>
    """
    serializer_class = PlatformNewsItemSerializer
    permission_classes = [IsAuthenticated, IsGodMode]
    queryset = PlatformNewsItem.objects.all().order_by("-created_at")

    # ✅ This is what makes file upload work
    parser_classes = [MultiPartParser, FormParser, JSONParser]
