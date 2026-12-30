"""Authenticated address lookup. Unavailable unless all server gates pass."""
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.services.address_search_policy import config
from user_accounts.services.address_search_quota import ready, LookupReplay, LookupLimit, LookupUnavailable
from user_accounts.services.address_search_adapter import lookup

HEADERS = {"Cache-Control": "private, no-store"}


def unavailable():
    return Response({"code":"ADDRESS_LOOKUP_UNAVAILABLE","detail":"Address lookup is unavailable. Enter the address manually."},status=503,headers=HEADERS)


class AddressSearchConfigAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        payload = config()
        if ready():
            payload.update(enabled=True, status="READY", typeahead_allowed=False)
        return Response(payload, headers=HEADERS)


class AddressSearchAPIView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def post(self, request):
        # Do not parse even a malformed body while held.
        if not ready():
            return unavailable()
        try:
            length = request.META.get("CONTENT_LENGTH", "")
            if not isinstance(length, str) or not length.isascii() or not length.isdigit() or not 1 <= int(length) <= 2048:
                raise ValueError()
            return Response(lookup(request, request.data), headers=HEADERS)
        except LookupReplay:
            return Response({"code":"ADDRESS_LOOKUP_REPLAY","detail":"Start a new search or enter the address manually."},status=409,headers=HEADERS)
        except LookupLimit:
            return Response({"code":"ADDRESS_LOOKUP_LIMIT","detail":"Address lookup limit reached. Enter the address manually."},status=429,headers={**HEADERS,"Retry-After":"900"})
        except ValueError:
            return Response({"code":"ADDRESS_LOOKUP_INVALID","detail":"Enter an address and confirm external lookup."},status=400,headers=HEADERS)
        except Exception:
            return unavailable()
