from __future__ import annotations

from django.conf import settings
from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import Business, BusinessMember, AuditLog
from user_accounts.models.platform_billing import PlatformBillingProfile
from user_accounts.models.user_classification import PlatformBusinessOutreachClassification
from user_accounts.models.promo import PromoCode, PromoRedemption
from user_accounts.models.user_billing import UserBillingProfile
from user_accounts.serializers.business import BusinessSerializer


def _legacy_promo_code() -> str:
    return str(getattr(settings, "SW_PROMO_UPGRADE_CODE", "SWFF26") or "SWFF26").strip()


def _apply_user_private_access_to_business(user, business: Business) -> None:
    """Inherit only an active unlimited pre-business grant onto a new owned business.
    Existing exemptions on any business are never revoked by this check.
    A capped code always requires a separate explicit owner redemption.
    """
    if business.owner_id != user.id or str(getattr(settings,"SW_PROMO_UPGRADE_ENABLED",True)).lower() not in ("1","true","yes","y","on"):
        return
    prof=UserBillingProfile.objects.filter(user=user,beta_access_granted=True).first()
    code=str(getattr(prof,"beta_access_code","") or "").strip() if prof else ""
    if not prof or not code:
        return
    matches=list(PromoCode.objects.select_for_update().filter(code__iexact=code)[:2])
    if len(matches)>1:
        return
    promo=matches[0] if matches else None
    if promo:
        if not promo.is_valid_now() or promo.max_redemptions is not None:
            return
        # An old user-level grant cannot acquire broader terms merely because
        # someone changed the promo record after the original grant.
        billing_exempt=bool(prof.beta_billing_exempt and promo.billing_exempt)
        subscriptions_waived=bool(prof.beta_subscriptions_waived and promo.waive_subscriptions)
        if PromoRedemption.objects.filter(promo=promo,business=business).exists():
            return
    else:
        if code!=_legacy_promo_code():
            return
        # The documented legacy fallback waives base subscriptions only.
        billing_exempt=False
        subscriptions_waived=bool(prof.beta_subscriptions_waived)

    changed=[]
    if billing_exempt and not business.billing_exempt:
        business.billing_exempt=True
        business.billing_exempt_reason="Private access code"
        business.billing_exempt_until=None
        changed.extend(["billing_exempt","billing_exempt_reason","billing_exempt_until"])
    if subscriptions_waived and not business.subscriptions_exempt:
        business.subscriptions_exempt=True
        business.subscriptions_exempt_reason="Private access code"
        business.subscriptions_exempt_until=None
        changed.extend(["subscriptions_exempt","subscriptions_exempt_reason","subscriptions_exempt_until"])
    if changed:
        business.save(update_fields=changed)
    if promo:
        PromoRedemption.objects.create(promo=promo,user=user,business=business)
        promo.redemption_count=(promo.redemption_count or 0)+1
        promo.save(update_fields=["redemption_count"])


class MeBusinessesViewSet(viewsets.ViewSet):
    """
    GET /api/v1/me/businesses/
    Returns businesses the current user belongs to (via BusinessMember).

    POST /api/v1/me/businesses/create/
    Creates a new Business owned by the current user and an OWNER BusinessMember.
    Does NOT require existing X-Business-Id context.
    """

    permission_classes = [IsAuthenticated]

    def _format_membership(self, request, m: BusinessMember) -> dict:
        b = getattr(m, "business", None)
        if not b:
            return {}

        business_data = BusinessSerializer(b, context={"request": request}).data

        return {
            "business_id": b.id,
            "business_name": getattr(b, "name", f"Business {b.id}"),
            "role": getattr(m, "role", "") or "",
            "is_owner": bool(getattr(m, "is_owner", False)),
            "workspace_hidden": bool(m.workspace_hidden and b.owner_id == request.user.id),
            "can_assign_tickets": bool(getattr(m, "can_assign_tickets", False)),
            "can_close_tickets": bool(getattr(m, "can_close_tickets", False)),
            "can_manage_billing": bool(getattr(m, "can_manage_billing", False)),
            "can_manage_team": bool(getattr(m, "can_manage_team", False)),
            "business": business_data,
        }

    def list(self, request):
        user = request.user

        memberships = (
            BusinessMember.objects.filter(user=user, is_active=True)
            .select_related("business")
            .order_by("-created_at")
        )

        out: list[dict] = []
        for m in memberships:
            row = self._format_membership(request, m)
            if row:
                out.append(row)

        return Response(out)


    def _hide_target(self, user, pk, lock=False):
        if not str(pk or "").isdigit():
            return None
        businesses=Business.objects.select_for_update() if lock else Business.objects
        business=businesses.filter(pk=pk,owner=user).first()
        if not business:
            return None
        memberships=BusinessMember.objects.select_for_update() if lock else BusinessMember.objects
        member=memberships.filter(business=business,user=user,is_active=True).first()
        return (business,member) if member else None

    def _hide_review(self, business, member):
        classification=PlatformBusinessOutreachClassification.objects.filter(business=business).values_list("kind",flat=True).first() or "UNCLASSIFIED"
        blockers=[]
        if classification not in ("TEST","DEMO","UNCLASSIFIED") and not business.is_demo:
            blockers.append("This workspace is not classified as a test or demo.")
        if business.accepts_marketplace_tickets:
            blockers.append("Marketplace requests are enabled. Hiding does not stop them.")
        billing=PlatformBillingProfile.objects.filter(business=business).first()
        if business.stripe_connect_account_id or (billing and (billing.stripe_customer_id or billing.stripe_default_payment_method_id or billing.stripe_subscription_id or billing.stripe_setup_complete or billing.subscription_status)):
            blockers.append("Billing or payment setup requires review.")
        members=BusinessMember.objects.filter(business=business).exclude(pk=member.pk).count()
        if members:
            blockers.append("Other team membership records are linked.")
        # Conservative inventory: do not assume any other FK is safe to ignore.
        # Metadata explicitly handled above is preserved, not deleted.
        accepted_metadata={"user_accounts.businessmember","user_accounts.platformbillingprofile","user_accounts.platformbusinessoutreachclassification"}
        linked=0
        for relation in Business._meta.get_fields():
            if not relation.auto_created or not relation.is_relation or not (relation.one_to_many or relation.one_to_one):
                continue
            model=relation.related_model
            if model._meta.label_lower in accepted_metadata:
                continue
            linked+=model._base_manager.filter(**{relation.field.name:business}).count()
        if linked:
            blockers.append("Linked records require support review before hiding.")
        return {"business_id":business.pk,"name":business.name,"hidden":member.workspace_hidden,
                "eligible":not blockers,"blockers":blockers,"other_members":members,"linked_records":linked,
                "service_categories":business.services_offered.count(),"test_classification":classification,
                "notice":"Hiding only changes your workspace list. It does not close the business, cancel billing, stop Marketplace requests or erase records."}

    @action(detail=True,methods=["get","post"],url_path="workspace-visibility")
    @transaction.atomic
    def workspace_visibility(self,request,pk=None):
        target=self._hide_target(request.user,pk,lock=request.method=="POST")
        if not target:
            return Response({"detail":"Owned workspace not found."},status=status.HTTP_404_NOT_FOUND)
        business,member=target
        if request.method=="GET":
            return Response(self._hide_review(business,member),headers={"Cache-Control":"private, no-store"})
        action=request.data.get("action")
        if action=="restore":
            if member.workspace_hidden:
                member.workspace_hidden=False
                member.save(update_fields=["workspace_hidden"])
                AuditLog.objects.create(actor=request.user,action="BUSINESS_WORKSPACE_RESTORED",metadata={"business_id":business.pk})
            return Response({"business_id":business.pk,"hidden":False})
        if action!="hide" or request.data.get("confirm_name")!=business.name or request.data.get("confirm_test_workspace") is not True:
            return Response({"detail":"Confirm the exact company name and that this is your test workspace."},status=status.HTTP_400_BAD_REQUEST)
        review=self._hide_review(business,member)
        if not review["eligible"]:
            return Response(review,status=status.HTTP_409_CONFLICT)
        if not member.workspace_hidden:
            member.workspace_hidden=True
            member.save(update_fields=["workspace_hidden"])
            AuditLog.objects.create(actor=request.user,action="BUSINESS_WORKSPACE_HIDDEN",metadata={"business_id":business.pk,"test_confirmed":True})
        return Response({"business_id":business.pk,"hidden":True})

    @action(detail=False, methods=["post"], url_path="create")
    @transaction.atomic
    def create_business(self, request):
        user = request.user
        data = request.data or {}

        name = (data.get("name") or "").strip()
        if not name:
            return Response({"detail": "name is required"}, status=status.HTTP_400_BAD_REQUEST)

        consent=data.get("accepts_marketplace_tickets",False)
        if not isinstance(consent,bool):
            return Response({"detail":"Choose yes or no for Marketplace requests."},status=status.HTTP_400_BAD_REQUEST)

        b = Business.objects.create(
            owner=user,
            name=name,
            business_email=(data.get("business_email") or "").strip(),
            owner_name=(data.get("owner_name") or "").strip(),
            phone=(data.get("phone") or "").strip(),
            base_zip=(data.get("base_zip") or "").strip(),
            service_radius_miles=int(data.get("service_radius_miles") or 25),
            accepts_marketplace_tickets=consent,
        )

        services = data.get("services_offered")
        if isinstance(services, list) and services:
            try:
                b.services_offered.set([int(x) for x in services if str(x).strip().isdigit()])
            except Exception:
                pass

        # ✅ Apply user-level private access to the newly-created business
        _apply_user_private_access_to_business(user, b)

        m, created = BusinessMember.objects.get_or_create(
            business=b,
            user=user,
            defaults={"role": BusinessMember.ROLE_OWNER, "is_active": True},
        )

        m.role = BusinessMember.ROLE_OWNER
        m.is_active = True
        if hasattr(m, "apply_role_defaults"):
            m.apply_role_defaults()
        m.save()

        if getattr(user, "role", "CUSTOMER") != "SBO":
            user.role = "SBO"
            user.save(update_fields=["role"])

        m = BusinessMember.objects.filter(id=m.id).select_related("business").first()

        payload = self._format_membership(request, m) if m else {}
        if not payload:
            return Response({"detail": "Failed to create business membership"}, status=500)

        return Response(payload, status=status.HTTP_201_CREATED)