"""Public challenge, verified receipt status and founder-only privacy queue."""
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sync_ai.founder_access import founder_authorized
from user_accounts.models.platform_pilot_interest import PilotInterest, PilotPrivacyRequest
from user_accounts.services.pilot_interest_privacy import PrivacyUnavailable
from user_accounts.services.pilot_privacy_request import (
    ACTIONS, RequestThrottled, start_verification, verify_request, request_status, founder_resolve_request,
)

NO_STORE={"Cache-Control":"private, no-store"}


class ExactInput(serializers.Serializer):
    def validate(self, attrs):
        if set(self.initial_data)-set(self.fields):
            raise serializers.ValidationError("Unsupported fields.")
        return attrs


class StartInput(ExactInput):
    email=serializers.EmailField(max_length=254)
    action=serializers.ChoiceField(choices=ACTIONS)


class VerifyInput(ExactInput):
    email=serializers.EmailField(max_length=254)
    challenge_id=serializers.UUIDField()
    code=serializers.RegexField(regex=r"^[0-9]{6}$")


class StatusInput(ExactInput):
    request_id=serializers.UUIDField()


class ResolveInput(ExactInput):
    request_id=serializers.UUIDField()
    action=serializers.ChoiceField(choices=ACTIONS)
    confirmed_manual=serializers.BooleanField()
    access_handled_confirmed=serializers.BooleanField(required=False,default=False)

    def validate(self,attrs):
        super().validate(attrs)
        if self.initial_data.get("confirmed_manual") is not True:
            raise serializers.ValidationError("Explicit founder review required.")
        if attrs["action"]=="ACCESS" and self.initial_data.get("access_handled_confirmed") is not True:
            raise serializers.ValidationError("Confirm separate verified access response first.")
        return attrs


def _peer(request):
    return str(request.META.get("REMOTE_ADDR") or "unknown")[:64]


def _input(request,serializer):
    if len(request.body)>2048:
        raise serializers.ValidationError("Request too large.")
    if not isinstance(request.data,dict):
        raise serializers.ValidationError("JSON object required.")
    form=serializer(data=request.data)
    form.is_valid(raise_exception=True)
    return form.validated_data


class PublicPrivacyStart(APIView):
    authentication_classes=[]
    permission_classes=[AllowAny]

    def post(self,request):
        data=_input(request,StartInput)
        try:
            challenge=start_verification(data["email"].strip().lower(),data["action"],_peer(request))
        except PrivacyUnavailable:
            return Response({"detail":"Privacy verification unavailable. Existing account holders may use secure Support."},status=503,headers=NO_STORE)
        except RequestThrottled:
            return Response({"detail":"Please try again later."},status=429,headers=NO_STORE)
        # Do not confirm if the address exists or delivery succeeded.
        return Response({"challenge_id":challenge,"received":True},status=202,headers=NO_STORE)


class PublicPrivacyVerify(APIView):
    authentication_classes=[]
    permission_classes=[AllowAny]

    def post(self,request):
        data=_input(request,VerifyInput)
        try:
            receipt=verify_request(data["email"].strip().lower(),data["challenge_id"],data["code"],_peer(request))
        except PrivacyUnavailable:
            return Response({"detail":"Verification unavailable."},status=503,headers=NO_STORE)
        except RequestThrottled:
            return Response({"detail":"Please try again later."},status=429,headers=NO_STORE)
        if receipt is None:
            return Response({"detail":"Invalid or expired verification."},status=400,headers=NO_STORE)
        return Response({"request_id":receipt,"status":"PENDING_REVIEW"},status=202,headers=NO_STORE)


class PublicPrivacyStatus(APIView):
    authentication_classes=[]
    permission_classes=[AllowAny]

    def post(self,request):
        data=_input(request,StatusInput)
        try:
            state=request_status(data["request_id"],_peer(request))
        except PrivacyUnavailable:
            return Response({"detail":"Status unavailable."},status=503,headers=NO_STORE)
        except RequestThrottled:
            return Response({"detail":"Please try again later."},status=429,headers=NO_STORE)
        if state is None:
            return Response({"detail":"Status unavailable."},status=404,headers=NO_STORE)
        # Opaque receipt proves nothing other than this request's status, no PII or action.
        return Response({"status":state},headers=NO_STORE)


class FounderPrivacyRequests(APIView):
    permission_classes=[IsAuthenticated]

    def get(self,request):
        if not founder_authorized(request.user):
            return Response({"detail":"Not allowed."},status=403)
        try:
            page=max(1,min(10000,int(request.query_params.get("page","1"))))
        except (ValueError,TypeError):
            return Response({"detail":"Invalid page."},status=400)
        qs=PilotPrivacyRequest.objects.filter(status="PENDING").order_by("verified_at","pk")
        page_rows=list(qs[(page-1)*25:page*25+1])
        now=timezone.now()
        results=[]
        for row in page_rows[:25]:
            matches=PilotInterest.objects.filter(email_key=row.email_key)
            # This address is disclosed only to the verified founder resolving
            # an exact mailbox-verified request; never include messages/notes.
            address=matches.values_list("email",flat=True).first()
            results.append({"request_id":row.request_id,"action":row.action,"verified_at":row.verified_at,
                "matching_count":matches.count(),"email":address or None,"review_due":now-row.verified_at>=timedelta(days=7)})
        return Response({"rows":results,"page":page,"has_next":len(page_rows)>25,"pending":qs.count(),
            "review_due":qs.filter(verified_at__lte=now-timedelta(days=7)).count()},headers=NO_STORE)

    def post(self,request):
        if not founder_authorized(request.user):
            return Response({"detail":"Not allowed."},status=403)
        data=_input(request,ResolveInput)
        try:
            result=founder_resolve_request(request.user,data["request_id"],data["action"],access_handled_confirmed=data["access_handled_confirmed"])
        except PrivacyUnavailable:
            return Response({"detail":"Privacy review unavailable."},status=503,headers=NO_STORE)
        except ValueError:
            return Response({"detail":"Request scope or status changed. Refresh before trying again."},status=409,headers=NO_STORE)
        if result is None:
            return Response({"detail":"No matching request."},status=404,headers=NO_STORE)
        return Response(result,headers=NO_STORE)
