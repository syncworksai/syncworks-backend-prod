import hashlib
import re
import unicodedata
from urllib.parse import urlsplit
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, generics
from rest_framework.permissions import IsAuthenticated, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.services.god_mode import is_god_mode
from .models import DirectoryListing, ListingEvent

class FounderOnly(BasePermission):
    def has_permission(self, request, view):
        return is_god_mode(request.user)

def identity_key(name, city, state):
    parts = [unicodedata.normalize("NFKC", s).casefold() for s in (name, city, state)]
    return hashlib.sha256("|".join(re.sub(r"[^\w]", "", p) for p in parts).encode()).hexdigest()

class CandidateSerializer(serializers.ModelSerializer):
    class Meta:
        model = DirectoryListing
        fields = ["id","name","category","city","state","website","phone","source_url","source_basis","status","reviewed_at","published_at","created_at"]
        read_only_fields = ["id","status","reviewed_at","published_at","created_at"]

    def validate(self, attrs):
        for field in ("website","source_url"):
            value = attrs.get(field,"")
            if value:
                u = urlsplit(value)
                if u.scheme not in ("http","https") or not u.hostname or u.username or u.password:
                    raise serializers.ValidationError({field:"Public HTTP(S) URL required."})
        if not attrs.get("website") and not attrs.get("phone"):
            raise serializers.ValidationError("Provide a published business phone or website.")
        phone = attrs.get("phone","")
        if phone and (not re.fullmatch(r"[+0-9(). -]{7,32}", phone) or not 7 <= len(re.sub(r"\D","",phone)) <= 15):
            raise serializers.ValidationError({"phone":"Provide a valid public business telephone number."})
        return attrs

class PublicListingSerializer(serializers.ModelSerializer):
    participation = serializers.SerializerMethodField()
    class Meta:
        model = DirectoryListing
        fields = ["id","name","category","city","state","website","phone","participation"]
    def get_participation(self, obj):
        return "EXTERNAL_UNCLAIMED"

class CandidateList(generics.ListAPIView):
    permission_classes = [IsAuthenticated, FounderOnly]
    serializer_class = CandidateSerializer
    queryset = DirectoryListing.objects.all()

    def post(self, request):
        serializer = CandidateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        try:
            with transaction.atomic():
                item = serializer.save(created_by=request.user, identity_key=identity_key(d["name"],d["city"],d["state"]))
                ListingEvent.objects.create(listing=item, actor=request.user, action="CREATED")
        except IntegrityError:
            return Response({"detail":"Possible duplicate in this city. Review the existing listing."},status=409)
        return Response(CandidateSerializer(item).data,status=201)

class ListingDecision(APIView):
    permission_classes = [IsAuthenticated, FounderOnly]
    def post(self, request, pk):
        action = request.data.get("action")
        if action not in ("VERIFY","PUBLISH","REMOVE"):
            return Response({"detail":"Choose VERIFY, PUBLISH or REMOVE."},status=400)
        with transaction.atomic():
            item = get_object_or_404(DirectoryListing.objects.select_for_update(), pk=pk)
            if action == "VERIFY" and item.status == "DRAFT":
                if request.data.get("source_checked") is not True or request.data.get("publication_permitted") is not True:
                    return Response({"detail":"Confirm contact accuracy and source publication rights."},status=400)
                item.status = "VERIFIED"
                item.reviewed_by = request.user
                item.reviewed_at = timezone.now()
            elif action == "PUBLISH" and item.status == "VERIFIED" and item.reviewed_at:
                item.status = "PUBLISHED"
                item.published_at = timezone.now()
            elif action == "REMOVE" and item.status != "REMOVED":
                item.status = "REMOVED"
            else:
                return Response({"detail":"Invalid transition."},status=409)
            item.save()
            ListingEvent.objects.create(listing=item, actor=request.user, action=action)
        return Response(CandidateSerializer(item).data)

class DirectorySearch(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PublicListingSerializer
    def get_queryset(self):
        qs = DirectoryListing.objects.filter(status="PUBLISHED")
        for field in ("state","city","category"):
            value = self.request.query_params.get(field,"").strip()
            if value:
                qs = qs.filter(**{field+"__iexact":value[:100]})
        return qs
