"""Owner-declared territory, using only local postal data (never a downloader)."""
import csv
import math
import os
import re
import stat
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

TERRITORY_ID = 'explicit-zip-territory-v1'
MAX_EXPLICIT_ZIPS = 500
MODES = {'COMBINED', 'ZIP_ONLY'}
RADIUS_BASIS = 'ZIP_CENTROID_STRAIGHT_LINE'
MATCHED = {'EXPLICIT_ZIP', 'PRIMARY_ZIP', 'LOCAL_RADIUS'}


def valid_zip5(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9]{5}', value))


def normalize_zip5(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:5] if re.fullmatch(r'[0-9]{5}(?:-[0-9]{4})?', value) else None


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


def _territory(business):
    """Legacy absent; malformed/duplicate reserved rule becomes ZIP_ONLY empty hold."""
    rules = territory_rules(business.service_areas)
    if not rules:
        return 'LEGACY', []
    if len(rules) != 1:
        return 'ZIP_ONLY', []
    rule = rules[0]
    # Prior held explicit rule had no mode and was ZIP-only. Never change its
    # meaning automatically, even if that draft were to have been applied.
    mode = rule.get('coverage_mode', 'ZIP_ONLY')
    if not isinstance(mode, str) or mode not in MODES or rule.get('area_type') != 'ZIP' or rule.get('active') is not True or rule.get('project_scope') != 'BOTH' or rule.get('minimum_project_amount') != '':
        return 'ZIP_ONLY', []
    try:
        return mode, validated_zip_codes(rule.get('values'))
    except ValueError:
        return 'ZIP_ONLY', []


def territory_mode(business):
    return _territory(business)[0]


def explicit_zip_codes(business):
    """None = legacy; exact supplementary or exclusive list for an opted-in mode."""
    mode, codes = _territory(business)
    return None if mode == 'LEGACY' else codes


def replace_explicit_territory(areas, codes, mode='ZIP_ONLY'):
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError('Choose COMBINED or ZIP_ONLY territory mode.')
    legacy = [rule for rule in areas if not is_territory_rule(rule)] if isinstance(areas, list) else []
    return legacy + [{'id': TERRITORY_ID, 'name': 'Owner ZIP territory', 'area_type': 'ZIP', 'coverage_mode': mode, 'values': validated_zip_codes(codes), 'project_scope': 'BOTH', 'minimum_project_amount': '', 'notes': '', 'active': True}]


def effective_radius(business):
    value = business.service_radius_miles
    # Existing routing clamps legacy values to 200 miles. Explicit opt-in
    # cannot silently widen an older stored 201–500 mile configuration.
    return min(value, 200) if type(value) is int and 1 <= value <= 500 else None


def recommended_mode(business):
    return 'COMBINED' if normalize_zip5(business.base_zip) and effective_radius(business) else 'ZIP_ONLY'


def _postal_cache_path():
    # Existing pgeocode 0.5 cache layout. Importing/instantiating Nominatim is
    # intentionally forbidden here: its absent-file path downloads data.
    return Path(os.environ.get('PGEOCODE_DATA_DIR') or Path.home() / '.cache' / 'pgeocode') / 'US.txt'


def _signature(file_stat):
    return (file_stat.st_dev, file_stat.st_ino, file_stat.st_mtime_ns, file_stat.st_size)


@lru_cache(maxsize=2)
def _load_local_postal_points(path, signature):
    # Existing local CSV only; no package index writes, network fallback or
    # caller-supplied coordinates. Check open file matches stat snapshot.
    try:
        with open(path, encoding='utf-8', newline='') as handle:
            file_stat = os.fstat(handle.fileno())
            if not stat.S_ISREG(file_stat.st_mode) or _signature(file_stat) != signature:
                return {}
            reader = csv.DictReader(handle)
            if not {'country_code', 'postal_code', 'latitude', 'longitude'}.issubset(reader.fieldnames or []):
                return {}
            points = {}
            ambiguous = set()
            for row in reader:
                zipcode = row.get('postal_code')
                if row.get('country_code') != 'US' or not valid_zip5(zipcode):
                    continue
                try:
                    lat, lon = float(row.get('latitude')), float(row.get('longitude'))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(lat) and math.isfinite(lon) and 10 <= lat <= 73 and -180 <= lon <= 180):
                    continue
                point = (lat, lon)
                if zipcode in ambiguous:
                    continue
                if zipcode in points and points[zipcode] != point:
                    # Multiple conflicting coordinate rows do not establish an
                    # unambiguous centroid. Never invent a midpoint.
                    points.pop(zipcode, None)
                    ambiguous.add(zipcode)
                else:
                    points[zipcode] = point
            if _signature(os.fstat(handle.fileno())) != signature:
                return {}
            return points
    except (OSError, UnicodeError, csv.Error, ValueError):
        return {}


def local_zip_points(*zipcodes):
    """Read all requested points from one checked file snapshot, or return unknown."""
    try:
        path = _postal_cache_path()
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 100 * 1024 * 1024:
            return tuple(None for _ in zipcodes)
        points = _load_local_postal_points(str(path), _signature(info))
        return tuple(points.get(code) if valid_zip5(code) else None for code in zipcodes)
    except OSError:
        return tuple(None for _ in zipcodes)


def radius_evidence(business):
    mode = territory_mode(business)
    if mode == 'ZIP_ONLY' or (mode == 'LEGACY' and recommended_mode(business) == 'ZIP_ONLY'):
        return 'NOT_APPLICABLE'
    if recommended_mode(business) == 'ZIP_ONLY':
        return 'UNKNOWN'
    return 'LOCAL_POSTAL_DATA_AVAILABLE' if local_zip_points(normalize_zip5(business.base_zip))[0] is not None else 'UNKNOWN'


def _centroid_distance(first, second):
    lat_a, lon_a, lat_b, lon_b = map(math.radians, (*first, *second))
    a = math.sin((lat_b-lat_a)/2)**2 + math.cos(lat_a)*math.cos(lat_b)*math.sin((lon_b-lon_a)/2)**2
    return 3958.8 * 2 * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def territory_coverage(business, service_zip):
    """Opted-in routing evidence; always exact ZIP or local centroid, never broad geography."""
    mode, codes = _territory(business)
    result = {'mode': mode, 'matched': False, 'match_type': 'OUTSIDE_COVERAGE', 'distance_miles': None}
    if mode == 'LEGACY':
        return {**result, 'match_type': 'LEGACY'}
    zipcode = normalize_zip5(service_zip)
    if not zipcode:
        return {**result, 'match_type': 'INVALID_ZIP'}
    if zipcode in codes:
        return {**result, 'matched': True, 'match_type': 'EXPLICIT_ZIP'}
    if mode == 'ZIP_ONLY':
        return result
    base = normalize_zip5(business.base_zip)
    if base and base == zipcode:
        return {**result, 'matched': True, 'match_type': 'PRIMARY_ZIP'}
    radius = effective_radius(business)
    if not base or not radius:
        return {**result, 'match_type': 'RADIUS_UNKNOWN'}
    origin, destination = local_zip_points(base, zipcode)
    if origin is None or destination is None:
        return {**result, 'match_type': 'RADIUS_UNKNOWN'}
    distance = _centroid_distance(origin, destination)
    return {**result, 'matched': distance <= radius, 'match_type': 'LOCAL_RADIUS' if distance <= radius else 'OUTSIDE_COVERAGE', 'distance_miles': round(distance, 2)}


def conservative_saved_zip_match(business, service_zip):
    """Legacy exact declaration only; opted-in modes use the same routing evidence."""
    if not valid_zip5(service_zip):
        return False
    if territory_mode(business) != 'LEGACY':
        return territory_coverage(business, service_zip)['matched']
    base = normalize_zip5(business.base_zip)
    if base == service_zip:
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
