"""Unwired provider transport for the private SyncVoice sandbox.

Only call from a future authenticated, authorized, budget-reserved session
broker. This module is not an authorization boundary and has no public route.
Do not enable until provider auth, retention and hard duration are verified.
"""
from dataclasses import dataclass, field
import os

import requests


TOKEN_URL = "https://api.elevenlabs.io/v1/convai/conversation/token"


class RealtimeVoiceUnavailable(RuntimeError):
    """Sanitized configuration or provider failure."""


@dataclass(frozen=True)
class RealtimeCredential:
    conversation_id: str
    token: str = field(repr=False)


def mint_sandbox_sydney_credential() -> RealtimeCredential:
    """Mint for a server-configured private sandbox agent only.

    No browser-provided agent, environment, credentials, or overrides accepted.
    The caller must reserve bounded usage, enforce account/role/consent,
    persist the conversation binding, and send Cache-Control: no-store.
    """
    if os.getenv("SYNCVOICE_SANDBOX_ENABLED") != "true":
        raise RealtimeVoiceUnavailable("Realtime voice is disabled.")
    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    agent = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_AGENT_ID", "").strip()
    branch = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_BRANCH_ID", "").strip()
    version = os.getenv("SYNCVOICE_SANDBOX_SYDNEY_VERSION_ID", "").strip()
    if not key or not agent.startswith("agent_") or not branch or not version.startswith("agtvrsn_"):
        raise RealtimeVoiceUnavailable("Realtime sandbox is not configured.")
    try:
        response = requests.get(
            TOKEN_URL,
            params={"agent_id": agent, "branch_id": branch, "version_id": version, "environment": "staging"},
            headers={"xi-api-key": key, "Accept": "application/json"},
            timeout=(3, 10),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise RealtimeVoiceUnavailable("Realtime provider unavailable.")
        body = response.json()
    except (requests.RequestException, ValueError):
        raise RealtimeVoiceUnavailable("Realtime provider unavailable.") from None
    if not isinstance(body, dict):
        raise RealtimeVoiceUnavailable("Invalid realtime credential.")
    token, conversation_id = body.get("token"), body.get("conversation_id")
    if not all(isinstance(value, str) and value.strip() for value in (token, conversation_id)):
        raise RealtimeVoiceUnavailable("Invalid realtime credential.")
    return RealtimeCredential(conversation_id=conversation_id, token=token)
