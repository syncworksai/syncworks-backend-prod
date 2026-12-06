from __future__ import annotations

import os
from dataclasses import dataclass

import requests


DEFAULT_ELEVENLABS_VOICE_ID = "kSiaSqSOAHNl8g8caZB5"
DEFAULT_ELEVENLABS_MODEL = "eleven_multilingual_v2"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"
# Voice roles are server-authorized; users cannot pass provider IDs.
VOICE_ROLES = {
    "sync": "ELEVENLABS_SYNC_VOICE_ID",
    "forge": "ELEVENLABS_FORGE_VOICE_ID",
    "female_assistant": "ELEVENLABS_GEMMA_VOICE_ID",
    "health": "ELEVENLABS_HEALTH_VOICE_ID",
    "founder_chief": "ELEVENLABS_FOUNDER_CHIEF_VOICE_ID",
    "founder_inbox": "ELEVENLABS_FOUNDER_INBOX_VOICE_ID",
    "founder_property": "ELEVENLABS_FOUNDER_PROPERTY_VOICE_ID",
    "founder_qa": "ELEVENLABS_FOUNDER_QA_VOICE_ID",
    "founder_finance": "ELEVENLABS_FOUNDER_FINANCE_VOICE_ID",
    "founder_piper": "ELEVENLABS_FOUNDER_PIPER_VOICE_ID",
}


class SyncVoiceConfigurationError(RuntimeError):
    pass


class SyncVoiceProviderError(RuntimeError):
    def __init__(self, message, *, upstream_status=None):
        super().__init__(message)
        self.upstream_status = upstream_status


@dataclass(frozen=True)
class SyncVoiceAudio:
    content: bytes
    content_type: str
    voice_id: str
    model_id: str
    request_id: str
    character_cost: str


def configured_voice_id(role: str = "sync") -> str:
    if role not in VOICE_ROLES:
        raise ValueError("Unsupported voice role.")
    configured = (os.getenv(VOICE_ROLES[role]) or "").strip()
    if configured:
        return configured
    if role == "founder_inbox":
        return "HHJcozd8AgLT2VmACyDV"
    if role == "founder_chief":
        return "Dh68koMHNSYl8A1jH9Je"
    if role == "founder_property":
        return "6fLd3vCll0LutxnciLI8"
    if role == "founder_finance":
        return "k5o05luU9jyX4sn92sFW"
    if role == "founder_piper":
        return "U9VgC8Xinl7nnNsyDd3J"
    if role == "founder_qa":
        return "hpp4J3VqNfWAUOO0d1Us"
    if role in {"sync", "forge"}:
        # Compatibility fallback, not verified as selected SYNC Voice.
        return (os.getenv("ELEVENLABS_SYNC_VOICE_ID") or DEFAULT_ELEVENLABS_VOICE_ID).strip()
    return ""


def configured_model_id() -> str:
    return (
        os.getenv("ELEVENLABS_SYNC_MODEL")
        or DEFAULT_ELEVENLABS_MODEL
    ).strip()


def elevenlabs_configured() -> bool:
    return bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())


def synthesize_sync_voice(text: str, role: str = "sync") -> SyncVoiceAudio:
    api_key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if not api_key:
        raise SyncVoiceConfigurationError("ELEVENLABS_API_KEY is not configured.")

    voice_id = configured_voice_id(role)
    if not voice_id:
        raise SyncVoiceConfigurationError(f"ElevenLabs voice for {role} is not configured.")
    model_id = configured_model_id()
    output_format = (
        os.getenv("ELEVENLABS_SYNC_OUTPUT_FORMAT")
        or DEFAULT_OUTPUT_FORMAT
    ).strip()

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    try:
        response = requests.post(
            url,
            params={"output_format": output_format},
            headers={
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": text,
                "model_id": model_id,
                "voice_settings": {
                    "stability": 0.68 if role == "founder_chief" else 0.55,
                    **({"speed": 0.88} if role == "founder_chief" else ({"speed": 0.92} if role == "founder_piper" else {})),
                    "similarity_boost": 0.88 if role == "founder_chief" else 0.78,
                    "style": 0.05 if role == "founder_chief" else (0.10 if role == "founder_piper" else 0.18),
                    "use_speaker_boost": True,
                },
            },
            timeout=75,
        )
    except requests.RequestException as exc:
        raise SyncVoiceProviderError("ElevenLabs could not be reached.") from exc

    if response.status_code >= 400:
        # Do not expose provider response bodies, which can contain account details.
        raise SyncVoiceProviderError(
            "Voice provider rejected synthesis.",
            upstream_status=response.status_code,
        )

    if not response.content:
        raise SyncVoiceProviderError("ElevenLabs returned empty audio.")

    return SyncVoiceAudio(
        content=response.content,
        content_type=response.headers.get("content-type") or "audio/mpeg",
        voice_id=voice_id,
        model_id=model_id,
        request_id=response.headers.get("request-id") or "",
        character_cost=response.headers.get("character-cost") or "",
    )
