"""Read-only terminal provider receipt adapter, not a settlement authorization.

Only a future server-owned reconciler may supply the conversation ID obtained
from a durable token-mint binding. Never expose this to a browser or use a
missing receipt as proof that a session ended. Provider costs are unverified
fiat amounts, not USD invoices; no credit or reservation release happens here.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import os
import re

import requests

from .realtime_voice import RealtimeVoiceUnavailable

RECEIPT_URL = "https://api.elevenlabs.io/v1/convai/conversations/"
MAX_DURATION_SECONDS = 180


@dataclass(frozen=True)
class TerminalReceipt:
    conversation_id: str
    status: str
    duration_seconds: int
    reported_fiat: Decimal


def read_terminal_receipt(conversation_id):
    """Return minimal metadata for a matching terminal staging session.

    Raises on unknown/nonterminal status, missing data, provider failure,
    identity drift, or duration overrun. In all such cases retain the claim
    and its budget reservation. No raw response or transcript is returned.
    """
    if os.getenv("SYNCVOICE_SANDBOX_ENABLED") != "true":
        raise RealtimeVoiceUnavailable("Realtime voice is disabled.")
    if not isinstance(conversation_id, str) or not re.fullmatch(r"conv_[A-Za-z0-9_-]{1,120}", conversation_id):
        raise RealtimeVoiceUnavailable("Invalid conversation binding.")
    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    agent = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_AGENT_ID", "").strip()
    branch = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_BRANCH_ID", "").strip()
    version = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID", "").strip()
    if not key or not agent.startswith("agent_") or not branch or not version.startswith("agtvrsn_"):
        raise RealtimeVoiceUnavailable("Realtime sandbox is not configured.")
    try:
        response = requests.get(
            RECEIPT_URL + conversation_id,
            headers={"xi-api-key": key, "Accept": "application/json"},
            timeout=(3, 10), allow_redirects=False,
        )
        if response.status_code != 200:
            raise RealtimeVoiceUnavailable("Provider receipt unavailable.")
        body = response.json(parse_float=Decimal)
    except (requests.RequestException, ValueError, ArithmeticError):
        raise RealtimeVoiceUnavailable("Provider receipt unavailable.") from None
    if not isinstance(body, dict) or any(body.get(k) != v for k, v in {
        "conversation_id": conversation_id, "agent_id": agent,
        "branch_id": branch, "version_id": version, "environment": "staging",
    }.items()):
        raise RealtimeVoiceUnavailable("Provider receipt binding mismatch.")
    if body.get("status") not in ("done", "failed"):
        raise RealtimeVoiceUnavailable("Provider receipt not terminal.")
    metadata = body.get("metadata")
    if not isinstance(metadata, dict):
        raise RealtimeVoiceUnavailable("Provider receipt metadata unavailable.")
    duration = metadata.get("call_duration_secs")
    if type(duration) is not int or not 0 <= duration <= MAX_DURATION_SECONDS:
        raise RealtimeVoiceUnavailable("Provider duration outside verified pilot bounds.")
    amount = metadata.get("cost_fiat")
    if type(amount) not in (int, Decimal):
        raise RealtimeVoiceUnavailable("Provider cost unavailable.")
    try:
        cost = Decimal(amount)
    except InvalidOperation:
        raise RealtimeVoiceUnavailable("Provider cost unavailable.") from None
    if not cost.is_finite() or cost < 0:
        raise RealtimeVoiceUnavailable("Provider cost unavailable.")
    return TerminalReceipt(conversation_id, body["status"], duration, cost)
