from __future__ import annotations

import os
import time

from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from user_accounts.models import AuditLog

from .voice import (
    SyncVoiceConfigurationError,
    SyncVoiceProviderError,
    configured_model_id,
    VOICE_ROLES,
    configured_voice_id,
    elevenlabs_configured,
    synthesize_sync_voice,
)


class SyncVoiceThrottle(UserRateThrottle):
    scope = "sync_ai"

    def get_rate(self):
        return (os.getenv("ELEVENLABS_SYNC_RATE_LIMIT") or "20/hour").strip()


class SyncVoiceStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {
                "configured": elevenlabs_configured(),
                "provider": "elevenlabs",
                "voice_id": configured_voice_id(),
                "model": configured_model_id(),
                "browser_fallback": True,
                "roles": {
                    role: {"configured": role != "health" and bool(configured_voice_id(role)) and elevenlabs_configured(),
                           "label": {"sync": "SYNC", "forge": "SYNC Voice / Forge",
                                     "female_assistant": "Gemma / Female Assistant",
                                     "health": "Female Workout Voice / Health", "founder_chief": "Sydney", "founder_property": "Sarah", "founder_qa": "Kylee", "founder_piper": "Piper"}.get(role, role)}
                    for role in VOICE_ROLES if not role.startswith("founder_") or str(request.user.email or "").strip().lower() == "jacoblord7@outlook.com"
                },
            }
        )


class SyncVoiceSynthesizeView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [SyncVoiceThrottle]

    def post(self, request):
        role = str(request.data.get("role") or "sync").strip()
        if role.startswith("founder_") and str(request.user.email or "").strip().lower() != "jacoblord7@outlook.com":
            return Response({"detail": "Private pilot only."}, status=403)
        if role not in VOICE_ROLES:
            return Response({"detail": "Unsupported voice role."}, status=400)
        # Health voice has its own entitlement and shared $2 cost ledger.
        # The generic voice endpoint must not provide an unmetered alias.
        if role == "health":
            return Response({"detail": "Use the dedicated Health voice endpoint with verified usage.",
                             "code": "health_voice_requires_metered_route"}, status=403)
        text = str(request.data.get("text") or "").strip()
        if not text:
            return Response(
                {"detail": "text is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if role == "founder_piper" and len(text) > 300:
            return Response({"detail": "Piper voice preview is limited to 300 characters to protect the pilot budget."}, status=400)
        if len(text) > 10000:
            return Response(
                {"detail": "text is too long"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if role == "founder_piper":
            # Six bounded voice requests daily; existing Sydney limits are unchanged.
            day_start = timezone.localdate()
            count = AuditLog.objects.filter(
                actor=request.user, action="sync_voice.completed",
                created_at__date=day_start,
                metadata__role="founder_piper",
            ).count()
            if count >= 6:
                return Response({"detail": "Piper's daily ElevenLabs voice budget has been reached."}, status=429)

        started = time.monotonic()
        metadata = {
            "feature": "sync_voice",
            "provider": "elevenlabs",
            "voice_id": configured_voice_id(role),
            "role": role,
            "model": configured_model_id(),
            "user_id": str(request.user.id),
            "character_count": len(text),
        }

        try:
            audio = synthesize_sync_voice(text) if role == "sync" else synthesize_sync_voice(text, role=role)
        except SyncVoiceConfigurationError as exc:
            AuditLog.objects.create(
                actor=request.user,
                action="sync_voice.configuration_error",
                metadata={**metadata, "error": str(exc)[:240]},
            )
            return Response(
                {
                    "detail": "SYNC premium voice is not configured.",
                    "browser_fallback": True,
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except SyncVoiceProviderError as exc:
            AuditLog.objects.create(
                actor=request.user,
                action="sync_voice.provider_error",
                metadata={**metadata, "error": str(exc)[:240]},
            )
            return Response(
                {
                    "detail": "SYNC premium voice is temporarily unavailable.",
                    "browser_fallback": True,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        latency_ms = round((time.monotonic() - started) * 1000)
        AuditLog.objects.create(
            actor=request.user,
            action="sync_voice.completed",
            metadata={
                **metadata,
                "request_id": audio.request_id,
                "character_cost": audio.character_cost,
                "latency_ms": latency_ms,
            },
        )

        response = HttpResponse(audio.content, content_type=audio.content_type)
        response["Content-Disposition"] = 'inline; filename="sync-summary.mp3"'
        response["Cache-Control"] = "no-store"
        response["X-SYNC-Voice-ID"] = audio.voice_id
        response["X-SYNC-Voice-Model"] = audio.model_id
        return response
