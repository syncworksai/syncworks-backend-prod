"""Founder-only business mailbox API. No email sends, imports or contacts."""
from urllib.parse import parse_qs
from django.http import HttpResponse
from django.http.request import RawPostDataException
from django.core.exceptions import RequestDataTooBig
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from sync_ai.founder_access import founder_authorized
from platform_growth.services import business_mailbox as mail


def private_response(data,status=200):
    return Response(data,status=status,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})


class FounderMailboxView(APIView):
    permission_classes=[IsAuthenticated]
    def denied(self,request):
        return None if founder_authorized(request.user) else private_response({"detail":"Founder access required."},403)


class BusinessMailboxStatus(FounderMailboxView):
    def get(self,request):
        denied=self.denied(request)
        if denied is not None:
            return denied
        return private_response(mail.status(request.user,mail.configured()))


class BusinessMailboxStart(FounderMailboxView):
    def post(self,request):
        denied=self.denied(request)
        if denied is not None:
            return denied
        cfg=mail.configured()
        if not cfg:
            return private_response({"detail":"Separate business Microsoft setup is not enabled."},503)
        try:
            return private_response({"authorization_url":mail.start(request.user,cfg)})
        except mail.MailboxError:
            return private_response({"detail":"Founder connection unavailable."},503)


@method_decorator(csrf_exempt,name="dispatch")
class BusinessMailboxCallback(APIView):
    """Microsoft's cross-site form POST, protected by one-time signed state and PKCE.

    Query parameters are never redeemed. Never log a request body, code or state.
    The exemption is restricted to this callback; no cookie/session authentication.
    """
    authentication_classes=[]
    permission_classes=[AllowAny]
    MAX_BODY=16384
    MAX_FIELDS=12

    def result(self,ok=False):
        response=HttpResponse(status=303,headers={"Location":mail.RETURN+("complete" if ok else "failed")})
        response["Cache-Control"]="no-store"
        response["Pragma"]="no-cache"
        response["Referrer-Policy"]="no-referrer"
        return response

    def get(self,request):
        # Legacy/query callback cannot consume state or exchange a code.
        return self.result()

    def post(self,request):
        cfg=mail.configured()
        if not cfg or request.META.get("QUERY_STRING"):
            return self.result()
        if (request.content_type or "").split(";",1)[0].lower()!="application/x-www-form-urlencoded":
            return self.result()
        try:
            size=int(request.META.get("CONTENT_LENGTH") or "0")
            if not 0<size<=self.MAX_BODY:
                return self.result()
            raw=request.body
            if not 0<len(raw)<=self.MAX_BODY:
                return self.result()
            form=parse_qs(raw.decode("utf-8"),keep_blank_values=True,strict_parsing=True,max_num_fields=self.MAX_FIELDS)
            if any(len(form.get(key,[]))>1 for key in ("code","state","error")):
                return self.result()
            state=form.get("state",[""])[0]
            code=form.get("code",[""])[0]
            error=form.get("error",[""])[0]
            if not state or len(state)>8000 or len(code)>8192 or len(error)>256 or (not code and not error):
                return self.result()
            # No error description, tokens, state or form payload is ever reflected.
            return self.result(mail.callback(cfg,state,code,error=bool(error)))
        except (ValueError,UnicodeError,TypeError,RawPostDataException,RequestDataTooBig):
            return self.result()


class BusinessMailboxPreview(FounderMailboxView):
    def get(self,request):
        denied=self.denied(request)
        if denied is not None:
            return denied
        cfg=mail.configured()
        if not cfg:
            return private_response({"detail":"Separate business Microsoft setup is not enabled."},503)
        try:
            return private_response({"rows":mail.recent(request.user,cfg),"read_only":True,"automatic_import":False})
        except mail.MailboxError:
            return private_response({"detail":"Business mailbox read not confirmed. Check settings or reconnect."},503)


class BusinessMailboxDisconnect(FounderMailboxView):
    def post(self,request):
        denied=self.denied(request)
        if denied is not None:
            return denied
        try:
            mail.disconnect(request.user)
            return private_response({"disconnected":True,"local_credentials_cleared":True})
        except mail.MailboxError:
            return private_response({"detail":"Local disconnect not confirmed."},503)
