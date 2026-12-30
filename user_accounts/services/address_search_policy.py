"""Held address-search contract. No provider, credential or network code.

These pure helpers are for future synthetic adapter tests only. They cannot
authorize a request. The HTTP views remain disabled until a separate release.
"""
import re
from uuid import UUID

PROVIDER = "geoapify"
ATTRIBUTION = "Powered by Geoapify"
ATTRIBUTION_URL = "https://www.geoapify.com/"
MIN_QUERY = 4
MAX_QUERY = 120
MAX_RESULTS = 5
# Proposed ceilings, not implemented or verified against the owner's plan.
PROPOSED_ROLLING_GLOBAL_ATTEMPTS = 500
PROPOSED_USER_ATTEMPTS = 25
PROPOSED_SESSION_ATTEMPTS = 10
US_STATES = frozenset("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())
REQUEST_FIELDS = {"query", "city", "state", "postal_code", "consent", "request_id"}


def config():
    return {
        "enabled": False, "provider": PROVIDER,
        "status": "QUOTA_AND_PROVIDER_UNVERIFIED",
        "minimum_query_length": MIN_QUERY, "maximum_query_length": MAX_QUERY,
        "maximum_results": MAX_RESULTS, "attribution": ATTRIBUTION,
        "attribution_url": ATTRIBUTION_URL, "consent_required": True,
    }


def _text(value, limit, *, minimum=0):
    if not isinstance(value, str) or any(not ch.isprintable() for ch in value):
        raise ValueError("Invalid address text.")
    value = value.strip()
    if not minimum <= len(value) <= limit:
        raise ValueError("Invalid address text.")
    return value


def reviewed_request(data):
    """Strict future address-only envelope, not permission or quota proof.
    
    Do not log or persist this result. No inferred address, coordinates,
    user/session identifier, purpose, account contact or provider in payload.
    """
    if not isinstance(data, dict) or set(data) != REQUEST_FIELDS or data["consent"] is not True:
        raise ValueError("Explicit address lookup consent is required.")
    query = _text(data["query"], MAX_QUERY, minimum=MIN_QUERY)
    city = _text(data["city"], 80)
    state = _text(data["state"], 2).upper()
    postal = _text(data["postal_code"], 5)
    if state and state not in US_STATES:
        raise ValueError("Invalid manually entered state.")
    if city and not state:
        raise ValueError("Select the state for the manually entered city.")
    if postal and not re.fullmatch(r"[0-9]{5}", postal):
        raise ValueError("Invalid manually entered ZIP.")
    try:
        request_id = UUID(data["request_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("Invalid request identifier.") from None
    if str(request_id) != data["request_id"] or request_id.version != 4:
        raise ValueError("Invalid request identifier.")
    return {"query": query, "city": city, "state": state, "postal_code": postal,
            "consent": True, "request_id": str(request_id)}


def normalized_addresses(payload):
    """Future synthetic Geoapify JSON projection; never accept arbitrary URLs.
    
    Only explicit US address-level records with supported OSM attribution.
    No location coordinates, distance, place ID, raw result or provider URL.
    Build a display string locally from the allowlisted fields.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return []
    results, seen = [], set()
    for raw in payload["results"][:25]:
        if not isinstance(raw, dict) or raw.get("country_code") != "us":
            continue
        if raw.get("result_type") not in ("building", "street"):
            continue
        source = raw.get("datasource")
        if not isinstance(source, dict) or source.get("sourcename") != "openstreetmap":
            continue
        try:
            line = " ".join(filter(None, (_text(raw.get("housenumber", ""), 20), _text(raw.get("street", ""), 100, minimum=1))))
            city = _text(raw.get("city", ""), 80, minimum=1)
            state = _text(raw.get("state_code", ""), 2).upper()
            postal = _text(raw.get("postcode", ""), 5)
        except ValueError:
            continue
        if state not in US_STATES or not re.fullmatch(r"[0-9]{5}", postal):
            continue
        key = (line.casefold(), city.casefold(), state, postal)
        if key in seen:
            continue
        seen.add(key)
        results.append({"address_line1": line, "city": city, "state": state,
                        "postal_code": postal, "country": "US",
                        "formatted_address": f"{line}, {city}, {state} {postal}",
                        "data_attribution": "© OpenStreetMap contributors",
                        "data_attribution_url": "https://www.openstreetmap.org/copyright"})
        if len(results) == MAX_RESULTS:
            break
    return results
