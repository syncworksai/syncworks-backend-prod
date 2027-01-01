from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from math import radians, cos, sin, asin, sqrt
from typing import Optional
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from user_accounts.models import (
    AuditLog,
    Ticket,
    ServiceRequest,
    Business,
    BusinessMember,
    BusinessAccessControl,
    PlatformBillingProfile,
    TicketMessage,
    Notification,
    TicketViewEvent,
    FavoriteBusiness,
    TicketQuote,
    ServiceCategory,
)
from user_accounts.models.billing import Invoice

from user_accounts.services.notifications import notify
from user_accounts.services.zip_territory import explicit_zip_codes, conservative_saved_zip_match, territory_coverage, territory_mode, normalize_zip5


@dataclass
class _LatLon:
    lat: float
    lon: float


def _haversine_miles(a: _LatLon, b: _LatLon) -> float:
    R = 3958.8
    lat1, lon1, lat2, lon2 = map(radians, [a.lat, a.lon, b.lat, b.lon])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * R * asin(sqrt(h))


_postal_lookup_lock = Lock()
_postal_lookup = None

def _postal_directory():
    global _postal_lookup
    with _postal_lookup_lock:
        if _postal_lookup is None:
            import pgeocode
            _postal_lookup = pgeocode.Nominatim("us")
        return _postal_lookup

@lru_cache(maxsize=8192)
def _cached_zip_to_latlon(z: str) -> Optional[_LatLon]:
    row = _postal_directory().query_postal_code(z)
    lat = getattr(row, "latitude", None)
    lon = getattr(row, "longitude", None)
    if lat is None or lon is None or str(lat) == "nan" or str(lon) == "nan":
        return None
    return _LatLon(float(lat), float(lon))

def _zip_to_latlon(zip_code: str) -> Optional[_LatLon]:
    z = (zip_code or "").strip()
    if not z:
        return None
    try:
        return _cached_zip_to_latlon(z)
    except Exception:
        return None


def _zip_within_radius(zip_a: str, zip_b: str, radius_miles: int) -> bool:
    za = (zip_a or "").strip()
    zb = (zip_b or "").strip()
    if not za or not zb:
        return False

    if za.lower() == zb.lower():
        return True

    a = _zip_to_latlon(za)
    b = _zip_to_latlon(zb)
    if not a or not b:
        return False

    return _haversine_miles(a, b) <= float(radius_miles)


def _ticket_zip(ticket: Ticket) -> str:
    z = (getattr(ticket, "service_zip", "") or "").strip()
    if z:
        return z
    try:
        sr = ticket.service_request
        return (getattr(sr, "zip_code", "") or "").strip()
    except Exception:
        return ""


def _business_radius(business: Business) -> int:
    default = 25
    r = getattr(business, "service_radius_miles", None)
    try:
        r = int(r) if r is not None else default
    except Exception:
        r = default
    if r < 1:
        return 1
    if r > 200:
        return 200
    return r


def _norm_geo_text(value) -> str:
    return " ".join(str(value or "").strip().upper().replace(".", "").split())


def _ticket_intake(ticket: Ticket) -> dict:
    try:
        payload = getattr(ticket.service_request, "intake_payload", None)
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _ticket_project_scope(ticket: Ticket) -> str:
    payload = _ticket_intake(ticket)
    raw = (
        payload.get("project_scope")
        or payload.get("property_type")
        or payload.get("customer_type")
        or payload.get("job_type")
        or ""
    )
    text = _norm_geo_text(raw)
    if "COMMERCIAL" in text or "BUSINESS" in text:
        return "COMMERCIAL"
    if "RESIDENTIAL" in text or "HOME" in text:
        return "RESIDENTIAL"
    return ""


def _coerce_project_amount(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        cleaned = str(value).replace("$", "").replace(",", "").strip()
        return float(cleaned)
    except Exception:
        return None


def _ticket_project_amount(ticket: Ticket) -> float | None:
    payload = _ticket_intake(ticket)
    for key in (
        "estimated_budget",
        "budget",
        "project_value",
        "estimated_value",
        "estimated_cost",
        "amount",
    ):
        amount = _coerce_project_amount(payload.get(key))
        if amount is not None:
            return amount

    cents = getattr(ticket, "total_amount_cents", 0) or 0
    try:
        if int(cents) > 0:
            return int(cents) / 100.0
    except Exception:
        pass
    return None


def _zip_geo_parts(zip_code: str) -> dict[str, str]:
    z = (zip_code or "").strip()
    if not z:
        return {}

    try:
        import pgeocode  # type: ignore
        row = pgeocode.Nominatim("us").query_postal_code(z)
    except Exception:
        return {}

    def read(*names):
        for name in names:
            value = getattr(row, name, None)
            if value is not None and str(value).lower() != "nan":
                return _norm_geo_text(value)
        return ""

    return {
        "zip": _norm_geo_text(z[:5]),
        "city": read("place_name"),
        "county": read("county_name"),
        "state": read("state_code", "state_name"),
    }


def _service_area_rule_matches(ticket: Ticket, rule: dict, geo: dict[str, str]) -> bool:
    if not isinstance(rule, dict) or rule.get("active") is False:
        return False

    area_type = _norm_geo_text(rule.get("area_type") or "ZIP")
    values = {
        _norm_geo_text(value)
        for value in (rule.get("values") or [])
        if _norm_geo_text(value)
    }

    project_scope = _norm_geo_text(rule.get("project_scope") or "BOTH")
    if project_scope not in {"", "BOTH"}:
        ticket_scope = _ticket_project_scope(ticket)
        if not ticket_scope or ticket_scope != project_scope:
            return False

    minimum = _coerce_project_amount(rule.get("minimum_project_amount"))
    if minimum and minimum > 0:
        amount = _ticket_project_amount(ticket)
        if amount is None or amount < minimum:
            return False

    if area_type == "NATIONWIDE":
        return True
    if not values:
        return False
    if area_type == "ZIP":
        return geo.get("zip", "") in values
    if area_type == "CITY":
        city = geo.get("city", "")
        state = geo.get("state", "")
        return bool(city and state and f"{city}, {state}" in values)
    if area_type == "COUNTY":
        return geo.get("county", "") in values
    if area_type == "STATE":
        return geo.get("state", "") in values
    if area_type == "REGION":
        # Multi-state region selections represent states, not broad substring matches.
        return bool(geo.get("state") and geo["state"] in values)
    return False


def _expanded_service_area_match(ticket: Ticket, business: Business) -> bool:
    rules = getattr(business, "service_areas", None)
    if not isinstance(rules, list) or not rules:
        return False

    tzip = _ticket_zip(ticket)
    if not tzip:
        return False

    geo = _zip_geo_parts(tzip)
    if not geo:
        geo = {"zip": _norm_geo_text(tzip[:5]), "city": "", "county": "", "state": ""}

    return any(_service_area_rule_matches(ticket, rule, geo) for rule in rules)

def build_marketplace_match_explanation(ticket: Ticket, business: Business) -> dict:
    if not ticket or not business:
        return {}

    category_label = ""
    try:
        category_label = getattr(ticket.category, "name", "") or ""
    except Exception:
        category_label = ""

    base = {
        "matched": False,
        "match_type": "",
        "match_label": "",
        "coverage_name": "",
        "summary": "",
        "details": [],
        "category_label": category_label,
        "ticket_zip": _ticket_zip(ticket),
    }

    if not is_ticket_eligible_for_business(ticket, business):
        if territory_mode(business) != 'LEGACY' and business_routing_unlocked(business) and exact_business_leaf(business, ticket.category) and concierge_preference_supported(business, _ticket_intake(ticket).get('concierge_fulfillment_preference', '')) and (not ticket.is_marketplace or business.accepts_marketplace_tickets):
            coverage = territory_coverage(business, base['ticket_zip'])
            base.update({'coverage_mode': coverage['mode'], 'coverage_status': coverage['match_type']})
        return base

    if category_label:
        base["details"].append(f"Service category: {category_label}")

    tzip = _ticket_zip(ticket)
    if not tzip:
        return base

    base_zip = (getattr(business, "base_zip", "") or "").strip()
    strict = ticket.is_marketplace or bool(_ticket_intake(ticket).get("concierge_verified_leaf"))
    if territory_mode(business) != 'LEGACY':
        coverage = territory_coverage(business, tzip)
        match_type = coverage['match_type']
        label = {'EXPLICIT_ZIP': 'Explicit ZIP territory', 'PRIMARY_ZIP': 'Primary ZIP', 'LOCAL_RADIUS': 'Local centroid radius'}.get(match_type, '')
        if coverage['matched']:
            summary = f"Within owner radius by ZIP-centroid straight-line distance ({coverage['distance_miles']} miles)." if match_type == 'LOCAL_RADIUS' else f'Matched owner-declared ZIP {tzip[:5]}.'
            base.update({'matched': True, 'match_type': match_type, 'match_label': label, 'coverage_name': label, 'summary': summary, 'coverage_mode': coverage['mode'], 'coverage_status': match_type})
        return base
    if base_zip and (not strict or valid_marketplace_zip(base_zip)):
        if (base_zip[:5] == tzip[:5] if strict else base_zip.lower() == tzip.lower()):
            base.update(
                {
                    "matched": True,
                    "match_type": "PRIMARY_ZIP",
                    "match_label": "Primary ZIP",
                    "coverage_name": f"Primary ZIP {base_zip}",
                    "summary": f"Matched your primary ZIP {base_zip}.",
                }
            )
            return base

        radius = _business_radius(business)
        if _zip_within_radius(base_zip, tzip, radius):
            base.update(
                {
                    "matched": True,
                    "match_type": "LOCAL_RADIUS",
                    "match_label": "Local radius",
                    "coverage_name": f"{radius}-mile local coverage",
                    "summary": f"Within your {radius}-mile service radius from {base_zip}.",
                }
            )
            base["details"].append(f"Business coverage: {radius} miles from {base_zip}")
            return base

    rules = getattr(business, "service_areas", None)
    if not isinstance(rules, list) or not rules:
        return base

    geo = _zip_geo_parts(tzip)
    if not geo:
        geo = {
            "zip": _norm_geo_text(tzip[:5]),
            "city": "",
            "county": "",
            "state": "",
        }

    for rule in rules:
        if not _service_area_rule_matches(ticket, rule, geo):
            continue

        area_type = _norm_geo_text(rule.get("area_type") or "ZIP")
        coverage_name = str(rule.get("name") or "").strip()
        if not coverage_name:
            coverage_name = {
                "ZIP": "Specific ZIP coverage",
                "CITY": "City coverage",
                "COUNTY": "County coverage",
                "STATE": "Statewide coverage",
                "REGION": "Regional coverage",
                "NATIONWIDE": "Nationwide projects",
            }.get(area_type, "Expanded coverage")

        project_scope = _norm_geo_text(rule.get("project_scope") or "BOTH")
        minimum = _coerce_project_amount(rule.get("minimum_project_amount"))
        values = [
            str(value or "").strip()
            for value in (rule.get("values") or [])
            if str(value or "").strip()
        ]

        label = {
            "ZIP": "Expanded ZIP",
            "CITY": "City coverage",
            "COUNTY": "County coverage",
            "STATE": "Statewide coverage",
            "REGION": "Regional coverage",
            "NATIONWIDE": "Nationwide coverage",
        }.get(area_type, "Expanded coverage")

        details = list(base["details"])
        if values and area_type != "NATIONWIDE":
            details.append(f"Coverage area: {', '.join(values[:6])}")
        if project_scope == "COMMERCIAL":
            details.append("Commercial project rule matched")
        elif project_scope == "RESIDENTIAL":
            details.append("Residential project rule matched")
        if minimum and minimum > 0:
            details.append(f"Minimum project value met: ${minimum:,.0f}")

        base.update(
            {
                "matched": True,
                "match_type": area_type,
                "match_label": label,
                "coverage_name": coverage_name,
                "summary": f"Matched by {coverage_name}.",
                "details": details,
            }
        )
        return base

    return base

def _category_ancestor_ids(category: ServiceCategory | None) -> set[int]:
    ids: set[int] = set()
    cur = category
    guard = 0

    while cur is not None and guard < 50:
        try:
            if cur.id:
                ids.add(int(cur.id))
        except Exception:
            pass
        cur = getattr(cur, "parent", None)
        guard += 1

    return ids


def _category_descendant_leaf_ids(category: ServiceCategory | None) -> set[int]:
    if category is None:
        return set()

    try:
        children = list(category.children.all())
    except Exception:
        children = []

    if not children:
        try:
            return {int(category.id)} if category.id else set()
        except Exception:
            return set()

    found: set[int] = set()
    stack = children[:]
    guard = 0

    while stack and guard < 5000:
        cur = stack.pop()
        guard += 1

        try:
            cur_children = list(cur.children.all())
        except Exception:
            cur_children = []

        if not cur_children:
            try:
                if cur.id:
                    found.add(int(cur.id))
            except Exception:
                pass
        else:
            stack.extend(cur_children)

    return found


def _business_service_scope_ids(business: Business) -> set[int]:
    scope: set[int] = set()

    try:
        offered = list(business.services_offered.all())
    except Exception:
        offered = []

    for cat in offered:
        scope.update(_category_descendant_leaf_ids(cat))

    return scope


def exact_business_leaf(business: Business, category: ServiceCategory | None) -> bool:
    """Marketplace offers must be expressly selected active leaf services."""
    if not business or not category or not category.is_active or category.key == "syncworks-demo-hvac":
        return False
    if category.children.filter(is_active=True).exists():
        return False
    return business.services_offered.filter(pk=category.pk, is_active=True).exists()


def valid_marketplace_zip(value) -> bool:
    return bool(re.fullmatch(r"[0-9]{5}(?:-[0-9]{4})?", str(value or "").strip()))


def business_routing_unlocked(business: Business) -> bool:
    # No plan-specific Marketplace entitlement exists today. Keep the approved
    # active/opt-in and explicit billing/access lock checks identical everywhere.
    return bool(business and business.is_active and not (
        PlatformBillingProfile.objects.filter(business=business, is_locked=True).exists()
        or BusinessAccessControl.objects.filter(business=business, is_locked=True).exists()
    ))


def concierge_preference_supported(business: Business, preference: str) -> bool:
    if getattr(business, "is_online_only", False) or getattr(business, "business_presence_mode", "") == Business.PRESENCE_ONLINE:
        return False
    preference = str(preference or "").strip()
    if not preference:
        return True  # ordinary exact service-area inquiry; no capability claim.
    if preference in {"Mobile / at my location", "Mobile visit", "On-site / venue"}:
        return business.business_presence_mode in {Business.PRESENCE_ON_SITE, Business.PRESENCE_HYBRID}
    # No verified shop/dropoff/studio/unknown fulfillment route today.
    return False


def _business_can_take_category(business: Business, ticket: Ticket) -> bool:
    if ticket.is_marketplace or _ticket_intake(ticket).get("concierge_verified_leaf") or explicit_zip_codes(business) is not None:
        return exact_business_leaf(business, ticket.category)
    if not ticket.category_id:
        return False

    if bool(getattr(business, "detailed_services_enabled", False)):
        try:
            offered_ids = set(
                int(x) for x in business.services_offered.values_list("id", flat=True)
            )
        except Exception:
            offered_ids = set()
        return int(ticket.category_id) in offered_ids

    try:
        scoped_leaf_ids = _business_service_scope_ids(business)
        if int(ticket.category_id) in scoped_leaf_ids:
            return True
    except Exception:
        pass

    try:
        ticket_cat = ticket.category
    except Exception:
        ticket_cat = None

    if not ticket_cat:
        return False

    try:
        offered_ids = set(int(x) for x in business.services_offered.values_list("id", flat=True))
    except Exception:
        offered_ids = set()

    if not offered_ids:
        return False

    ticket_ancestors = _category_ancestor_ids(ticket_cat)
    return bool(ticket_ancestors & offered_ids)


def is_ticket_eligible_for_business(ticket: Ticket, business: Business) -> bool:
    if not business or not getattr(business, "is_active", False):
        return False

    intake = _ticket_intake(ticket)
    marked = intake.get("concierge_verified_leaf")
    if ticket.is_marketplace and not getattr(business, "accepts_marketplace_tickets", False):
        return False
    if ticket.is_marketplace or marked or explicit_zip_codes(business) is not None:
        if not business_routing_unlocked(business):
            return False
        if marked and marked != getattr(ticket.category, "key", None):
            return False
        if not concierge_preference_supported(business, intake.get("concierge_fulfillment_preference", "")):
            return False
    if not _business_can_take_category(business, ticket):
        return False

    base_zip = (getattr(business, "base_zip", "") or "").strip()
    tzip = _ticket_zip(ticket)
    if not tzip or ((ticket.is_marketplace or marked) and not valid_marketplace_zip(tzip)):
        return False

    if territory_mode(business) != 'LEGACY':
        # Opted-in modes never fall back to broad legacy area/geocoder rules.
        return territory_coverage(business, tzip)['matched']

    if base_zip and (not (ticket.is_marketplace or marked) or valid_marketplace_zip(base_zip)):
        if (base_zip[:5] == tzip[:5] if (ticket.is_marketplace or marked) else base_zip.lower() == tzip.lower()):
            return True

        radius = _business_radius(business)
        if _zip_within_radius(base_zip, tzip, radius):
            return True

    return _expanded_service_area_match(ticket, business)



def explicit_territory_allows_request(business, category, service_zip):
    """Legacy direct callers retain old behavior; opted-in ZIP territory is exclusive."""
    if territory_mode(business) == 'LEGACY':
        return True
    return bool(business_routing_unlocked(business) and exact_business_leaf(business, category)
                and concierge_preference_supported(business, '') and territory_coverage(business, service_zip)['matched'])


def _saved_service_eligible(customer, category, business, preference):
    return bool(FavoriteBusiness.objects.filter(customer=customer, business=business).exists()
                and business_routing_unlocked(business) and exact_business_leaf(business, category)
                and concierge_preference_supported(business, preference))


def concierge_saved_business_coverage(customer, category, business, service_zip, preference=""):
    """Same scoped service check as direct submission; explicit modes share exact geo evidence."""
    if not _saved_service_eligible(customer, category, business, preference):
        return {'matched': False, 'match_type': 'INELIGIBLE', 'mode': territory_mode(business)}
    if territory_mode(business) != 'LEGACY':
        return territory_coverage(business, service_zip)
    covered = conservative_saved_zip_match(business, service_zip)
    return {'matched': covered, 'match_type': 'LEGACY_EXACT_ZIP' if covered else 'OUTSIDE_COVERAGE', 'mode': 'LEGACY'}


def concierge_direct_business_eligible(customer, category, business, service_zip, preference="", *, exact_declared_only=False) -> bool:
    if territory_mode(business) != 'LEGACY' or exact_declared_only:
        return concierge_saved_business_coverage(customer, category, business, service_zip, preference)['matched']
    if not _saved_service_eligible(customer, category, business, preference):
        return False
    # Existing base/active unrestricted ZIP rules already qualify. Check them
    # before legacy radius logic so a newly suggested exact saved provider
    # never needs the old lazy postal downloader merely to submit this ZIP.
    if normalize_zip5(service_zip) and conservative_saved_zip_match(business, normalize_zip5(service_zip)):
        return True
    # Direct favorites do not have to opt into the Marketplace. Restrict to
    # declared geographic coverage and selected leaf before any write.
    probe = Ticket(customer=customer, category=category, service_zip=service_zip, is_marketplace=False)
    probe.service_request = ServiceRequest(customer=customer, category=category, zip_code=service_zip,
        intake_payload={"concierge_verified_leaf": category.key, "concierge_fulfillment_preference": preference})
    return is_ticket_eligible_for_business(probe, business)


def marketplace_tickets_for_business(business: Business):
    qs = Ticket.objects.filter(
        is_marketplace=True,
        assigned_business__isnull=True,
        status=Ticket.Status.NEW,
        archived_at__isnull=True,
    ).select_related("category", "service_request").order_by("-created_at")

    if not business_routing_unlocked(business):
        return qs.none()

    if not getattr(business, "accepts_marketplace_tickets", False):
        return qs.none()

    offered_ids = business.services_offered.filter(is_active=True).values_list("id", flat=True)
    qs = qs.filter(category_id__in=offered_ids, category__is_active=True)

    declined_ids = TicketViewEvent.objects.filter(
        business_id=business.id,
        event_type__in=[
            TicketViewEvent.EventType.DECLINED_MARKETPLACE,
            TicketViewEvent.EventType.BUSINESS_DECLINED,
        ],
    ).values_list("ticket_id", flat=True)
    qs = qs.exclude(id__in=declined_ids)

    qs = qs.filter(
        Q(service_zip__isnull=False) & ~Q(service_zip="")
        | Q(service_request__zip_code__isnull=False) & ~Q(service_request__zip_code="")
    )

    base_zip = (getattr(business, "base_zip", "") or "").strip()
    has_expanded_areas = bool(
        isinstance(getattr(business, "service_areas", None), list)
        and any(
            isinstance(rule, dict) and rule.get("active") is not False
            for rule in business.service_areas
        )
    )
    if not base_zip and not has_expanded_areas:
        return qs.none()

    if base_zip:
        exact_zip = qs.filter(
            Q(service_zip__iexact=base_zip)
            | Q(service_request__zip_code__iexact=base_zip)
        )
        exact_zip = [
            t for t in exact_zip if is_ticket_eligible_for_business(t, business)
        ]
        candidates = qs.exclude(
            Q(service_zip__iexact=base_zip)
            | Q(service_request__zip_code__iexact=base_zip)
        )
    else:
        exact_zip = []
        candidates = qs

    matched_ids: list[int] = []
    for t in candidates.only(
        "id",
        "service_zip",
        "category_id",
        "is_marketplace",
        "status",
        "assigned_business_id",
        "service_request__zip_code",
        "category__id",
        "category__parent_id",
    ):
        if is_ticket_eligible_for_business(t, business):
            matched_ids.append(t.id)

    combined_ids = [t.id for t in exact_zip] + matched_ids
    if not combined_ids:
        return qs.none()

    return Ticket.objects.filter(id__in=combined_ids).select_related("category", "service_request").distinct().order_by("-created_at")


def ticket_eligible_businesses(ticket: Ticket):
    qs = Business.objects.filter(is_active=True).prefetch_related("services_offered").order_by("name")

    if ticket.is_marketplace:
        qs = qs.filter(accepts_marketplace_tickets=True)

    tzip = _ticket_zip(ticket)
    if not tzip:
        return Business.objects.none()

    matched_ids: list[int] = []

    for b in qs.only("id", "name", "base_zip", "service_radius_miles", "service_areas", "accepts_marketplace_tickets", "is_active"):
        if is_ticket_eligible_for_business(ticket, b):
            matched_ids.append(b.id)

    if not matched_ids:
        return Business.objects.none()

    return Business.objects.filter(id__in=matched_ids).distinct().order_by("name")


def _coerce_radius(service_radius_miles: Optional[int]) -> int:
    default = 25
    if service_radius_miles is None:
        return default
    try:
        r = int(service_radius_miles)
    except Exception:
        return default
    if r < 1:
        return 1
    if r > 200:
        return 200
    return r


def _member_role(member: BusinessMember | None) -> str:
    return str(getattr(member, "role", "") or "").upper()


def _member_can_manage_schedule(member: BusinessMember | None) -> bool:
    if not member:
        return False
    return bool(
        getattr(member, "can_manage_schedule", False)
        or _member_role(member) in {"OWNER", "MANAGER", "DISPATCH", "ADMIN"}
    )


def _member_is_assigned_tech(member: BusinessMember | None, ticket: Ticket) -> bool:
    if not member or not ticket:
        return False
    return int(getattr(ticket, "assigned_member_id", 0) or 0) == int(getattr(member, "user_id", 0) or 0)


def _member_can_complete(member: BusinessMember | None, ticket: Ticket) -> bool:
    if not member:
        return False
    return bool(_member_is_assigned_tech(member, ticket) or getattr(member, "can_close_tickets", False))


def _dispatch_status_automation(ticket: Ticket, actor_user, previous_status: str) -> None:
    from user_accounts.viewsets.automation import dispatch_ticket_status_rules

    dispatch_ticket_status_rules(
        ticket,
        actor=actor_user,
        previous_status=previous_status,
    )

def _transition_system_message(ticket: Ticket, actor_user, body: str) -> None:
    TicketMessage.objects.create(
        ticket=ticket,
        sender=actor_user,
        body=body,
        type=TicketMessage.MessageType.SYSTEM,
    )


@transaction.atomic
def create_request_and_ticket(
    customer,
    category,
    title: str,
    description: str,
    preferred_sbo_user=None,
    *,
    service_zip: str = "",
    service_radius_miles: Optional[int] = None,
    service_address: str = "",
    is_marketplace: bool = False,
) -> ServiceRequest:
    import json
    from datetime import date

    clean_zip = (service_zip or "").strip()
    clean_addr = (service_address or "").strip()
    clean_radius = _coerce_radius(service_radius_miles)

    intake_payload = {}
    priority = ""
    needed_by_date = None
    preferred_time_window = ""
    preferred_start_date = None
    preferred_end_date = None

    raw_description = description or ""

    try:
        marker = "SyncWorks Intake:"
        idx = raw_description.find(marker)

        if idx >= 0:
            json_text = raw_description[idx + len(marker):].strip()

            try:
                intake_payload = json.loads(json_text)
            except Exception:
                first = json_text.find("{")
                last = json_text.rfind("}")

                if first >= 0 and last > first:
                    intake_payload = json.loads(json_text[first:last + 1])

        if isinstance(intake_payload, dict):
            priority = str(
                intake_payload.get("priority")
                or intake_payload.get("priority_label")
                or ""
            ).strip()

            preferred_time_window = str(
                intake_payload.get("preferred_time_window") or ""
            ).strip()

            def _parse_date(v):
                if not v:
                    return None

                if isinstance(v, date):
                    return v

                try:
                    return date.fromisoformat(str(v))
                except Exception:
                    return None

            needed_by_date = _parse_date(intake_payload.get("needed_by_date"))
            preferred_start_date = _parse_date(intake_payload.get("preferred_start_date"))
            preferred_end_date = _parse_date(intake_payload.get("preferred_end_date"))

    except Exception:
        intake_payload = {}

    sr = ServiceRequest.objects.create(
        customer=customer,
        category=category,
        title=title,
        description=raw_description,
        preferred_sbo_user=preferred_sbo_user,
        address=clean_addr,
        zip_code=clean_zip,
        priority=priority,
        needed_by_date=needed_by_date,
        preferred_time_window=preferred_time_window,
        preferred_start_date=preferred_start_date,
        preferred_end_date=preferred_end_date,
        intake_payload=intake_payload if isinstance(intake_payload, dict) else {},
    )

    Ticket.objects.create(
        service_request=sr,
        customer=customer,
        category=category,
        status=Ticket.Status.NEW,
        is_marketplace=bool(is_marketplace),
        service_zip=clean_zip,
        service_address=clean_addr,
        service_radius_miles=clean_radius,
    )

    t = sr.ticket
    if t.is_marketplace:
        AuditLog.objects.create(actor=customer, action="marketplace.queue_entered.v1", metadata={"ticket_id": t.id})

    TicketMessage.objects.create(
        ticket=t,
        sender=customer,
        body="Ticket created.",
        type=TicketMessage.MessageType.SYSTEM,
    )

    notify(
        customer,
        "Ticket created",
        f"Your ticket #{t.id} was created.",
        {"ticket_id": t.id},
        type=Notification.TYPE_TICKET,
        actor=customer,
    )

    return sr


@transaction.atomic
def assign_ticket_to_business(ticket: Ticket, business: Business, assigned_member: BusinessMember | None = None):
    if ticket.is_marketplace and not ticket.assigned_business_id and ticket.status == Ticket.Status.NEW:
        AuditLog.objects.create(actor=business.owner, action="marketplace.queue_exited.v1", metadata={"ticket_id": ticket.id, "business_id": business.id, "reason": "assignment"})
    ticket.assigned_business = business
    ticket.assigned_member = assigned_member.user if assigned_member else None
    ticket.status = Ticket.Status.ASSIGNED
    ticket.is_marketplace = False

    ticket.accepted_at = None
    ticket.scheduled_at = None
    ticket.en_route_at = None
    ticket.on_site_at = None
    ticket.started_at = None
    ticket.completed_at = None
    ticket.closed_at = None
    ticket.cancelled_at = None
    ticket.assigned_at = timezone.now()
    ticket.save()

    notify(
        ticket.customer,
        "Ticket assigned",
        f"Your ticket #{ticket.id} was assigned to {business.name}.",
        {"ticket_id": ticket.id, "business_id": business.id},
        type=Notification.TYPE_TICKET,
        actor=business.owner,
    )
    notify(
        business.owner,
        "New assigned ticket",
        f"Ticket #{ticket.id} assigned to your business.",
        {"ticket_id": ticket.id, "business_id": business.id},
        type=Notification.TYPE_TICKET,
        actor=ticket.customer,
    )

    TicketMessage.objects.create(
        ticket=ticket,
        sender=ticket.customer,
        body=f"Assigned to {business.name}.",
        type=TicketMessage.MessageType.SYSTEM,
    )


@transaction.atomic
def send_ticket_to_marketplace(ticket: Ticket):
    if not ticket.category_id or not ticket.category.is_active or ticket.category.key == "syncworks-demo-hvac" or ticket.category.children.filter(is_active=True).exists():
        raise ValueError("Select an active, exact service leaf before sending to Marketplace.")
    z = _ticket_zip(ticket)
    if not valid_marketplace_zip(z):
        raise ValueError("Ticket must have a valid service ZIP before sending to marketplace.")

    was_open = ticket.is_marketplace and not ticket.assigned_business_id and ticket.status == Ticket.Status.NEW
    if not was_open:
        AuditLog.objects.create(actor=ticket.customer, action="marketplace.queue_entered.v1", metadata={"ticket_id": ticket.id})
    ticket.is_marketplace = True
    ticket.status = Ticket.Status.NEW
    ticket.assigned_business = None
    ticket.assigned_member = None

    ticket.accepted_at = None
    ticket.scheduled_at = None
    ticket.en_route_at = None
    ticket.on_site_at = None
    ticket.started_at = None
    ticket.completed_at = None
    ticket.closed_at = None
    ticket.cancelled_at = None
    ticket.assigned_at = None
    ticket.save()

    notify(
        ticket.customer,
        "Ticket sent to marketplace",
        f"Ticket #{ticket.id} is now visible to eligible providers.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=ticket.customer,
    )


@transaction.atomic
def provider_decline(ticket: Ticket, *, actor_user, business: Business, reason: str = ""):
    if not business or not getattr(business, "is_active", False):
        raise ValueError("Invalid business.")

    if ticket.is_marketplace and ticket.assigned_business_id is None:
        TicketViewEvent.objects.create(
            ticket=ticket,
            actor=actor_user,
            business=business,
            event_type=TicketViewEvent.EventType.DECLINED_MARKETPLACE,
        )
        body = f"{business.name} declined marketplace ticket."
        if (reason or "").strip():
            body += f" Reason: {reason.strip()}"
        TicketMessage.objects.create(
            ticket=ticket,
            sender=actor_user,
            body=body,
            type=TicketMessage.MessageType.SYSTEM,
        )
        return

    if ticket.assigned_business_id != business.id:
        raise ValueError("Ticket is not assigned to your business.")

    TicketViewEvent.objects.create(
        ticket=ticket,
        actor=actor_user,
        business=business,
        event_type=TicketViewEvent.EventType.BUSINESS_DECLINED,
    )
    TicketViewEvent.objects.create(
        ticket=ticket,
        actor=actor_user,
        business=business,
        event_type=TicketViewEvent.EventType.DECLINED_MARKETPLACE,
    )

    body = f"{business.name} declined ticket (rerouted to marketplace)."
    if (reason or "").strip():
        body += f" Reason: {reason.strip()}"
    TicketMessage.objects.create(
        ticket=ticket,
        sender=actor_user,
        body=body,
        type=TicketMessage.MessageType.SYSTEM,
    )

    send_ticket_to_marketplace(ticket)


@transaction.atomic
def provider_accept(ticket: Ticket, actor_user):
    if ticket.status not in (Ticket.Status.NEW, Ticket.Status.ASSIGNED):
        raise ValueError("Ticket cannot be accepted in current status.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.ACCEPTED
    ticket.accepted_at = timezone.now()
    ticket.save(update_fields=["status", "accepted_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    accepted_business = ticket.assigned_business
    accepted_name = accepted_business.name if accepted_business else ""
    notify(
        ticket.customer,
        "Provider accepted",
        f"Your ticket #{ticket.id} was accepted by {accepted_name}." if accepted_name else f"Your ticket #{ticket.id} was accepted.",
        {"ticket_id": ticket.id, "business_id": ticket.assigned_business_id, "business_name": accepted_name},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, f"{accepted_name} accepted the ticket." if accepted_name else "Provider accepted the ticket.")


@transaction.atomic
def provider_schedule(ticket: Ticket, actor_user, member: BusinessMember | None):
    if managed_customer_request(ticket) and not managed_request_explicitly_accepted(ticket):
        raise ValueError("Accept this request explicitly before beginning its work workflow.")
    if ticket.status not in (Ticket.Status.ACCEPTED, Ticket.Status.ASSIGNED, Ticket.Status.NEW):
        raise ValueError("Ticket cannot be scheduled in current status.")
    if not _member_can_manage_schedule(member):
        raise PermissionDenied("You do not have permission to schedule this ticket.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.SCHEDULED
    ticket.scheduled_at = timezone.now()
    ticket.save(update_fields=["status", "scheduled_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    notify(
        ticket.customer,
        "Job scheduled",
        f"Ticket #{ticket.id} is now scheduled.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Job scheduled.")


@transaction.atomic
def provider_mark_en_route(ticket: Ticket, actor_user, member: BusinessMember | None):
    if managed_customer_request(ticket) and not managed_request_explicitly_accepted(ticket):
        raise ValueError("Accept this request explicitly before beginning its work workflow.")
    if ticket.status not in (Ticket.Status.SCHEDULED, Ticket.Status.ACCEPTED):
        raise ValueError("Ticket must be scheduled or accepted before marking En Route.")
    if not _member_is_assigned_tech(member, ticket):
        raise PermissionDenied("Only the assigned technician can mark En Route.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.EN_ROUTE
    ticket.en_route_at = timezone.now()
    ticket.save(update_fields=["status", "en_route_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    notify(
        ticket.customer,
        "Technician en route",
        f"Ticket #{ticket.id} technician is on the way.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Technician marked En Route.")


@transaction.atomic
def provider_mark_on_site(ticket: Ticket, actor_user, member: BusinessMember | None):
    if managed_customer_request(ticket) and not managed_request_explicitly_accepted(ticket):
        raise ValueError("Accept this request explicitly before beginning its work workflow.")
    if ticket.status not in (Ticket.Status.EN_ROUTE, Ticket.Status.SCHEDULED, Ticket.Status.ACCEPTED):
        raise ValueError("Ticket must be active before marking On Site.")
    if not _member_is_assigned_tech(member, ticket):
        raise PermissionDenied("Only the assigned technician can mark On Site.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.ON_SITE
    ticket.on_site_at = timezone.now()
    ticket.save(update_fields=["status", "on_site_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    notify(
        ticket.customer,
        "Technician on site",
        f"Ticket #{ticket.id} technician has arrived.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Technician marked On Site.")


@transaction.atomic
def provider_set_needs_quote(ticket: Ticket, actor_user):
    if ticket.status in (Ticket.Status.CANCELLED, Ticket.Status.CLOSED, Ticket.Status.PAID):
        raise ValueError("Ticket cannot request a quote in this status.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.NEEDS_QUOTE
    ticket.save(update_fields=["status"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    _transition_system_message(ticket, actor_user, "Provider requested an estimate (Needs Quote).")

    notify(
        ticket.customer,
        "Estimate requested",
        f"Ticket #{ticket.id} requires an estimate before work proceeds.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )


@transaction.atomic
def provider_send_quote(ticket: Ticket, quote: TicketQuote, actor_user):
    if quote.ticket_id != ticket.id:
        raise ValueError("Quote does not belong to this ticket.")

    if ticket.status in (Ticket.Status.CANCELLED, Ticket.Status.CLOSED, Ticket.Status.PAID):
        raise ValueError("Ticket cannot be quoted in this status.")

    quote.status = TicketQuote.Status.SENT
    quote.sent_at = timezone.now()
    quote.approved_by = None
    quote.approved_at = None
    quote.rejected_by = None
    quote.rejected_at = None
    quote.save()

    previous_status = ticket.status
    ticket.status = Ticket.Status.QUOTED
    ticket.save(update_fields=["status"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    _transition_system_message(ticket, actor_user, f"Estimate sent (${quote.amount}).")

    notify(
        ticket.customer,
        "Estimate sent",
        f"An estimate for ticket #{ticket.id} is ready for review.",
        {"ticket_id": ticket.id, "quote_id": quote.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )


@transaction.atomic
def customer_approve_quote(ticket: Ticket, quote: TicketQuote, actor_user):
    if quote.ticket_id != ticket.id:
        raise ValueError("Quote does not belong to this ticket.")
    if quote.status != TicketQuote.Status.SENT:
        raise ValueError("Only SENT quotes can be approved.")

    quote.status = TicketQuote.Status.APPROVED
    quote.approved_by = actor_user
    quote.approved_at = timezone.now()
    quote.save()

    previous_status = ticket.status
    ticket.status = Ticket.Status.APPROVED
    ticket.awaiting_approval_at = None
    ticket.save(update_fields=["status", "awaiting_approval_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    _transition_system_message(ticket, actor_user, "Customer approved the estimate.")

    notify(
        ticket.customer,
        "Estimate approved",
        f"You approved the estimate for ticket #{ticket.id}.",
        {"ticket_id": ticket.id, "quote_id": quote.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )


@transaction.atomic
def customer_reject_quote(ticket: Ticket, quote: TicketQuote, actor_user, reason: str = ""):
    if quote.ticket_id != ticket.id:
        raise ValueError("Quote does not belong to this ticket.")
    if quote.status != TicketQuote.Status.SENT:
        raise ValueError("Only SENT quotes can be rejected.")

    quote.status = TicketQuote.Status.REJECTED
    quote.rejected_by = actor_user
    quote.rejected_at = timezone.now()
    quote.save()

    previous_status = ticket.status
    ticket.status = Ticket.Status.QUOTE_REJECTED
    ticket.awaiting_approval_at = timezone.now()
    ticket.save(update_fields=["status", "awaiting_approval_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    msg = "Customer rejected the estimate."
    if (reason or "").strip():
        msg += f" Reason: {reason.strip()}"

    _transition_system_message(ticket, actor_user, msg)

    notify(
        ticket.customer,
        "Estimate rejected",
        f"You rejected the estimate for ticket #{ticket.id}.",
        {"ticket_id": ticket.id, "quote_id": quote.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )


@transaction.atomic
def provider_start(ticket: Ticket, actor_user, member: BusinessMember | None = None):
    if managed_customer_request(ticket) and not managed_request_explicitly_accepted(ticket):
        raise ValueError("Accept this request explicitly before beginning its work workflow.")
    if ticket.status not in (
        Ticket.Status.ACCEPTED,
        Ticket.Status.SCHEDULED,
        Ticket.Status.EN_ROUTE,
        Ticket.Status.ON_SITE,
        Ticket.Status.APPROVED,
    ):
        raise ValueError("Ticket must be active before starting.")
    if member is not None and not _member_is_assigned_tech(member, ticket):
        raise PermissionDenied("Only the assigned technician can start work.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.IN_PROGRESS
    ticket.started_at = timezone.now()
    ticket.save(update_fields=["status", "started_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    notify(
        ticket.customer,
        "Work started",
        f"Ticket #{ticket.id} is now in progress.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Work started.")


@transaction.atomic
def provider_complete(ticket: Ticket, actor_user, member: BusinessMember | None = None):
    if managed_customer_request(ticket) and not managed_request_explicitly_accepted(ticket):
        raise ValueError("Accept this request explicitly before beginning its work workflow.")
    if ticket.status not in (
        Ticket.Status.IN_PROGRESS,
        Ticket.Status.APPROVED,
        Ticket.Status.ACCEPTED,
        Ticket.Status.ON_SITE,
        Ticket.Status.EN_ROUTE,
        Ticket.Status.SCHEDULED,
    ):
        raise ValueError("Ticket must be in an active work state before completing.")
    if member is not None and not _member_can_complete(member, ticket):
        raise PermissionDenied("You do not have permission to complete this ticket.")

    previous_status = ticket.status
    ticket.status = Ticket.Status.COMPLETED
    ticket.completed_at = timezone.now()
    ticket.save(update_fields=["status", "completed_at"])
    _dispatch_status_automation(ticket, actor_user, previous_status)

    try:
        if ticket.customer_id and ticket.assigned_business_id and not _ticket_intake(ticket).get("concierge_verified_leaf"):
            FavoriteBusiness.objects.get_or_create(
                customer_id=ticket.customer_id,
                business_id=ticket.assigned_business_id,
                defaults={"nickname": ""},
            )
    except Exception:
        pass

    notify(
        ticket.customer,
        "Work completed",
        f"Ticket #{ticket.id} marked completed.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Work completed.")


def managed_customer_request(ticket: Ticket) -> bool:
    """Marketplace/verified-direct lineage, even after the route flag changes."""
    return bool(ticket.is_marketplace or _ticket_intake(ticket).get("concierge_verified_leaf")
                or AuditLog.objects.filter(action="marketplace.queue_entered.v1", metadata__ticket_id=ticket.id).exists())


def managed_request_explicitly_accepted(ticket: Ticket) -> bool:
    return bool(ticket.assigned_business_id and ticket.accepted_at
                and ticket.status not in (Ticket.Status.NEW, Ticket.Status.ASSIGNED, Ticket.Status.CANCELLED, Ticket.Status.CLOSED))


def customer_can_cancel_ticket(ticket: Ticket) -> bool:
    if ticket.assigned_business_id is not None:
        return False
    if ticket.status in (Ticket.Status.COMPLETED, Ticket.Status.PAID, Ticket.Status.CLOSED):
        return False
    return True


@transaction.atomic
def cancel_ticket(ticket: Ticket, actor_user, *, actor_is_customer: bool = False):
    # Recheck the authoritative row inside the transaction before changing any
    # state. A historical cancellation is idempotent and sends nothing twice.
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if ticket.status == Ticket.Status.CANCELLED:
        return
    if (ticket.status in (Ticket.Status.EN_ROUTE, Ticket.Status.ON_SITE, Ticket.Status.IN_PROGRESS,
                         Ticket.Status.AWAITING_APPROVAL, Ticket.Status.COMPLETED,
                         Ticket.Status.INVOICED, Ticket.Status.CLOSED, Ticket.Status.PAID)
            or any(getattr(ticket, name, None) for name in ("en_route_at","on_site_at","started_at","completed_at","invoiced_at","paid_at"))
            or Invoice.objects.filter(ticket_id=ticket.pk).exclude(status=Invoice.Status.VOID).exists()):
        raise ValueError("This ticket needs manual review before cancellation because work, travel or invoicing has begun.")

    if actor_is_customer and not customer_can_cancel_ticket(ticket):
        raise ValueError("Customer cannot cancel after a provider picks up the ticket.")

    if ticket.is_marketplace and not ticket.assigned_business_id and ticket.status == Ticket.Status.NEW:
        AuditLog.objects.create(actor=actor_user, action="marketplace.queue_exited.v1", metadata={"ticket_id": ticket.id, "reason": "cancellation"})
    ticket.status = Ticket.Status.CANCELLED
    ticket.cancelled_at = timezone.now()
    ticket.save(update_fields=["status", "cancelled_at"])

    notify(
        ticket.customer,
        "Ticket cancelled",
        f"Ticket #{ticket.id} cancelled.",
        {"ticket_id": ticket.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )

    _transition_system_message(ticket, actor_user, "Ticket cancelled.")


@transaction.atomic
def provider_send_invoice(ticket: Ticket, invoice: Invoice, actor_user):
    belongs = False

    try:
        if getattr(invoice, "ticket_id", None) is not None:
            belongs = int(invoice.ticket_id) == int(ticket.id)
    except Exception:
        pass

    if not belongs:
        raise ValueError("Invoice does not belong to this ticket.")
    if managed_customer_request(ticket):
        if invoice.status != Invoice.Status.DRAFT or (invoice.amount_paid or 0) > 0:
            raise ValueError("Only an unpaid draft invoice can be issued.")
        if not managed_request_explicitly_accepted(ticket) or ticket.status != Ticket.Status.COMPLETED:
            raise ValueError("Complete the explicitly accepted request before issuing its invoice.")

    if not invoice.ticket_id:
        invoice.ticket = ticket

    if invoice.line_items.exists():
        invoice.recompute_totals_from_lines(save=True)
    if invoice.total <= 0:
        raise ValueError("Invoice must have a positive total before sending.")

    invoice.status = Invoice.Status.SENT
    invoice.save()

    ticket.status = Ticket.Status.INVOICED
    ticket.invoiced_at = timezone.now()
    ticket.total_amount_cents = int((invoice.total or 0) * 100)
    ticket.payment_method = invoice.payment_method or Ticket.PaymentMethod.CARD
    ticket.save(update_fields=["status", "invoiced_at", "total_amount_cents", "payment_method"])

    _transition_system_message(ticket, actor_user, "Invoice ready for payment.")

    notify(
        ticket.customer,
        "Invoice ready for payment",
        f"An invoice for ticket #{ticket.id} is ready.",
        {"ticket_id": ticket.id, "invoice_id": invoice.id},
        type=Notification.TYPE_TICKET,
        actor=actor_user,
    )
