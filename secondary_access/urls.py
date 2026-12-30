from django.urls import path
from .views import GateStatus, GateEnroll, GateUnlock, GateCheck, GateLock

urlpatterns = [
    path("status/", GateStatus.as_view(), name="secondary-access-status"),
    path("enroll/", GateEnroll.as_view(), name="secondary-access-enroll"),
    path("unlock/", GateUnlock.as_view(), name="secondary-access-unlock"),
    path("check/", GateCheck.as_view(), name="secondary-access-check"),
    path("lock/", GateLock.as_view(), name="secondary-access-lock"),
]
