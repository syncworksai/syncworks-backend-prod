# user_accounts/viewsets/bootstrap.py
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

from user_accounts.models import Business, BusinessMember


class BootstrapMyBusinessAPIView(APIView):
    """Idempotent starter business for the authenticated owner.

    A starter can access its dashboard before marketplace setup. Existing
    businesses and their operational records are not recreated or altered.
    """
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        u = request.user
        get_user_model().objects.select_for_update().get(pk=u.pk)
        existing = Business.objects.filter(owner=u, is_active=True).order_by("id").first()
        if existing:
            membership, created = BusinessMember.objects.get_or_create(
                business=existing, user=u,
                defaults={"role": BusinessMember.ROLE_OWNER, "is_active": True},
            )
            if created:
                membership.apply_role_defaults()
                membership.save()
            return Response(
                {"detail": "Business already exists.", "business_id": existing.id, "business_name": existing.name},
                status=status.HTTP_200_OK,
            )

        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 180:
            return Response({"name": ["Enter a business name of 1–180 characters."]},
                            status=status.HTTP_400_BAD_REQUEST)
        biz = Business.objects.create(owner=u, name=name.strip(), is_active=True,
                                      accepts_marketplace_tickets=False)
        membership = BusinessMember(business=biz, user=u,
                                    role=BusinessMember.ROLE_OWNER, is_active=True)
        membership.apply_role_defaults()
        membership.save()
        return Response(
            {"detail": "Business created.", "business_id": biz.id, "business_name": biz.name},
            status=status.HTTP_201_CREATED,
        )
