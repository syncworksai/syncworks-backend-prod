from django.urls import path

from user_accounts.views.address_search import AddressSearchAPIView, AddressSearchConfigAPIView
from user_accounts.views.context_router import ContextLocationRouterAPIView
from user_accounts.views.identity import (
    BusinessTrustAPIView,
    CurrentLocationContextAPIView,
    IdentityLocationDetailAPIView,
    IdentityLocationsAPIView,
    IdentityProfileAPIView,
)
from user_accounts.views.identity_admin import (
    PlatformBusinessTrustAPIView,
    PlatformBusinessVerificationQueueAPIView,
)
from user_accounts.views.home_forecast import HomeForecastAPIView
from user_accounts.views.live_context import LiveTrafficAPIView, LiveWeatherAPIView, MapPreviewAPIView
from user_accounts.views.local_discovery import LocalDiscoveryAPIView
from user_accounts.views.location_context import ReverseCurrentLocationAPIView

urlpatterns = [
    path("address-search/config/", AddressSearchConfigAPIView.as_view(), name="identity-address-search-config"),
    path("address-search/", AddressSearchAPIView.as_view(), name="identity-address-search"),
    path("profile/", IdentityProfileAPIView.as_view(), name="identity-profile"),
    path("locations/", IdentityLocationsAPIView.as_view(), name="identity-locations"),
    path("locations/<int:location_id>/", IdentityLocationDetailAPIView.as_view(), name="identity-location-detail"),
    path("current-location/", CurrentLocationContextAPIView.as_view(), name="identity-current-location"),
    path("current-location/resolve/", ReverseCurrentLocationAPIView.as_view(), name="identity-current-location-resolve"),
    path("context-location/", ContextLocationRouterAPIView.as_view(), name="identity-context-location"),
    path("discover/", LocalDiscoveryAPIView.as_view(), name="identity-local-discovery"),
    path("home-forecast/", HomeForecastAPIView.as_view(), name="identity-home-forecast"),
    path("live-weather/", LiveWeatherAPIView.as_view(), name="identity-live-weather"),
    path("live-traffic/", LiveTrafficAPIView.as_view(), name="identity-live-traffic"),
    path("map-preview/", MapPreviewAPIView.as_view(), name="identity-map-preview"),
    path("businesses/<int:business_id>/trust/", BusinessTrustAPIView.as_view(), name="identity-business-trust"),
    path("platform/verifications/", PlatformBusinessVerificationQueueAPIView.as_view(), name="identity-platform-verification-queue"),
    path("platform/businesses/<int:business_id>/trust/", PlatformBusinessTrustAPIView.as_view(), name="identity-platform-business-trust"),
]
