"""Secondary gate endpoints. Disabled unless dedicated server settings are provided."""
from django.views.decorators.debug import sensitive_post_parameters
from django.utils.decorators import method_decorator
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import AccessState


@method_decorator(sensitive_post_parameters(), name="dispatch")
class GateView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    http_method_names = ["post", "options"]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        response["Pragma"] = "no-cache"
        return response

    def post(self, request):
        if not services._eligible(request.user) or not request.auth:
            return Response({"detail": "Unavailable."}, status=404)
        if not isinstance(request.data, dict):
            return Response({"detail": "Invalid request."}, status=400)
        return self.perform(request.user.pk, request.auth.key, request.data)

    def perform(self, account_id, login, data):
        raise NotImplementedError


class GateStatus(GateView):
    def perform(self, account_id, login, data):
        enrolled = AccessState.objects.filter(account_id=account_id).exclude(pin_hash="").exists()
        return Response({"enrolled": enrolled})


class GateEnroll(GateView):
    def perform(self, account_id, login, data):
        if services.enroll(account_id, login, data.get("password"), data.get("pin")):
            return Response({"enrolled": True})
        return Response({"detail": "Access denied."}, status=403)


class GateUnlock(GateView):
    def perform(self, account_id, login, data):
        grant = services.unlock(account_id, login, data.get("pin"))
        if not grant:
            return Response({"detail": "Access denied."}, status=403)
        return Response({"grant": grant, "idle_seconds": 120})


class GateCheck(GateView):
    def perform(self, account_id, login, data):
        if not services.authorize(account_id, login, data.get("grant"), refresh=False):
            return Response({"detail": "Access denied."}, status=403)
        return Response({"authorized": True})


class GateLock(GateView):
    def perform(self, account_id, login, data):
        if not services.revoke(account_id, login):
            return Response({"detail": "Access denied."}, status=403)
        return Response(status=204)
