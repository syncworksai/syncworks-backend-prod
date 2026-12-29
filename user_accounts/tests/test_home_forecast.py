from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from user_accounts.models import CustomerSettings, PersonalIdentity, UserLocation
from user_accounts.views import home_forecast as nws


URL = "/api/v1/identity/home-forecast/"


def response(value, code=200):
    item = Mock(status_code=code)
    item.json.return_value = value
    return item


class HomeForecastTests(APITestCase):
    def setUp(self):
        with nws._lock:
            nws._cache.clear()
            nws._inflight.clear()
            nws._provider_times.clear()
            nws._provider_backoff_until = 0
        User = get_user_model()
        self.owner = User.objects.create_user(username="forecast-test-a", email="forecast-a@example.com", password="safe-password-123")
        self.other = User.objects.create_user(username="forecast-test-b", email="forecast-b@example.com", password="safe-password-123")
        PersonalIdentity.objects.filter(user__in=[self.owner, self.other]).delete()

    def home(self, user, country="US", latitude="38.912345", longitude="-77.012345"):
        PersonalIdentity.objects.update_or_create(user=user, defaults={"use_current_for_weather": True})
        return UserLocation.objects.create(user=user, kind=UserLocation.Kind.HOME, address_line1="Synthetic address only",
                                           country=country, latitude=latitude, longitude=longitude)

    def forecast_response(self, probability=40, wind="5 to 10 mph"):
        now = timezone.now()
        return response({"properties": {"updated": now.isoformat(), "periods": [
            {"name": "Today", "startTime": (now-timedelta(minutes=1)).isoformat(),
             "endTime": (now+timedelta(hours=4)).isoformat(), "temperature": 62, "temperatureUnit": "F",
             "shortForecast": "Partly Cloudy", "windSpeed": wind, "probabilityOfPrecipitation": {"value": probability}}
        ]}})

    def hourly_response(self, humidity=63, dewpoint=-5, humidity_unit="wmoUnit:percent", dew_unit="wmoUnit:degC"):
        now = timezone.now()
        return response({"properties": {"periods": [
            {"startTime": (now-timedelta(minutes=5)).isoformat(), "endTime": (now+timedelta(minutes=55)).isoformat(),
             "relativeHumidity": {"value": humidity, "unitCode": humidity_unit},
             "dewpoint": {"value": dewpoint, "unitCode": dew_unit}}
        ]}})

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_saved_profile_city_fallback_is_exact_coarse_and_no_settings_write(self, get):
        identity=PersonalIdentity.objects.create(user=self.owner,public_city="Montgomery",public_state="AL")
        get.side_effect=[
            response({"features":[{"attributes":{"BASENAME":"Montgomery","STATE":"01","INTPTLAT":"+32.35","INTPTLON":"-86.28"}}]}),
            response({"properties":{"gridId":"BMX","gridX":90,"gridY":80,"relativeLocation":{"properties":{"city":"Different nearby city"}}}}),
            self.forecast_response(),
            self.hourly_response(),
        ]
        self.client.force_authenticate(self.owner)
        result=self.client.get(URL)
        self.assertTrue(result.data["available"],result.data)
        self.assertEqual(result.data["location_type"],"SAVED_PROFILE_CITY")
        self.assertEqual(result.data["location_city"],"Montgomery")
        self.assertEqual(get.call_args_list[0].args[0],nws.CENSUS_PLACES)
        self.assertIn("MONTGOMERY",get.call_args_list[0].kwargs["params"]["where"])
        self.assertNotIn("Authorization",get.call_args_list[0].kwargs["headers"])
        self.assertEqual(get.call_args_list[1].args[0],"https://api.weather.gov/points/32.4,-86.3")
        self.assertFalse(UserLocation.objects.filter(user=self.owner).exists())
        identity.refresh_from_db()
        self.assertEqual(identity.public_city,"Montgomery")
        self.assertEqual(self.client.get(URL).data,result.data)
        self.assertEqual(get.call_count,4)

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_authenticated_saved_home_only_and_shared_public_cache(self, get):
        home = self.home(self.owner)
        home.city = "Unrelated saved city"
        home.save(update_fields=["city"])
        self.home(self.other, latitude="38.923459", longitude="-77.031234")
        get.side_effect = [
            response({"properties": {"gridId": "LWX", "gridX": 90, "gridY": 80, "forecast": "https://unexpected.invalid/private", "relativeLocation":{"properties":{"city":"Washington"}}}}),
            self.forecast_response(),
            self.hourly_response(),
        ]
        self.client.force_authenticate(self.owner)
        first = self.client.get(URL, {"latitude": "0", "longitude": "0"})
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.data["available"])
        self.assertEqual(first.data["source"], "NWS")
        self.assertEqual(first.data["kind"], "FORECAST")
        self.assertEqual(first.data["location_city"], "Washington")
        self.assertNotIn("Unrelated saved city", str(first.data))
        self.assertEqual(first.data["forecast"]["temp_f"], 62)
        self.assertEqual(first.data["forecast"]["precipitation_probability"], 40)
        self.assertEqual(first.data["forecast"]["wind_mph"], "5–10 mph")
        self.assertEqual(first.data["hourly_moisture"]["humidity_percent"], 63)
        self.assertEqual(first.data["hourly_moisture"]["dew_point_f"], 23)
        self.assertNotIn("latitude", str(first.data))
        self.assertNotIn("Synthetic address", str(first.data))
        self.assertEqual(get.call_args_list[0].args[0], "https://api.weather.gov/points/38.9,-77.0")
        self.assertEqual(get.call_args_list[1].args[0], "https://api.weather.gov/gridpoints/LWX/90,80/forecast")
        self.assertEqual(get.call_args_list[2].args[0], "https://api.weather.gov/gridpoints/LWX/90,80/forecast/hourly")
        for index, call in enumerate(get.call_args_list):
            self.assertEqual(call.kwargs["allow_redirects"], False)
            self.assertEqual(call.kwargs["timeout"], (1, 2) if index == 2 else (2, 4))
            self.assertNotIn("Authorization", call.kwargs["headers"])
            self.assertIn("SyncWorks", call.kwargs["headers"]["User-Agent"])
        self.client.force_authenticate(self.other)
        other = self.client.get(URL)
        self.assertEqual(other.data, first.data)
        self.assertEqual(get.call_count, 3)

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_no_provisioning_or_provider_read_for_missing_disabled_foreign_or_no_coordinates(self, get):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(URL).data["reason"], "DISPLAY_DISABLED")
        self.assertFalse(PersonalIdentity.objects.filter(user=self.owner).exists())
        self.home(self.other)
        PersonalIdentity.objects.create(user=self.owner)
        self.assertEqual(self.client.get(URL).data["reason"], "SAVED_HOME_REQUIRED")
        home = self.home(self.owner, country="CA")
        self.assertEqual(self.client.get(URL).data["reason"], "US_ONLY")
        home.country = "US"
        home.latitude = None
        home.save(update_fields=["country", "latitude"])
        self.assertEqual(self.client.get(URL).data["reason"], "SAVED_COORDINATES_REQUIRED")
        home.latitude = "38.912345"
        home.save(update_fields=["latitude"])
        PersonalIdentity.objects.filter(user=self.owner).update(use_current_for_weather=False)
        self.assertEqual(self.client.get(URL).data["reason"], "DISPLAY_DISABLED")
        PersonalIdentity.objects.filter(user=self.owner).update(use_current_for_weather=True)
        CustomerSettings.objects.update_or_create(user=self.owner, defaults={"finance_profile": {"sync_assistant": {"live": {"weather_enabled": False}}}})
        self.assertEqual(self.client.get(URL).data["reason"], "DISPLAY_DISABLED")
        get.assert_not_called()

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_invalid_grid_and_rate_limit_fail_closed_without_paid_fallback(self, get):
        self.home(self.owner)
        self.client.force_authenticate(self.owner)
        get.return_value = response({"properties": {"gridId": "../", "gridX": 90, "gridY": 80}})
        self.assertEqual(self.client.get(URL).data, {"available": False, "reason": "FORECAST_UNAVAILABLE"})
        self.assertEqual(self.client.get(URL).data["reason"], "FORECAST_UNAVAILABLE")
        self.assertEqual(get.call_count, 1)
        with nws._lock:
            nws._cache.clear()
        get.return_value = response({}, code=429)
        self.assertEqual(self.client.get(URL).data["reason"], "FORECAST_UNAVAILABLE")
        self.assertEqual(get.call_count, 2)
        self.home(self.other, latitude="40.1", longitude="-74.1")
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(URL).data["reason"], "FORECAST_UNAVAILABLE")
        self.assertEqual(get.call_count, 2)

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_missing_probability_is_not_zero(self, get):
        self.home(self.owner)
        self.client.force_authenticate(self.owner)
        get.side_effect = [response({"properties": {"gridId": "LWX", "gridX": 90, "gridY": 80}}), self.forecast_response(None), self.hourly_response(None, None)]
        result = self.client.get(URL).data
        self.assertIsNone(result["forecast"]["precipitation_probability"])
        self.assertEqual(result["location_city"], "")
        self.assertIsNone(result["hourly_moisture"])

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_hourly_moisture_optional_and_failure_cached(self, get):
        self.home(self.owner)
        self.client.force_authenticate(self.owner)
        get.side_effect = [response({"properties": {"gridId": "LWX", "gridX": 90, "gridY": 80}}), self.forecast_response(), response({}, code=503)]
        first = self.client.get(URL).data
        self.assertTrue(first["available"])
        self.assertIsNone(first["hourly_moisture"])
        self.assertEqual(self.client.get(URL).data, first)
        self.assertEqual(get.call_count, 3)

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_hourly_moisture_partial_data_and_valid_units(self, get):
        self.home(self.owner)
        self.client.force_authenticate(self.owner)
        get.side_effect = [response({"properties": {"gridId": "LWX", "gridX": 90, "gridY": 80}}), self.forecast_response(),
                           self.hourly_response(0, 32, humidity_unit="bad", dew_unit="wmoUnit:degF")]
        data = self.client.get(URL).data
        self.assertTrue(data["available"])
        self.assertIsNone(data["hourly_moisture"]["humidity_percent"])
        self.assertEqual(data["hourly_moisture"]["dew_point_f"], 32)
        group = ("LWX", 90, 80)
        with nws._lock:
            nws._cache.pop(("hourly-moisture", *group))
        get.side_effect = [self.forecast_response(), self.hourly_response(0, 0)]
        # A cached primary forecast never triggers an extra network request.
        self.assertIsNone(self.client.get(URL).data["hourly_moisture"])
        self.assertEqual(get.call_count, 3)
        with nws._lock:
            nws._cache.pop(("grid", *group))
        actual = self.client.get(URL).data["hourly_moisture"]
        self.assertEqual(actual["humidity_percent"], 0)
        self.assertEqual(actual["dew_point_f"], 32)

    @patch("user_accounts.views.home_forecast.requests.get")
    def test_future_hour_does_not_imply_current_hourly_values(self, get):
        self.home(self.owner)
        self.client.force_authenticate(self.owner)
        future = timezone.now() + timedelta(hours=2)
        get.side_effect = [response({"properties": {"gridId": "LWX", "gridX": 90, "gridY": 80}}), self.forecast_response(),
            response({"properties": {"periods": [{"startTime": future.isoformat(), "endTime": (future+timedelta(hours=1)).isoformat(),
                "relativeHumidity": {"unitCode": "wmoUnit:percent", "value": 95}}]}})]
        result = self.client.get(URL).data
        self.assertTrue(result["available"])
        self.assertIsNone(result["hourly_moisture"])


    @patch("user_accounts.views.home_forecast.requests.get")
    def test_seven_day_periods_reuse_cached_grid_and_explicit_day_night(self, get):
        self.home(self.owner)
        now=timezone.now().replace(minute=0, second=0, microsecond=0)
        rows=[]
        for i in range(14):
            start=now+timedelta(hours=12*i-1)
            rows.append({"name": "Synthetic day" if i % 2 == 0 else "Synthetic night",
                         "startTime": start.isoformat(), "endTime": (start+timedelta(hours=12)).isoformat(),
                         "temperature": 70-i, "temperatureUnit": "F", "isDaytime": i % 2 == 0,
                         "shortForecast": "Cloudy", "windSpeed": "5 mph",
                         "probabilityOfPrecipitation": {"value": 0}})
        rows[1]["isDaytime"]="false"
        rows.append({**rows[-1], "name": "Outside provider bound"})
        get.side_effect=[response({"properties":{"gridId":"LWX","gridX":90,"gridY":80}}),
                         response({"properties":{"updated":now.isoformat(),"periods":rows}}),self.hourly_response()]
        self.client.force_authenticate(self.owner)
        first=self.client.get(URL).data
        self.assertTrue(first["available"], first)
        self.assertEqual(len(first["forecast_periods"]),14)
        self.assertEqual(first["forecast"],first["forecast_periods"][0])
        self.assertIs(first["forecast_periods"][0]["is_daytime"],True)
        self.assertIsNone(first["forecast_periods"][1]["is_daytime"])
        self.assertIs(first["forecast_periods"][3]["is_daytime"],False)
        self.assertEqual(first["forecast_periods"][0]["precipitation_probability"],0)
        self.assertEqual(first["forecast_periods"][0]["wind_mph"],"5 mph")
        self.assertNotIn("latitude",str(first))
        self.assertEqual(self.client.get(URL).data,first)
        self.assertEqual(get.call_count,3)

    def test_wind_speed_validation(self):
        for raw, expected in (("0 mph", "0 mph"), ("12 mph", "12 mph"), ("5 to 10 mph", "5–10 mph"), ("8 to 8 mph", "8 mph")):
            self.assertEqual(nws._wind_mph(raw), expected)
        for raw in (None, 2, "5 knots", "50 to 3 mph", "151 mph", "Windy", "6 mph<script>"):
            self.assertIsNone(nws._wind_mph(raw))

    def test_hourly_deadline_skips_optional_provider(self):
        self.assertIsNone(nws._hourly_moisture(("LWX", 90, 80), -1, allow_fetch=True))

    def test_city_label_rejects_coordinate_or_street_like_provider_values(self):
        for value in (None, {"city":"Town"}, "123 Main St", "32.4,-86.3", "https://private.example"):
            self.assertEqual(nws._city_label(value), "")
        self.assertEqual(nws._city_label("St. Louis"), "St. Louis")

    def test_cache_bounded_and_inflight_deduped(self):
        with nws._lock:
            nws._inflight.add(("point", 1, 2))
        with self.assertRaises(nws.ForecastUnavailable):
            nws._cached(("point", 1, 2), 10, lambda: self.fail("duplicate loader"))
        for i in range(nws.MAX_CACHE + 12):
            nws._cached(("public", i), 60, lambda: {"value": i})
        self.assertEqual(len(nws._cache), nws.MAX_CACHE)

    def test_anonymous_denied(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(URL).status_code, (401, 403))
