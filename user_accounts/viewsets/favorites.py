from __future__ import annotations

from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from user_accounts.models import FavoriteBusiness, Business, ServiceCategory
from user_accounts.services.tickets import concierge_saved_business_coverage
from user_accounts.services.zip_territory import valid_zip5, protected_passenger_service
from user_accounts.serializers.favorites import (
    FavoriteBusinessSerializer,
    FavoriteBusinessClaimSerializer,
)


class MeFavoriteBusinessViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    Me-scoped saved businesses.

    Routes:
      GET    /me/favorites/businesses/
      POST   /me/favorites/businesses/          { business_id, nickname? }
      POST   /me/favorites/businesses/claim/    { code, nickname? }
      DELETE /me/favorites/businesses/<id>/
    """
    serializer_class = FavoriteBusinessSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            FavoriteBusiness.objects.filter(customer=self.request.user)
            .select_related("business")
            .order_by("-created_at")
        )

    def create(self, request, *args, **kwargs):
        ser = FavoriteBusinessSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        business = ser.validated_data["business"]
        nickname = ser.validated_data.get("nickname", "") or ""

        obj, created = FavoriteBusiness.objects.get_or_create(
            customer=request.user,
            business=business,
            defaults={"nickname": nickname},
        )
        if not created and nickname and obj.nickname != nickname:
            obj.nickname = nickname
            obj.save(update_fields=["nickname"])

        return Response(FavoriteBusinessSerializer(obj).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='eligible')
    def eligible(self, request):
        params = request.query_params
        if set(params) - {'category_id', 'service_zip', 'preference'} or any(len(params.getlist(key)) != 1 for key in params):
            raise ValidationError('Provide a single category ID, ZIP and optional fulfillment preference.')
        raw_id = params.get('category_id', '')
        service_zip = params.get('service_zip', '')
        preference = params.get('preference', '')
        if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id)>10 or int(raw_id)<1 or not valid_zip5(service_zip) or len(preference)>80:
            raise ValidationError('Provide an exact category ID and five-digit ZIP.')
        category = ServiceCategory.objects.filter(pk=int(raw_id), is_active=True).first()
        if not category:
            raise ValidationError('Choose an active service category.')
        candidates = []
        unknown_radius_count = 0
        if not protected_passenger_service(category):
            for row in self.get_queryset().filter(business__is_active=True,business__is_demo=False).order_by('business__name', 'business_id'):
                business = row.business
                # Same account, exact leaf and capability flags. Conservative
                # declared ZIP evidence; never promise availability or fetch GPS.
                coverage = concierge_saved_business_coverage(request.user, category, business, service_zip, preference)
                if coverage.get('match_type') == 'RADIUS_UNKNOWN':
                    unknown_radius_count += 1
                if coverage.get('matched') and len(candidates) < 25:
                    candidates.append({'business_id': business.pk, 'business_name': business.name, 'coverage_mode': coverage['mode'], 'coverage_match': coverage['match_type']})
        return Response({'category_id': category.pk, 'service_zip': service_zip, 'preference': preference, 'coverage_availability_verified': False, 'unknown_radius_count': unknown_radius_count, 'candidates': candidates}, headers={'Cache-Control': 'private, no-store'})

    @action(detail=False, methods=["post"], url_path="claim")
    def claim(self, request):
        """
        Claim a business card by QR/paste code.

        POST /me/favorites/businesses/claim/
        { "code": "SW-xxxx", "nickname": "" }
        """
        ser = FavoriteBusinessClaimSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        code = (ser.validated_data.get("code") or "").strip()
        nickname = ser.validated_data.get("nickname", "") or ""

        try:
            business = Business.objects.get(business_card_code=code)
        except Business.DoesNotExist:
            return Response({"detail": "Invalid business card code."}, status=status.HTTP_400_BAD_REQUEST)

        obj, created = FavoriteBusiness.objects.get_or_create(
            customer=request.user,
            business=business,
            defaults={"nickname": nickname},
        )
        if not created and nickname and obj.nickname != nickname:
            obj.nickname = nickname
            obj.save(update_fields=["nickname"])

        return Response(FavoriteBusinessSerializer(obj).data, status=status.HTTP_201_CREATED)