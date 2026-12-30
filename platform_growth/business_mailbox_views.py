"""Founder-only business mailbox API. No email sends, imports or contacts."""
from django.http import HttpResponseRedirect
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


class BusinessMailboxCallback(APIView):
    authentication_classes=[]
    permission_classes=[AllowAny]
    def get(self,request):
        cfg=mail.configured()
        ok=bool(cfg and mail.callback(cfg,request.query_params.get("state",""),request.query_params.get("code",""),
                                      error=bool(request.query_params.get("error"))))
        response=HttpResponseRedirect(mail.RETURN+("complete" if ok else "failed"))
        response["Cache-Control"]="no-store"
        response["Referrer-Policy"]="no-referrer"
        return response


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
