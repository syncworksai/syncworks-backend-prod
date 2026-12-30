"""Owner-declared exact ZIP territory. No postal database or external geocoding."""
import re
from decimal import Decimal, InvalidOperation

TERRITORY_ID = 'explicit-zip-territory-v1'
MAX_EXPLICIT_ZIPS = 500


def valid_zip5(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9]{5}', value))


def validated_zip_codes(value):
    if not isinstance(value, list) or len(value) > MAX_EXPLICIT_ZIPS:
        raise ValueError('Provide a list of up to 500 ZIP codes.')
    if any(not valid_zip5(code) for code in value):
        raise ValueError('Each ZIP code must be exactly five ASCII digits.')
    if len(set(value)) != len(value):
        raise ValueError('ZIP codes must be unique.')
    return sorted(value)


def is_territory_rule(rule):
    return isinstance(rule, dict) and rule.get('id') == TERRITORY_ID


def territory_rules(areas):
    return [rule for rule in areas if is_territory_rule(rule)] if isinstance(areas, list) else []


def explicit_zip_codes(business):
    """None = legacy; [] = explicit hold (including malformed/duplicate stored rule)."""
    rules = territory_rules(business.service_areas)
    if not rules:
        return None
    if len(rules) != 1:
        return []
    rule = rules[0]
    if rule.get('area_type') != 'ZIP' or rule.get('active') is not True or rule.get('project_scope') != 'BOTH' or rule.get('minimum_project_amount') != '':
        return []
    try:
        return validated_zip_codes(rule.get('values'))
    except ValueError:
        return []


def replace_explicit_territory(areas, codes):
    legacy = [rule for rule in areas if not is_territory_rule(rule)] if isinstance(areas, list) else []
    return legacy + [{'id': TERRITORY_ID, 'name': 'Explicit ZIP territory', 'area_type': 'ZIP', 'values': validated_zip_codes(codes), 'project_scope': 'BOTH', 'minimum_project_amount': '', 'notes': '', 'active': True}]


def conservative_saved_zip_match(business, service_zip):
    """Positive exact declaration only for new suggestions; no radius/geocoder/broad state fallback."""
    if not valid_zip5(service_zip):
        return False
    explicit = explicit_zip_codes(business)
    if explicit is not None:
        return service_zip in explicit
    base = str(business.base_zip or '').strip()
    if re.fullmatch(r'[0-9]{5}(?:-[0-9]{4})?', base) and base[:5] == service_zip:
        return True
    for rule in business.service_areas if isinstance(business.service_areas, list) else []:
        if not isinstance(rule, dict) or rule.get('active') is not True or rule.get('area_type') != 'ZIP' or rule.get('project_scope', 'BOTH') != 'BOTH':
            continue
        minimum = rule.get('minimum_project_amount')
        if minimum not in (None, ''):
            try:
                amount = Decimal(str(minimum))
                if not amount.is_finite() or amount != 0:
                    continue
            except (InvalidOperation, ValueError):
                continue
        if isinstance(rule.get('values'), list) and service_zip in rule['values']:
            return True
    return False


def protected_passenger_service(category):
    """Passenger/medical/senior transport stays out of generic suggestions; courier/food remain distinct."""
    key = getattr(category, 'key', '') or ''
    root = 'rideshare-delivery-mobility'
    return key == root or any(key == root + '--' + part or key.startswith(root + '--' + part + '--') for part in ('ride-share-driver','medical-transport','senior-transport'))
