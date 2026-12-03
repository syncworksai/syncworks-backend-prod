"""Founder-authorized intake of sourced research results, not autonomous browsing."""
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from sync_ai.assist_assignment_views import _snapshot
from .views import FounderOnly, CandidateSerializer, identity_key
from .models import DirectoryListing, ListingEvent
from user_accounts.models import AuditLog

RECEIPT = "marketplace.research.intake"

class ResearchBatch(serializers.Serializer):
    assignment_id = serializers.UUIDField()
    candidates = CandidateSerializer(many=True, allow_empty=False, max_length=20)

class ResearchIntake(APIView):
    permission_classes = [IsAuthenticated, FounderOnly]

    def post(self, request):
        serializer = ResearchBatch(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        assignment_id = str(data["assignment_id"])
        assignment = next((a for a in _snapshot(request.user)["assignments"]
            if a.get("assignment_id") == assignment_id), None)
        if not assignment or assignment.get("role") not in {"RESEARCH_ANALYST", "TECHNOLOGY_RESEARCH"} or assignment.get("kind") != "TASK" or not str(assignment.get("description","")).startswith("[Marketplace acquisition]") or assignment.get("state") != "ACKNOWLEDGED":
            return Response({"detail":"An acknowledged marketplace research assignment is required."}, status=403)
        results = []
        for candidate in data["candidates"]:
            key = identity_key(candidate["name"],candidate["city"],candidate["state"])
            try:
                with transaction.atomic():
                    item, created = DirectoryListing.objects.get_or_create(identity_key=key, defaults={**candidate,"created_by":request.user})
                    if created:
                        ListingEvent.objects.create(listing=item,actor=request.user,action="RESEARCH_IMPORTED")
                        AuditLog.objects.create(actor=request.user,action=RECEIPT,metadata={"assignment_id":assignment_id,"role":assignment["role"],"listing_id":item.pk,"published":False,"external_action":False})
                results.append({"id":item.pk,"name":item.name,"created":created,"status":item.status})
            except IntegrityError:
                results.append({"name":candidate["name"],"created":False,"status":"CONFLICT"})
        return Response({"results":results,"created_count":sum(r["created"] for r in results),"notice":"Research results saved as drafts only. Source accuracy and publication rights must be reviewed. No external outreach performed."})
