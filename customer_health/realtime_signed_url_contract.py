"""Offline validation for the documented ElevenLabs single-use signed URL.

No network, API secret, token request, HTTP issue route or activation flag.
The provider's get-signed-url contract documents include_conversation_id=true
as single-use and signed URL admission as expiring after 15 minutes. A future
trusted server adapter must bind an exact returned conversation id before
any credential leaves the server; absent or ambiguous metadata is denied.
"""
import re
from urllib.parse import parse_qsl, urlsplit

from .realtime_voice_broker import EphemeralCredential
from .usage_budget import UsageDenied

SIGNED_URL_ENDPOINT = "https://api.elevenlabs.io/v1/convai/conversation/get-signed-url"
SIGNED_URL_ADMISSION_SECONDS = 900
_PIN_FORMATS = (r"agent_[A-Za-z0-9_-]{1,120}", r"agtbrch_[A-Za-z0-9_-]{1,120}", r"agtvrsn_[A-Za-z0-9_-]{1,120}")


def signed_url_request(pin):
    """Build only the fixed, exact pinned request; never issue it here."""
    if (not isinstance(pin, (tuple,list)) or len(pin)!=3 or not all(
        isinstance(v,str) and re.fullmatch(p,v) for p,v in zip(_PIN_FORMATS,pin)
    )):
        raise UsageDenied("Realtime provider pin unavailable.")
    return SIGNED_URL_ENDPOINT, {
        "agent_id":pin[0], "branch_id":pin[1], "version_id":pin[2],
        "include_conversation_id":"true", "environment":"production",
        "debug_events_request":"false",
    }


def validate_single_use_signed_url(payload, pin):
    """Conservatively parse only exact provider metadata.

    The published response schema does not guarantee the conversation ID's
    representation; accept it only when unambiguously present in the response
    or signed URL. This parser is not itself proof of provider behavior. It
    refuses an unbound credential instead of starting a call to discover it.
    """
    _, expected = signed_url_request(pin)
    try:
        if not isinstance(payload,dict):
            raise ValueError
        url=payload["signed_url"]
        if not isinstance(url,str) or not 1<=len(url)<=16384 or any(
            ord(c)<=32 or ord(c)>=127 for c in url
        ):
            raise ValueError
        parts=urlsplit(url)
        if (parts.scheme!="wss" or parts.netloc!="api.elevenlabs.io"
            or parts.path!="/v1/convai/conversation" or parts.fragment):
            raise ValueError
        pairs=parse_qsl(parts.query,keep_blank_values=True,strict_parsing=True,max_num_fields=8)
        params=dict(pairs)
        if (len(params)!=len(pairs) or set(params)-{
            "agent_id","conversation_signature","conversation_id","branch_id","version_id","environment"
        } or params.get("agent_id")!=expected["agent_id"]
            or not re.fullmatch(r"[A-Za-z0-9._~+/=\-]{1,8192}",params.get("conversation_signature",""))
            or any(k in params and params[k]!=expected[k] for k in ("branch_id","version_id","environment"))):
            raise ValueError
        declared=payload.get("conversation_id")
        embedded=params.get("conversation_id")
        if declared is not None and embedded is not None and declared!=embedded:
            raise ValueError
        cid=declared if declared is not None else embedded
        if not isinstance(cid,str) or not re.fullmatch(r"conv_[A-Za-z0-9_-]{1,120}",cid):
            raise ValueError
        return EphemeralCredential(cid,url)
    except (ValueError,TypeError,KeyError):
        # Do not reveal URLs, signatures, or identifiers in exception/log text.
        raise UsageDenied("Realtime single-use credential unavailable.") from None
