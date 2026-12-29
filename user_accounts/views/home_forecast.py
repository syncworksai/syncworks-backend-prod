"""US Home forecast from the free public NWS API; no GPS, geocoder or paid fallback.

Shared process-memory caches contain only coarse public grid data, not user identities.
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone as utc_timezone

import requests
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.models import CustomerSettings, PersonalIdentity, UserLocation

NWS_HOST = "https://api.weather.gov"
NWS_HEADERS = {"User-Agent": "SyncWorks/1.0 (https://syncworksapp.com)", "Accept": "application/geo+json"}
POINT_TTL = 6 * 60 * 60
FORECAST_TTL = 20 * 60
ERROR_TTL = 5 * 60
MAX_CACHE = 256
MAX_INFLIGHT = 24
MAX_PROVIDER_REQUESTS_PER_MINUTE = 20
_lock = threading.Lock()
_cache = OrderedDict()
_inflight = set()
_provider_times = deque()
_provider_backoff_until = 0.0


class ForecastUnavailable(Exception):
    pass


def _number(value, minimum, maximum):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) and minimum <= result <= maximum else None


def _clean_text(value, max_length=160):
    return value.strip()[:max_length] if isinstance(value, str) else ""


def _city_label(value):
    city = _clean_text(value, 80)
    # A city name only; never return an address, URL, coordinates, or arbitrary provider object.
    return city if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,79}", city) else ""


def _date(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _provider_get(path, timeout=(2, 4)):
    # Paths are constructed locally from validated coarse coordinates or grid IDs.
    # Never follow a provider-supplied URL or redirect.
    global _provider_backoff_until
    now = time.monotonic()
    with _lock:
        while _provider_times and now - _provider_times[0] >= 60:
            _provider_times.popleft()
        if now < _provider_backoff_until or len(_provider_times) >= MAX_PROVIDER_REQUESTS_PER_MINUTE:
            raise ForecastUnavailable()
        _provider_times.append(now)
    response = requests.get(NWS_HOST + path, headers=NWS_HEADERS, timeout=timeout, allow_redirects=False)
    if response.status_code == 429:
        with _lock:
            _provider_backoff_until = max(_provider_backoff_until, time.monotonic() + ERROR_TTL)
    if response.status_code != 200:
        raise ForecastUnavailable()
    data = response.json()
    if not isinstance(data, dict):
        raise ForecastUnavailable()
    return data


def _cached(key, ttl, loader):
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached is not None and cached[0] > now:
            _cache.move_to_end(key)
            if cached[1] is None:
                raise ForecastUnavailable()
            return cached[1]
        if cached is not None:
            _cache.pop(key, None)
        if key in _inflight or len(_inflight) >= MAX_INFLIGHT:
            # The client gets a bounded unavailable state; do not pile up requests.
            raise ForecastUnavailable()
        _inflight.add(key)
    result = None
    try:
        result = loader()
        if result is None:
            raise ForecastUnavailable()
        return result
    except (ForecastUnavailable, requests.RequestException, TypeError, ValueError, KeyError):
        raise ForecastUnavailable()
    finally:
        with _lock:
            _inflight.discard(key)
            _cache[key] = (time.monotonic() + (ttl if result is not None else ERROR_TTL), result)
            _cache.move_to_end(key)
            while len(_cache) > MAX_CACHE:
                _cache.popitem(last=False)


def _grid_for_point(latitude, longitude):
    point = _provider_get(f"/points/{latitude:.1f},{longitude:.1f}").get("properties")
    if not isinstance(point, dict):
        raise ForecastUnavailable()
    office = point.get("gridId")
    x, y = point.get("gridX"), point.get("gridY")
    if not isinstance(office, str) or not re.fullmatch(r"[A-Z]{3}", office) or type(x) is not int or type(y) is not int or not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise ForecastUnavailable()
    relative = point.get("relativeLocation")
    place = relative.get("properties") if isinstance(relative, dict) else None
    city = _city_label(place.get("city")) if isinstance(place, dict) else ""
    return (office, x, y), city


def _wind_mph(value):
    # NWS forecast windSpeed is a bounded mph value/range. Do not parse arbitrary
    # provider strings, infer a zero reading, or introduce a new provider read.
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{1,3})(?:\s+to\s+(\d{1,3}))?\s+mph\s*", value, flags=re.I)
    if not match:
        return None
    low, high = int(match.group(1)), int(match.group(2) or match.group(1))
    if not 0 <= low <= high <= 150:
        return None
    return f"{low} mph" if low == high else f"{low}–{high} mph"


def _load_grid_forecast(grid):
    office, x, y = grid
    properties = _provider_get(f"/gridpoints/{office}/{x},{y}/forecast").get("properties")
    if not isinstance(properties, dict) or not isinstance(properties.get("periods"), list):
        raise ForecastUnavailable()
    periods = []
    for period in properties["periods"][:14]:
        if not isinstance(period, dict):
            continue
        start, end = _date(period.get("startTime")), _date(period.get("endTime"))
        if not start or not end or end <= start:
            continue
        temp = _number(period.get("temperature"), -150, 160)
        unit = period.get("temperatureUnit")
        if temp is not None:
            temp = round(temp * 9 / 5 + 32) if unit == "C" else round(temp) if unit == "F" else None
        description = _clean_text(period.get("shortForecast"))
        precipitation = period.get("probabilityOfPrecipitation")
        probability = _number(precipitation.get("value"), 0, 100) if isinstance(precipitation, dict) else None
        if temp is None and not description:
            continue
        periods.append({"name": _clean_text(period.get("name"), 80), "start": start.isoformat(), "end": end.isoformat(), "temp_f": temp,
                        "description": description, "precipitation_probability": round(probability) if probability is not None else None,
                        "wind_mph": _wind_mph(period.get("windSpeed")),
                        "is_daytime": period.get("isDaytime") if type(period.get("isDaytime")) is bool else None})
    if not periods:
        raise ForecastUnavailable()
    updated = _date(properties.get("updated") or properties.get("updateTime"))
    return {"periods": periods, "fetched_at": timezone.now().isoformat(), "issued_at": updated.isoformat() if updated else None}


def _load_hourly_moisture(grid):
    # NWS explicitly removed RH and dewpoint from 12-hour /forecast periods.
    # /forecast/hourly is the same free, coarse-grid source and has these fields.
    office, x, y = grid
    properties = _provider_get(f"/gridpoints/{office}/{x},{y}/forecast/hourly", timeout=(1, 2)).get("properties")
    if not isinstance(properties, dict) or not isinstance(properties.get("periods"), list):
        raise ForecastUnavailable()
    rows = []
    for period in properties["periods"][:8]:
        if not isinstance(period, dict):
            continue
        start, end = _date(period.get("startTime")), _date(period.get("endTime"))
        if not start or not end or end <= start or (end - start).total_seconds() > 3600:
            continue
        rh, dew = period.get("relativeHumidity"), period.get("dewpoint")
        humidity = _number(rh.get("value"), 0, 100) if isinstance(rh, dict) and rh.get("unitCode") == "wmoUnit:percent" else None
        dew_f = None
        if isinstance(dew, dict):
            if dew.get("unitCode") == "wmoUnit:degC":
                celsius = _number(dew.get("value"), -101, 71)
                if celsius is not None:
                    dew_f = _number(celsius * 9 / 5 + 32, -150, 160)
            elif dew.get("unitCode") == "wmoUnit:degF":
                dew_f = _number(dew.get("value"), -150, 160)
        if humidity is not None or dew_f is not None:
            rows.append({"start": start.isoformat(), "end": end.isoformat(),
                         "humidity_percent": round(humidity) if humidity is not None else None,
                         "dew_point_f": round(dew_f) if dew_f is not None else None})
    if not rows:
        raise ForecastUnavailable()
    return {"periods": rows, "fetched_at": timezone.now().isoformat()}


def _hourly_moisture(grid, deadline, allow_fetch=False):
    # Optional only: never delay a cached ordinary forecast with extra I/O.
    # Fetch on cold primary grids only, within the remaining request budget.
    key = ("hourly-moisture", *grid)
    with _lock:
        cached = _cache.get(key)
        checked = time.monotonic()
        # The hourly load usually finishes a little after the daily load.
        # Refresh near-expiry hourly data alongside the next cold daily grid,
        # not on a later cached Home request.
        if allow_fetch and checked < deadline and cached is not None and cached[1] is not None and cached[0] - checked <= 60:
            _cache.pop(key, None)
            cached = None
        result = cached[1] if cached is not None and cached[0] > checked else None
    try:
        if result is None:
            if not allow_fetch or time.monotonic() >= deadline:
                return None
            result = _cached(key, FORECAST_TTL, lambda: _load_hourly_moisture(grid))
        now = timezone.now()
        period = next((row for row in result["periods"] if _date(row["start"]) <= now < _date(row["end"])), None)
        return {**period, "fetched_at": result["fetched_at"]} if period else None
    except ForecastUnavailable:
        return None


CENSUS_PLACES = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Places_CouSub_ConCity_SubMCD/MapServer/4/query"
STATE_FIPS = {"AL":"01","AK":"02","AZ":"04","AR":"05","CA":"06","CO":"08","CT":"09","DE":"10","DC":"11","FL":"12","GA":"13","HI":"15","ID":"16","IL":"17","IN":"18","IA":"19","KS":"20","KY":"21","LA":"22","ME":"23","MD":"24","MA":"25","MI":"26","MN":"27","MS":"28","MO":"29","MT":"30","NE":"31","NV":"32","NH":"33","NJ":"34","NM":"35","NY":"36","NC":"37","ND":"38","OH":"39","OK":"40","OR":"41","PA":"42","RI":"44","SC":"45","SD":"46","TN":"47","TX":"48","UT":"49","VT":"50","VA":"51","WA":"53","WV":"54","WI":"55","WY":"56","ALABAMA":"01","ALASKA":"02","ARIZONA":"04","ARKANSAS":"05","CALIFORNIA":"06","COLORADO":"08","CONNECTICUT":"09","DELAWARE":"10","DISTRICT OF COLUMBIA":"11","FLORIDA":"12","GEORGIA":"13","HAWAII":"15","IDAHO":"16","ILLINOIS":"17","INDIANA":"18","IOWA":"19","KANSAS":"20","KENTUCKY":"21","LOUISIANA":"22","MAINE":"23","MARYLAND":"24","MASSACHUSETTS":"25","MICHIGAN":"26","MINNESOTA":"27","MISSISSIPPI":"28","MISSOURI":"29","MONTANA":"30","NEBRASKA":"31","NEVADA":"32","NEW HAMPSHIRE":"33","NEW JERSEY":"34","NEW MEXICO":"35","NEW YORK":"36","NORTH CAROLINA":"37","NORTH DAKOTA":"38","OHIO":"39","OKLAHOMA":"40","OREGON":"41","PENNSYLVANIA":"42","RHODE ISLAND":"44","SOUTH CAROLINA":"45","SOUTH DAKOTA":"46","TENNESSEE":"47","TEXAS":"48","UTAH":"49","VERMONT":"50","VIRGINIA":"51","WASHINGTON":"53","WEST VIRGINIA":"54","WISCONSIN":"55","WYOMING":"56"}

def _locality_point(city, state):
    city = " ".join(str(city or "").split()).upper()
    fips = STATE_FIPS.get(str(state or "").strip().upper())
    # Only coarse saved locality; strict allowlist prevents query injection.
    if not fips or not re.fullmatch(r"[A-Z][A-Z .'-]{0,79}", city):
        return None
    def load():
        now = time.monotonic()
        with _lock:
            while _provider_times and now - _provider_times[0] >= 60:
                _provider_times.popleft()
            if len(_provider_times) >= MAX_PROVIDER_REQUESTS_PER_MINUTE:
                raise ForecastUnavailable()
            _provider_times.append(now)
        query_city = city.replace("'", "''")
        response = requests.get(CENSUS_PLACES, params={"where": f"UPPER(BASENAME)='{query_city}' AND STATE='{fips}'",
            "outFields":"BASENAME,STATE,INTPTLAT,INTPTLON", "returnGeometry":"false", "resultRecordCount":2, "f":"json"},
            headers={"User-Agent":NWS_HEADERS["User-Agent"]}, timeout=(2,4), allow_redirects=False)
        if response.status_code != 200:
            raise ForecastUnavailable()
        features = response.json().get("features", [])
        if len(features) != 1:
            raise ForecastUnavailable()
        item = features[0].get("attributes", {})
        if str(item.get("BASENAME","")).upper() != city or item.get("STATE") != fips:
            raise ForecastUnavailable()
        lat = _number(item.get("INTPTLAT"), -90, 90)
        lon = _number(item.get("INTPTLON"), -180, 180)
        if lat is None or lon is None:
            raise ForecastUnavailable()
        return round(lat,1), round(lon,1), _city_label(item.get("BASENAME"))
    return _cached(("public-locality",city,fips), 24*60*60, load)


def _forecast(latitude, longitude, deadline):
    grid, city = _cached(("point", latitude, longitude), POINT_TTL, lambda: _grid_for_point(latitude, longitude))
    cold_grid = False
    def load_grid():
        nonlocal cold_grid
        cold_grid = True
        return _load_grid_forecast(grid)
    result = _cached(("grid", *grid), FORECAST_TTL, load_grid)
    now = timezone.now()
    upcoming = sorted((row for row in result["periods"] if _date(row["end"]) > now), key=lambda row: _date(row["start"]))[:14]
    period = upcoming[0] if upcoming else None
    if period is None:
        raise ForecastUnavailable()
    return {"available": True, "source": "NWS", "kind": "FORECAST", "location_type": "SAVED_HOME_COARSE",
            "forecast": period, "forecast_periods": upcoming, "hourly_moisture": _hourly_moisture(grid, deadline, allow_fetch=cold_grid), "location_city": city, "fetched_at": result["fetched_at"], "issued_at": result["issued_at"]}


def _weather_enabled(user):
    # Do not create defaults merely because a dashboard opens.
    identity = PersonalIdentity.objects.filter(user=user).only("use_current_for_weather").first()
    if identity is None or identity.use_current_for_weather is not True:
        return False
    settings = CustomerSettings.objects.filter(user=user).only("finance_profile").first()
    finance = settings.finance_profile if settings and isinstance(settings.finance_profile, dict) else {}
    for key in ("sync_assistant", "jarvis"):
        profile = finance.get(key)
        live = profile.get("live") if isinstance(profile, dict) else None
        if isinstance(live, dict) and live.get("weather_enabled") is False:
            return False
    return True


class HomeForecastAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Budget optional enrichment to avoid crowding the existing client timeout.
        hourly_deadline = time.monotonic() + 7
        if not _weather_enabled(request.user):
            return Response({"available": False, "reason": "DISPLAY_DISABLED"})
        home = UserLocation.objects.filter(user=request.user, kind=UserLocation.Kind.HOME).only("country", "latitude", "longitude", "city", "state").first()
        if home and str(home.country or "").upper() != "US":
            return Response({"available": False, "reason": "US_ONLY"})
        latitude = _number(home.latitude,-90,90) if home else None
        longitude = _number(home.longitude,-180,180) if home else None
        location_type = "SAVED_HOME_COARSE"
        city_label = ""
        try:
            if latitude is None or longitude is None:
                identity = PersonalIdentity.objects.filter(user=request.user).only("public_city","public_state").first()
                city = home.city if home else getattr(identity,"public_city","")
                state = home.state if home else getattr(identity,"public_state","")
                if not city or not state:
                    return Response({"available":False,"reason":"SAVED_COORDINATES_REQUIRED" if home else "SAVED_HOME_REQUIRED"})
                point = _locality_point(city,state)
                if point is None:
                    return Response({"available":False,"reason":"SAVED_COORDINATES_REQUIRED"})
                latitude,longitude,city_label = point
                location_type = "SAVED_HOME_CITY" if home else "SAVED_PROFILE_CITY"
            result = _forecast(round(latitude,1),round(longitude,1),hourly_deadline)
            # Exact verified Census place for city fallback; NWS nearest city for explicit coordinates.
            return Response({**result,"location_city":city_label or result["location_city"],"location_type":location_type}, headers={"Cache-Control":"private, no-store"})
        except ForecastUnavailable:
            return Response({"available":False,"reason":"FORECAST_UNAVAILABLE"})
