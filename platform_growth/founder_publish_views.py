from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from sync_ai.founder_access import founder_authorized
from platform_growth.models import FounderPublishBatch
from platform_growth.services import founder_publishing as service


def _response(data,status=200):
    return Response(data,status=status,headers={"Cache-Control":"no-store"})


class FounderAPI(APIView):
    permission_classes=[IsAuthenticated]
    def denied(self,request):
        return None if founder_authorized(request.user) else _response({"detail":"Founder access required."},403)

    def invoke(self,request,fn,*args,**kwargs):
        denied=self.denied(request)
        if denied is not None:return denied
        try:return _response(fn(request.user,*args,**kwargs))
        except service.PublishGateError as exc:return _response({"detail":str(exc)},409)


class FounderBatchList(FounderAPI):
    def get(self,request):
        denied=self.denied(request)
        if denied is not None:return denied
        batches=[]
        for batch in FounderPublishBatch.objects.filter(owner=request.user).order_by("-id").prefetch_related("entries")[:10]:
            batches.append({"id":batch.id,"status":batch.status,"manifest_hash":batch.manifest_hash,"approved_at":batch.approved_at,
                            "rows":[{**service._row_snapshot(r),"id":r.id,"status":r.status,"external_id":r.external_id,
                                     "reconciliation_receipt":r.reconciliation_receipt,"container_id":r.container_id} for r in batch.entries.all()]})
        return _response({"enabled":service.enabled(),"provider_verified":False,"batches":batches})


class FounderBatchPreview(FounderAPI):
    def post(self,request):
        sim=request.data.get("simulation",True)
        if type(sim) is not bool:return _response({"detail":"Explicit simulation choice required."},400)
        return self.invoke(request,service.preview,request.data.get("rows"),simulation=sim)


class FounderBatchApprove(FounderAPI):
    def post(self,request,batch_id):
        return self.invoke(request,service.approve,batch_id,request.data.get("manifest_hash"),confirmed=request.data.get("confirmed"),external_reviewed=request.data.get("external_schedule_reviewed"))


class FounderBatchRevoke(FounderAPI):
    def post(self,request,batch_id):
        return self.invoke(request,service.revoke,batch_id)


class FounderEntryReconcile(FounderAPI):
    def post(self,request,entry_id):
        if request.data.get("confirmed_manual") is not True:return _response({"detail":"Confirm exact externally observed receipt."},400)
        return self.invoke(request,service.reconcile,entry_id,request.data.get("receipt"))
