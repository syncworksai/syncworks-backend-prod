"""Explicit manual address reuse only; no geocoder or fuzzy address inference."""
import re
import unicodedata

US_STATES = frozenset("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())
FIELDS = {
    "reuse_existing", "kind", "label", "address_line1", "address_line2",
    "city", "state", "postal_code", "country", "is_default_service",
}


def _text(value, limit, name, *, required=True):
    if not isinstance(value, str) or any(not character.isprintable() for character in value):
        raise ValueError(name)
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError(name)
    return value


def reviewed_location(data):
    """Validate user-reviewed, complete US address shape, not deliverability."""
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise ValueError("location")
    if (data["reuse_existing"] is not True or data["kind"] != "SAVED"
            or data["is_default_service"] is not False or data["country"] != "US"):
        raise ValueError("location")
    location = {
        "kind":"SAVED", "label":_text(data["label"],80,"label"),
        "address_line1":_text(data["address_line1"],220,"address_line1"),
        "address_line2":_text(data["address_line2"],120,"address_line2",required=False),
        "city":_text(data["city"],100,"city"),
        "state":_text(data["state"],2,"state").upper(),
        "postal_code":_text(data["postal_code"],5,"postal_code"),
        "country":"US", "is_default_service":False,
    }
    if location["state"] not in US_STATES:
        raise ValueError("state")
    if not re.fullmatch(r"[0-9]{5}",location["postal_code"]):
        raise ValueError("postal_code")
    return location


def _normalized_text(value):
    if not isinstance(value,str) or any(not character.isprintable() for character in value):
        return None
    return " ".join(unicodedata.normalize("NFC",value).split()).casefold()


def normalized_address_key(location):
    """Exact account-local comparison; unit retained, no ZIP+4/alias inference."""
    get = location.get if isinstance(location,dict) else lambda name:getattr(location,name,None)
    values = tuple(_normalized_text(get(name)) for name in
                   ("address_line1","address_line2","city","state","postal_code","country"))
    if any(value is None for value in values):
        return None
    street, unit, city, state, postal, country = values
    if not street or not city or state.upper() not in US_STATES or country != "us" or not re.fullmatch(r"[0-9]{5}",postal):
        return None
    return values
