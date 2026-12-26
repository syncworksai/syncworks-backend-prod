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


def _date(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _provider_get(path):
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
    response = requests.get(NWS_HOST + path, headers=NWS_HEADERS, timeout=(2, 4), allow_redirects=False)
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
    return office, x, y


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
                        "description": description, "precipitation_probability": round(probability) if probability is not None else None})
    if not periods:
        raise ForecastUnavailable()
    updated = _date(properties.get("updated") or properties.get("updateTime"))
    return {"periods": periods, "fetched_at": timezone.now().isoformat(), "issued_at": updated.isoformat() if updated else None}


def _forecast(latitude, longitude):
    grid = _cached(("point", latitude, longitude), POINT_TTL, lambda: _grid_for_point(latitude, longitude))
    result = _cached(("grid", *grid), FORECAST_TTL, lambda: _load_grid_forecast(grid))
    now = timezone.now()
    period = next((row for row in result["periods"] if _date(row["end"]) > now), None)
    if period is None:
        raise ForecastUnavailable()
    return {"available": True, "source": "NWS", "kind": "FORECAST", "location_type": "SAVED_HOME_COARSE",
            "forecast": period, "fetched_at": result["fetched_at"], "issued_at": result["issued_at"]}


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
        if not _weather_enabled(request.user):
            return Response({"available": False, "reason": "DISPLAY_DISABLED"})
        home = UserLocation.objects.filter(user=request.user, kind=UserLocation.Kind.HOME).only("country", "latitude", "longitude").first()
        if not home:
            return Response({"available": False, "reason": "SAVED_HOME_REQUIRED"})
        if str(home.country or "").upper() != "US":
            return Response({"available": False, "reason": "US_ONLY"})
        latitude, longitude = _number(home.latitude, -90, 90), _number(home.longitude, -180, 180)
        if latitude is None or longitude is None:
            return Response({"available": False, "reason": "SAVED_COORDINATES_REQUIRED"})
        # Rounded to approximately ten-kilometer resolution. No address, identity,
        # token, precise GPS, or user-controlled host is transmitted to NWS.
        try:
            return Response(_forecast(round(latitude, 1), round(longitude, 1)))
        except ForecastUnavailable:
            return Response({"available": False, "reason": "FORECAST_UNAVAILABLE"})
