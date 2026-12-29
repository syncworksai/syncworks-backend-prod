# backend/user_accounts/permissions.py
from __future__ import annotations

from django.db.models import Q
from rest_framework.permissions import BasePermission

from user_accounts.models import Business, BusinessMember, Ticket


# ----------------------------
# Shared helpers
# ----------------------------

def _is_platform_admin(user) -> bool:
    return bool(getattr(user, "is_superuser", False) or getattr(user, "is_platform_admin", False))


def _role_is(user, *roles: str) -> bool:
    r = (getattr(user, "role", "") or "").upper()
    return r in {x.upper() for x in roles}


def _get_active_business_id(request, view=None) -> int | None:
    """
    Multi-tenant "active business" detector.
    Tries (in order):
      1) X-Business-Id header
      2) ?business_id= query param
      3) view.kwargs['business_pk'/'business_id'/'pk'] (fallback)
    """
    # Header
    bid = request.headers.get("X-Business-Id") or request.META.get("HTTP_X_BUSINESS_ID")
    if bid:
        try:
            return int(bid)
        except Exception:
            return None

    # Query param
    bid = request.query_params.get("business_id") or request.query_params.get("business")
    if bid:
        try:
            return int(bid)
        except Exception:
            return None

    # View kwargs (best-effort)
    if view is not None:
        kwargs = getattr(view, "kwargs", {}) or {}
        for k in ("business_id", "business_pk", "pk"):
            if k in kwargs:
                try:
                    return int(kwargs[k])
                except Exception:
                    continue

    return None


def _get_membership(user, business_id: int) -> BusinessMember | None:
    return (
        BusinessMember.objects.filter(user_id=user.id, business_id=business_id, is_active=True)
        .select_related("business")
        .first()
    )


def _user_can_manage_team(member: BusinessMember | None, user, business: Business | None) -> bool:
    """
    Best-effort: supports multiple schemas.
    Allows:
      - Platform admin
      - Business.owner_id == user.id
      - BusinessMember.is_owner True
      - BusinessMember.can_manage_team True (if field exists)
      - BusinessMember.role in common elevated roles (if field exists)
    """
    if _is_platform_admin(user):
        return True

    if business and getattr(business, "owner_id", None) == getattr(user, "id", None):
        return True

    if not member:
        return False

    # Do not trust a stored OWNER role as a permission bypass: the
    # authoritative owner is Business.owner_id, checked above.
    # Common boolean flag
    if getattr(member, "can_manage_team", False):
        return True

    # Role labels determine default presets when assigned; they do not
    # override explicit permissions subsequently revoked by the owner.
    return False


# ----------------------------
# Marker permission: No business header required
# (Used by tenant portal / public-ish authed endpoints)
# ----------------------------

class NoBusinessHeaderRequired(BasePermission):
    """
    Marker permission used by views that should NOT require X-Business-Id.
    Keep permissive here; views should still require IsAuthenticated.
    """
    def has_permission(self, request, view) -> bool:
        return True


# ----------------------------
# Restored permissions used by team.py
# ----------------------------

class IsBusinessMember(BasePermission):
    """
    Used by team endpoints.
    Requires:
      - platform admin OR
      - SBO owner of active business OR
      - active BusinessMember in active business
    """
    message = "You are not a member of this business."

    def has_permission(self, request, view):
        u = request.user
        if not u or not u.is_authenticated:
            return False

        if _is_platform_admin(u):
            return True

        business_id = _get_active_business_id(request, view=view)
        if not business_id:
            # If no business context, deny (prevents leakage)
            return False

        # SBO owner qualifies
        if _role_is(u, "SBO"):
            return Business.objects.filter(id=business_id, owner_id=u.id, is_active=True).exists()

        # EMPLOYEE must be a member
        return BusinessMember.objects.filter(user_id=u.id, business_id=business_id, is_active=True).exists()


class CanManageTeam(BasePermission):
    """
    Used by team endpoints.
    Requires:
      - platform admin OR
      - SBO owner of active business OR
      - BusinessMember with team management privileges (see helper)
    """
    message = "You do not have permission to manage this team."

    def has_permission(self, request, view):
        u = request.user
        if not u or not u.is_authenticated:
            return False

        if _is_platform_admin(u):
            return True

        business_id = _get_active_business_id(request, view=view)
        if not business_id:
            return False

        business = Business.objects.filter(id=business_id, is_active=True).first()

        # SBO owner qualifies
        if business and getattr(business, "owner_id", None) == u.id:
            return True

        member = _get_membership(u, business_id)
        return _user_can_manage_team(member, u, business)


# ----------------------------
# Ticket isolation permissions (keep this!)
# ----------------------------

class TicketParticipantRequired(BasePermission):
    """Private related records require actual participation, not marketplace eligibility."""
    message = "You do not have access to this ticket."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        # Detail access is checked against the related object's actual ticket,
        # never against a caller-supplied ticket identifier or object primary key.
        if getattr(view, "detail", False):
            return True
        action = getattr(view, "action", None)
        tid = request.data.get("ticket") if action == "create" else request.query_params.get("ticket")
        if not tid:
            return False
        try:
            ticket = Ticket.objects.select_related("assigned_business").get(pk=int(tid))
        except (TypeError, ValueError, Ticket.DoesNotExist):
            return False
        return self._user_can_access_ticket(user, ticket)

    def has_object_permission(self, request, view, obj):
        user = request.user
        ticket = obj if isinstance(obj, Ticket) else getattr(obj, "ticket", None)
        if ticket is None or not self._user_can_access_ticket(user, ticket):
            return False
        # Related objects cannot be moved to a different ticket through update.
        if request.method in ("PUT", "PATCH") and "ticket" in request.data:
            try:
                if int(request.data["ticket"]) != ticket.pk:
                    return False
            except (ValueError, TypeError):
                return False
        return True

    @staticmethod
    def _user_can_access_ticket(user, ticket: Ticket) -> bool:
        if not user or not user.is_authenticated:
            return False
        if _is_platform_admin(user):
            return True
        if ticket.customer_id == user.id and ticket.customer_visible:
            return True
        # A hidden internal ticket is not accessible merely because a user's
        # ID matches the placeholder customer. Legitimate assigned business
        # participation is evaluated below, independently of customer access.
        if not ticket.assigned_business_id:
            return False
        business = ticket.assigned_business
        if not business or not business.is_active:
            return False
        if business.owner_id == user.id:
            return True
        return BusinessMember.objects.filter(
            user_id=user.id, business_id=business.id, is_active=True,
        ).filter(
            Q(can_assign_tickets=True) | Q(can_manage_schedule=True) | Q(can_close_tickets=True) | Q(user_id=ticket.assigned_member_id)
        ).exists()


# ----------------------------
# ✅ God Mode permission (needed for platform metrics + console)
# ----------------------------

class IsGodMode(BasePermission):
    """
    God Mode = email allowlist (settings.GOD_MODE_EMAIL_ALLOWLIST).
    Canonical truth lives in user_accounts.services.god_mode.is_god_mode()
    """
    message = "Not allowed."

    def has_permission(self, request, view):
        from user_accounts.services.god_mode import is_god_mode  # local import avoids circulars
        return is_god_mode(getattr(request, "user", None))