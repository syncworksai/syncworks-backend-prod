from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from user_accounts.services.address_search_policy import config, normalized_addresses, reviewed_request


class AddressSearchContractTests(APITestCase):
    CONFIG = "/api/v1/identity/address-search/config/"
    SEARCH = "/api/v1/identity/address-search/"

    def test_anonymous_denied(self):
        self.assertIn(self.client.get(self.CONFIG).status_code, (401, 403))
        self.assertIn(self.client.post(self.SEARCH, {}, format="json").status_code, (401, 403))

    @override_settings(DEBUG=False)
    def test_unconditionally_held_without_provisioned_scope_even_with_synthetic_environment(self):
        user = get_user_model().objects.create_user(username="address-contract-fixture")
        self.client.force_authenticate(user)
        with patch.dict("os.environ", {"GEOAPIFY_ADDRESS_ACTIVATION":"approved-v1","RENDER":"true","IS_PULL_REQUEST":"false", "RENDER_SERVICE_TYPE":"web","RENDER_SERVICE_ID":"srv-fixture12345","GEOAPIFY_CANONICAL_SERVICE_ID":"srv-fixture12345","GEOAPIFY_DATABASE_BINDING":"a"*64,"GEOAPIFY_SCOPE_SECRET":"b"*64,"GEOAPIFY_API_KEY":"synthetic_fixture_not_a_key"}), patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")):
            response = self.client.get(self.CONFIG)
            self.assertEqual(response.data, config())
            self.assertFalse(response.data["enabled"])
            self.assertIn("no-store", response["Cache-Control"])
            for data in ({"query": "Fictional address", "consent": True}, {"query": "Secret fixture", "gps": [1,2]}, {}):
                result = self.client.post(self.SEARCH, data, format="json")
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.data, {"code": "ADDRESS_LOOKUP_UNAVAILABLE", "detail": "Address lookup is unavailable. Enter the address manually."})
                self.assertIn("no-store", result["Cache-Control"])
                self.assertNotIn(b"fixture", result.content)
            self.assertEqual(self.client.generic("POST", self.SEARCH, b"{bad json", content_type="application/json").status_code, 503)


class AddressSearchPurePolicyTests(SimpleTestCase):
    def valid(self, **overrides):
        return dict({"query":"100 Fictional", "city":"Montgomery", "state":"AL",
                     "postal_code":"36117", "consent":True, "request_id":str(uuid4())}, **overrides)

    def test_explicit_manual_address_only(self):
        self.assertEqual(reviewed_request(self.valid())["state"], "AL")
        self.assertEqual(reviewed_request(self.valid(city="",state="",postal_code=""))["city"], "")
        for override in ({"consent":False}, {"consent":1}, {"query":"abc"}, {"query":"x"*121}, {"query":"hello\nworld"},
                         {"city":"Montgomery","state":""}, {"state":"XX"}, {"postal_code":"36117-0000"},
                         {"purpose":"medical"}, {"lat":0}, {"user_id":1}, {"request_id":"not-id"}):
            with self.subTest(field=tuple(override)), self.assertRaises(ValueError):
                reviewed_request(self.valid(**override))

    def test_projection_bounded_deduplicated_and_minimal(self):
        raw = {"country_code":"us", "result_type":"building", "housenumber":"100", "street":"Fictional Road",
               "city":"Montgomery", "state_code":"AL", "postcode":"36117", "lat":0, "lon":0,
               "formatted":"untrusted", "place_id":"private", "datasource":{"sourcename":"openstreetmap"}}
        payload = {"results":[raw,raw,dict(raw,country_code="ca"),dict(raw,result_type="city"),dict(raw,postcode="bad"),
                              dict(raw,datasource={"sourcename":"unknown"})]+[dict(raw,housenumber=str(i)) for i in range(10)]}
        result = normalized_addresses(payload)
        self.assertEqual(len(result),5)
        self.assertEqual(result[0]["formatted_address"],"100 Fictional Road, Montgomery, AL 36117")
        self.assertEqual(len({row["formatted_address"] for row in result}),5)
        self.assertEqual(set(result[0]),{"address_line1","city","state","postal_code","country","formatted_address","data_attribution","data_attribution_url"})
        self.assertEqual(normalized_addresses({"results":[None,dict(raw,street="")]}),[])
