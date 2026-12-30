from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.services.business_commercial_policy import plan_review
from user_accounts.viewsets.ticket_conversations import _business_context


class BusinessCommercialPlanReviewAPIView(APIView):
    """Selected-business owner read-only pricing review, never checkout."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        business, _, _ = _business_context(request)
        if business.owner_id != request.user.id:
            raise PermissionDenied("Only the owner may review this business's commercial plans.")
        return Response(plan_review(business.pk))
