from __future__ import annotations

import hashlib
import hmac
import re

from django.conf import settings
from django.db import transaction
from rest_framework import status
from rest_framework.response import Response

from platform_growth.models import GrowthChannelConnection, PlatformAutomationRule
from platform_growth.services.automation_engine import evaluate_rules
from platform_growth.services.meta import record_meta_event, record_possible_message
from platform_growth.views import MetaWebhookEventAPIView as BaseMetaWebhookEventAPIView


MAX_BODY_BYTES = 262144
MAX_ENTRIES = 50
MAX_CHANGES = 50
MAX_MESSAGES = 50
SIGNATURE = re.compile(r"sha256=[0-9a-fA-F]{64}")


def _clean_string(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def _referral(value):
    if not isinstance(value, dict):
        return {}
    allowed = ("post_id", "source_post_id", "media_id", "ad_id", "ref", "source", "type")
    return {key: _clean_string(value[key], 255) for key in allowed if isinstance(value.get(key), str)}


def _safe_legacy_change(change):
    """Retain only existing message contract and bounded data; never store raw events."""
    if not isinstance(change, dict) or change.get("field") != "messages":
        return None
    value = change.get("value")
    if not isinstance(value, dict) or not isinstance(value.get("messages"), list):
        return None
    messages = []
    for item in value["messages"][:MAX_MESSAGES]:
        if not isinstance(item, dict):
            continue
        sender = _clean_string(item.get("from"), 180)
        message_id = _clean_string(item.get("id"), 180)
        if not sender or not message_id or len(str(item.get("id"))) > 180 or len(str(item.get("from"))) > 180:
            continue
        body = item.get("text")
        if isinstance(body, dict):
            body = body.get("body")
        if not isinstance(body, str):
            continue
        messages.append({
            "from": sender,
            "id": message_id,
            "text": {"body": _clean_string(body, 4000)},
            "referral": _referral(item.get("referral")),
            "context": _referral(item.get("context")),
        })
    if not messages:
        return None
    return {"field": "messages", "value": {
        "messages": messages, "referral": _referral(value.get("referral")),
        "context": _referral(value.get("context")),
    }}


class MetaWebhookEventAPIView(BaseMetaWebhookEventAPIView):
    """Only verified Meta POSTs from configured, unambiguous connected accounts.

    GET handshake is separate. No outbound actions or new provider calls.
    Unsupported event shapes (including standard Messenger entries pending
    separate verification) are acknowledged but not ingested.
    """

    def post(self, request):
        secret = getattr(settings, "META_APP_SECRET", "")
        if not isinstance(secret, str) or not secret.strip():
            return Response({"detail": "Webhook unavailable."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # Read the raw HTTP body before DRF parses JSON, without reconstructing it.
        raw = request.body
        if len(raw) > MAX_BODY_BYTES:
            return Response({"detail": "Payload too large."}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        supplied = request.headers.get("X-Hub-Signature-256", "")
        if not SIGNATURE.fullmatch(supplied):
            return Response({"detail": "Invalid signature."}, status=status.HTTP_403_FORBIDDEN)
        expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied.lower(), expected):
            return Response({"detail": "Invalid signature."}, status=status.HTTP_403_FORBIDDEN)

        payload = request.data
        if not isinstance(payload, dict):
            return Response({"detail": "Invalid payload."}, status=status.HTTP_400_BAD_REQUEST)
        object_name = payload.get("object")
        entries = payload.get("entry")
        if object_name not in ("page", "instagram", "whatsapp_business_account") or not isinstance(entries, list):
            return Response({"ok": True, "event_ids": []}, status=status.HTTP_202_ACCEPTED)

        created_events = []
        for entry in entries[:MAX_ENTRIES]:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id or len(entry_id) > 180:
                continue
            changes = entry.get("changes")
            if not isinstance(changes, list):
                continue
            # Serialize concurrent deliveries for this connection; refuse ambiguous
            # account mapping, disconnected or unowned account payloads.
            with transaction.atomic():
                connections = list(GrowthChannelConnection.objects.select_for_update().filter(
                    external_account_id=entry_id,
                    provider__in=(GrowthChannelConnection.Provider.META, GrowthChannelConnection.Provider.INSTAGRAM),
                    status=GrowthChannelConnection.Status.CONNECTED,
                    created_by__is_active=True,
                ).order_by("id")[:2])
                if len(connections) != 1:
                    continue
                owner = connections[0].created_by
                for idx, change in enumerate(changes[:MAX_CHANGES]):
                    safe = _safe_legacy_change(change)
                    if safe is None:
                        continue
                    saved = record_possible_message(safe, entry_id=entry_id)
                    if not saved:
                        continue
                    event = record_meta_event(
                        {"entry_id": entry_id, "message_count": saved},
                        event_type=f"meta.{object_name}.change.{idx}",
                    )
                    created_events.append(event.id)
                    evaluate_rules(
                        PlatformAutomationRule.TriggerType.INBOUND_MESSAGE_RECEIVED,
                        payload={"object": object_name, "entry_id": entry_id, "message_count": saved},
                        user=owner, owner_scoped=True,
                    )
        return Response({"ok": True, "event_ids": created_events}, status=status.HTTP_202_ACCEPTED)
