"""Shareable sales evidence from recorded first-party aggregate demand only."""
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

class ReportFilters(serializers.Serializer):
    days = serializers.ChoiceField(choices=[1,7,30,365],default=30)
    city = serializers.CharField(max_length=80,required=False)
    state = serializers.RegexField(r"^[A-Z]{2}$",required=False)
    category_key = serializers.SlugField(max_length=140,required=False)

class SalesEvidence(APIView):
    permission_classes = [IsAuthenticated,FounderOnly]

    def get(self,request):
        filters=ReportFilters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        d=filters.validated_data
        days=int(d["days"])
        end=timezone.localdate()
        start=end-timedelta(days=days-1)
        qs=DemandSignal.objects.filter(day__gte=start,day__lte=end)
        for field in ("city","state","category_key"):
            if d.get(field):
                qs=qs.filter(**{field+"__iexact":" ".join(d[field].split())})
        groups=list(qs.values("category_key","city","state").annotate(
            accounts=Count("user",distinct=True)).filter(accounts__gte=5)
            .order_by("-accounts","category_key","city")[:100])
        names=dict(ServiceCategory.objects.filter(key__in=[g["category_key"] for g in groups]).values_list("key","name"))
        for g in groups:
            g["service"]=names.get(g["category_key"],g["category_key"])
            g["sales_copy"]=(
                f'From {start.isoformat()} through {end.isoformat()}, '
                f'{g["accounts"]} distinct SyncWorks accounts recorded opt-in search interest '
                f'in {g["service"]} in {g["city"].title()}, {g["state"]}. '
                'Interested in receiving eligible customer opportunities? Ask about SyncWorks Leads Only. '
                'Search interest is not a confirmed lead, booked job or guaranteed opportunity.'
            )
        return Response({"start":start,"end":end,"window_days":days,
            "source":"SYNCWORKS_OPT_IN_SEARCH_INTEREST","minimum_group_size":5,
            "external_sources":{"status":"NOT_CONNECTED","count":None},
            "results":groups,"notice":"Observed internal search interest only; not total market demand. Counts may overlap across categories or areas; do not sum as unique people. Groups below five are suppressed. Empty results do not establish zero demand."})
