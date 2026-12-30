"""Disabled account-authenticated address lookup contract, not an adapter."""
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.services.address_search_policy import config


class AddressSearchConfigAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(config(), headers={"Cache-Control": "private, no-store"})


class AddressSearchAPIView(APIView):
    permission_classes = [IsAuthenticated]
    # Never parse or inspect a possibly sensitive body while unavailable.
    parser_classes = []

    def post(self, request):
        return Response({
            "code": "ADDRESS_LOOKUP_UNAVAILABLE",
            "detail": "Address lookup is unavailable. Enter the address manually.",
        }, status=503, headers={"Cache-Control": "private, no-store"})
