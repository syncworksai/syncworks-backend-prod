from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from user_accounts.permissions.god_mode import IsGodMode

from .finance_review_lab import LabError, preview


class HouseholdFinanceReviewLabView(APIView):
    """Founder-only stateless simulation; never queries or writes Finance."""
    permission_classes = [IsAuthenticated, IsGodMode]

    def _respond(self, request, payload):
        try:
            result = preview(payload)
        except LabError as error:
            return Response(
                {"detail": str(error), "source": "SYNTHETIC_HOUSEHOLD_FINANCE_LAB"},
                status=status.HTTP_403_FORBIDDEN if error.forbidden else status.HTTP_400_BAD_REQUEST,
                headers={"Cache-Control": "private, no-store"},
            )
        result["viewer_account_id"] = request.user.pk
        return Response(result, headers={"Cache-Control": "private, no-store"})

    def get(self, request):
        return self._respond(request, {"household": "home-demo", "viewer": "alex", "period": "daily", "events": []})

    def post(self, request):
        # POST is only a stateless preview of synthetic events, not a mutation.
        return self._respond(request, request.data)
