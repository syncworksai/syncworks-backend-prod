"""Opt-in, coarse-grained demand signals. Searches are not qualified leads."""
from datetime import timedelta
from django.db.models import Count
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models.categories import ServiceCategory
from .models import DemandSignal
from .views import FounderOnly

class DemandInput(serializers.Serializer):
    category_key = serializers.SlugField(max_length=140)
    city = serializers.CharField(max_length=80)
    state = serializers.RegexField(r"^[A-Z]{2}$")
    consent = serializers.BooleanField()

    def validate_category_key(self, value):
        if not ServiceCategory.objects.filter(key=value, is_active=True).exists():
            raise serializers.ValidationError("Choose an active service category.")
        return value

    def validate(self, attrs):
        if attrs["consent"] is not True:
            raise serializers.ValidationError("Explicit consent required.")
        attrs["city"] = " ".join(attrs["city"].casefold().split())
        return attrs

class RecordDemand(APIView):
    permission_classes = [IsAuthenticated]
    def post(self, request):
        s = DemandInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        _, created = DemandSignal.objects.get_or_create(
            user=request.user, day=timezone.localdate(),
            category_key=d["category_key"], city=d["city"], state=d["state"])
        return Response({"recorded":created,"kind":"SEARCH_INTEREST"},status=201 if created else 200)

class DemandSummary(APIView):
    permission_classes = [IsAuthenticated, FounderOnly]
    def get(self, request):
        today = timezone.localdate()
        rows = (DemandSignal.objects.filter(day__gte=today-timedelta(days=6),day__lte=today)
                .values("category_key","city","state")
                .annotate(unique_customers=Count("user",distinct=True),daily_signals=Count("id"))
                .filter(unique_customers__gte=5)
                .order_by("-unique_customers","category_key","city")[:100])
        return Response({"window_days":7,"kind":"SEARCH_INTEREST","minimum_group_size":5,
                         "results":list(rows),"notice":"Distinct authenticated accounts expressing search interest; not verified leads or guaranteed jobs."})
