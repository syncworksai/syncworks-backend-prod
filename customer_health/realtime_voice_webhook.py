"""Signed, metadata-only terminal observation for the private SYNCFIT pilot.

ElevenLabs Zero Retention Mode does not support relying on conversation history
for receipt recovery. This endpoint never issues tokens, starts calls, settles
reservations, saves workouts or persists transcripts. Disabled without a
separately provisioned signing secret. The HTTP body is bounded and not logged.
"""
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import hmac
import json
import os
import re
import time

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from user_accounts.models import AuditLog
from .realtime_voice_broker import BIND_ACTION, TerminalReceipt, observe_terminal_receipt
from .usage_budget import UsageDenied

MAX_BYTES = 128 * 1024
MAX_SKEW = 300


def _signature_valid(body, signature, secret, *, now=None):
    if not isinstance(signature, str) or len(signature) > 256:
        return False
    match = re.fullmatch(r"t=(\d{1,12}),v0=([a-f0-9]{64})", signature)
    if not match:
        return False
    timestamp, digest = match.groups()
    current = time.time() if now is None else now
    if abs(current-int(timestamp)) > MAX_SKEW:
        return False
    expected = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii")+b"."+body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, expected)


def _receipt(body):
    try:
        payload=json.loads(body,parse_float=Decimal)
        if not isinstance(payload,dict) or payload.get("type")!="post_call_transcription":
            raise ValueError
        data=payload["data"]
        if not isinstance(data,dict):
            raise ValueError
        # The configured callback must exclude transcript/audio. Fail closed if
        # a provider/config drift sends material we did not consent to receive.
        if data.get("transcript") or data.get("audio") or data.get("full_audio") or data.get("audio_url"):
            raise ValueError
        metadata=data["metadata"]
        if not isinstance(metadata,dict):
            raise ValueError
        pin=tuple(data[k] for k in ("agent_id","branch_id","version_id"))
        cid=data["conversation_id"]
        status=data["status"]
        duration=metadata["call_duration_secs"]
        # Provider documents cost_fiat as USD. Round upward to micros, never
        # use credit counts or client timers. Observation isn't settlement.
        amount=metadata["cost_fiat"]
        if type(amount) not in (int,Decimal):
            raise ValueError
        cost=Decimal(amount)
        if not cost.is_finite() or not 0<=cost<=2:
            raise ValueError
        micros=int((cost*Decimal("1000000")).to_integral_value(rounding=ROUND_CEILING))
        if not isinstance(cid,str) or not re.fullmatch(r"conv_[A-Za-z0-9_-]{1,120}",cid):
            raise ValueError
        if not all(isinstance(v,str) and 1<=len(v)<=128 for v in pin):
            raise ValueError
        if status not in ("done","failed") or type(duration) is not int or not 0<=duration<=180:
            raise ValueError
        return TerminalReceipt(cid,pin,status,duration,micros)
    except (ValueError,TypeError,KeyError,UnicodeDecodeError,InvalidOperation,OverflowError,RecursionError):
        raise UsageDenied("Invalid terminal metadata.") from None


@csrf_exempt
@require_POST
def health_realtime_terminal_webhook(request):
    secret=getattr(settings,"HEALTH_REALTIME_WEBHOOK_SECRET",None) or os.getenv("HEALTH_REALTIME_WEBHOOK_SECRET","")
    if not isinstance(secret,str) or len(secret)<32:
        return JsonResponse({"detail":"Callback not configured."},status=503)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0)>MAX_BYTES:
            return JsonResponse({"detail":"Payload too large."},status=413)
        body=request.body
        if len(body)>MAX_BYTES:
            return JsonResponse({"detail":"Payload too large."},status=413)
    except Exception:
        return JsonResponse({"detail":"Invalid callback."},status=400)
    if not _signature_valid(body,request.headers.get("ElevenLabs-Signature"),secret):
        return JsonResponse({"detail":"Invalid callback signature."},status=403)
    try:
        receipt=_receipt(body)
        # Never accept an arbitrary user or claim ID from the external payload.
        rows=list(AuditLog.objects.filter(action=BIND_ACTION,
            metadata__conversation_id=receipt.conversation_id).select_related("actor")[:2])
        if len(rows)!=1 or not rows[0].actor_id or rows[0].metadata.get("provider_pin")!=list(receipt.provider_pin):
            raise UsageDenied("Conversation binding unavailable.")
        binding=rows[0]
        class SignedReceipt:
            def read_terminal_receipt(self,cid,pin):
                if cid!=receipt.conversation_id or pin!=receipt.provider_pin:
                    raise UsageDenied("Conversation binding unavailable.")
                return receipt
        result=observe_terminal_receipt(binding.actor,claim_id=binding.metadata["claim_id"],provider=SignedReceipt())
        return JsonResponse(result,headers={"Cache-Control":"no-store"})
    except (UsageDenied,KeyError):
        return JsonResponse({"detail":"Terminal receipt not accepted."},status=400)
