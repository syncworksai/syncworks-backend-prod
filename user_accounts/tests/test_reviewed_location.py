from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TransactionTestCase, SimpleTestCase, skipUnlessDBFeature
from rest_framework.test import APITestCase, APIClient

from user_accounts.models import CustomerSettings, UserLocation
from user_accounts.services.saved_location_review import reviewed_location, normalized_address_key

URL = "/api/v1/identity/locations/save-reviewed/"
LOCATIONS = "/api/v1/identity/locations/"


def payload(**changes):
    return dict({"reuse_existing":True,"kind":"SAVED","label":"Gym fixture",
                 "address_line1":"101 Fictional Road","address_line2":"",
                 "city":"Montgomery","state":"AL","postal_code":"36117",
                 "country":"US","is_default_service":False},**changes)


class ReviewedLocationPureTests(SimpleTestCase):
    def test_strict_complete_shape_and_normalized_exact_key(self):
        clean=reviewed_location(payload(state="al"))
        self.assertEqual(clean["state"],"AL")
        self.assertEqual(normalized_address_key(clean),normalized_address_key(reviewed_location(payload(address_line1=" 101  fictional road ",city="montgomery"))))
        self.assertNotEqual(normalized_address_key(clean),normalized_address_key(reviewed_location(payload(address_line2="Unit 2"))))
        self.assertNotEqual(normalized_address_key(clean),normalized_address_key(reviewed_location(payload(postal_code="36118"))))
        self.assertIsNone(normalized_address_key(dict(clean,postal_code="36117-1234")))
        for invalid in ({"kind":"HOME"},{"kind":"WORK"},{"is_default_service":True},{"is_default_service":0},{"reuse_existing":1},{"reuse_existing":False},{"latitude":0},{"longitude":None},{"provider":"test"},{"user_id":2},{"label":""},{"label":"x"*81},{"address_line1":""},{"address_line1":"line\nbreak"},{"address_line2":"x"*121},{"city":""},{"state":"XX"},{"state":"Alabama"},{"postal_code":"36117-1234"},{"postal_code":"１２３４５"},{"country":"CA"}):
            with self.subTest(field=tuple(invalid)),self.assertRaises(ValueError):
                reviewed_location(payload(**invalid))


class ReviewedLocationAPITests(APITestCase):
    def setUp(self):
        User=get_user_model()
        self.owner=User.objects.create_user(username="reviewed-location-a")
        self.other=User.objects.create_user(username="reviewed-location-b")
        self.client.force_authenticate(self.owner)

    def test_create_explicit_only_no_geocoder_or_legacy_default_mutation(self):
        legacy_before=list(CustomerSettings.objects.filter(user=self.owner).values("default_address","default_zip","updated_at"))
        with patch("socket.socket.connect",side_effect=AssertionError("network forbidden")),patch("socket.getaddrinfo",side_effect=AssertionError("DNS forbidden")):
            result=self.client.post(URL,payload(),format="json")
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(result.data["kind"],"SAVED")
        self.assertEqual(result.data["label"],"Gym fixture")
        self.assertFalse(result.data["is_default_service"])
        self.assertNotIn("latitude",result.data);self.assertNotIn("longitude",result.data)
        row=UserLocation.objects.get(pk=result.data["id"])
        self.assertIsNone(row.latitude);self.assertIsNone(row.longitude)
        self.assertIn("no-store",result["Cache-Control"])
        self.assertEqual(list(CustomerSettings.objects.filter(user=self.owner).values("default_address","default_zip","updated_at")),legacy_before)
        self.assertEqual(UserLocation.objects.filter(user=self.owner).count(),1)

    def test_matching_home_work_or_saved_returned_without_overwrite(self):
        for kind,label,street in (("HOME","Original Home","1 Home fixture"),("WORK","Original Work","2 Work fixture"),("SAVED","Original label","3 Saved fixture")):
            row=UserLocation.objects.create(user=self.owner,kind=kind,label=label,address_line1=street,city="Montgomery",state="AL",postal_code="36117",country="US",is_default_service=kind=="HOME",latitude=1,longitude=2)
            updated=row.updated_at
            result=self.client.post(URL,payload(address_line1=street.lower(),label="Different label"),format="json")
            self.assertEqual(result.status_code,200,result.data)
            self.assertEqual(result.data["id"],row.id)
            self.assertEqual(result.data["label"],label)
            self.assertNotIn("latitude",result.data);self.assertNotIn("longitude",result.data)
            row.refresh_from_db()
            self.assertEqual(row.updated_at,updated)
            self.assertEqual(float(row.latitude),1.0);self.assertEqual(float(row.longitude),2.0)
            self.assertEqual(row.kind,kind)
            self.assertEqual(row.is_default_service,kind=="HOME")
        self.assertEqual(UserLocation.objects.filter(user=self.owner).count(),3)

    def test_duplicate_replay_remains_exact_and_preserves_units(self):
        first=self.client.post(URL,payload(address_line2="Unit 2"),format="json")
        duplicate=self.client.post(URL,payload(address_line1=" 101  fictional ROAD ",address_line2="unit 2",city="MONTGOMERY",state="al",label="Other name"),format="json")
        self.assertEqual(duplicate.status_code,200,duplicate.data)
        self.assertEqual(duplicate.data["id"],first.data["id"])
        self.assertEqual(duplicate.data["label"],"Gym fixture")
        different=self.client.post(URL,payload(address_line2="Unit 3"),format="json")
        self.assertEqual(different.status_code,201)
        self.assertNotEqual(different.data["id"],first.data["id"])
        self.assertEqual(UserLocation.objects.filter(user=self.owner).count(),2)

    def test_owner_boundary_and_no_implicit_save_or_change(self):
        existing=UserLocation.objects.create(user=self.other,kind="SAVED",label="Other private",address_line1="101 Fictional Road",city="Montgomery",state="AL",postal_code="36117")
        r=self.client.post(URL,payload(),format="json")
        self.assertEqual(r.status_code,201)
        self.assertNotEqual(r.data["id"],existing.id)
        self.assertNotIn(existing.id,[item["id"] for item in self.client.get(LOCATIONS).data])
        self.assertEqual(self.client.patch(f"{LOCATIONS}{existing.id}/",{"label":"changed"},format="json").status_code,404)
        self.assertEqual(self.client.delete(f"{LOCATIONS}{existing.id}/").status_code,204)
        existing.refresh_from_db();self.assertEqual(existing.label,"Other private")
        self.client.force_authenticate(None)
        self.assertIn(self.client.post(URL,payload(),format="json").status_code,(401,403))
        self.assertEqual(UserLocation.objects.count(),2)

    def test_invalid_or_extra_fields_do_not_create(self):
        for changes in ({"kind":"HOME"},{"is_default_service":True},{"latitude":None},{"label":""},{"postal_code":"bad"},{"city":""},{"address_line2":None},{"reuse_existing":False}):
            self.assertEqual(self.client.post(URL,payload(**changes),format="json").status_code,400)
        self.assertFalse(UserLocation.objects.exists())

    def test_legacy_home_default_behavior_retained(self):
        home=self.client.post(LOCATIONS,{"kind":"HOME","label":"Home fixture","address_line1":"First Home","postal_code":"36117"},format="json")
        self.assertEqual(home.status_code,201)
        self.assertTrue(home.data["is_default_service"])
        legacy=self.client.post(LOCATIONS,{"kind":"HOME","label":"New Home","address_line1":"Second Home","postal_code":"36118"},format="json")
        self.assertEqual(legacy.status_code,201)
        self.assertEqual(UserLocation.objects.get(pk=home.data["id"]).kind,"SAVED")
        self.assertTrue(UserLocation.objects.get(pk=legacy.data["id"]).is_default_service)
        self.assertEqual(CustomerSettings.objects.get(user=self.owner).default_zip,"36118")
        patch_result=self.client.patch(f"{LOCATIONS}{legacy.data['id']}/",{"label":"Updated"},format="json")
        self.assertEqual(patch_result.status_code,200)
        self.assertEqual(self.client.delete(f"{LOCATIONS}{legacy.data['id']}/").status_code,204)


@skipUnlessDBFeature("has_select_for_update")
class ReviewedLocationRaceTests(TransactionTestCase):
    def test_concurrent_reviewed_save_same_owner_one_row(self):
        user=get_user_model().objects.create_user(username="reviewed-location-race")
        barrier=Barrier(2)
        def save(label):
            close_old_connections()
            try:
                owner=get_user_model().objects.get(pk=user.pk)
                client=APIClient();client.force_authenticate(owner)
                barrier.wait(timeout=10)
                result=client.post(URL,payload(label=label),format="json")
                return (result.status_code,result.data["id"],result.data["label"])
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(save,"first fixture");b=pool.submit(save,"second fixture")
            x,y=a.result(timeout=20),b.result(timeout=20)
        self.assertEqual(sorted((x[0],y[0])),[200,201])
        self.assertEqual(x[1:],y[1:])
        self.assertEqual(UserLocation.objects.filter(user=user).count(),1)
