from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Callable

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from platform_growth.models import (
    GrowthAutomationRecipe,
    GrowthChannelConnection,
    GrowthContentDraft,
    GrowthContentQueueItem,
    GrowthScheduledPostJob,
    PlatformLead,
)
from platform_growth.services.founder_publishing import prepare_due, publish_due


@dataclass(frozen=True)
class RuntimeResult:
    status: str
    message: str
    data: dict


def _next_run(recipe: GrowthAutomationRecipe, now):
    schedule = recipe.recipe.get("schedule") or {}
    minutes = max(15, int(schedule.get("interval_minutes") or 60))
    return now + timedelta(minutes=minutes)


def recipe_is_due(recipe: GrowthAutomationRecipe, now=None) -> bool:
    now = now or timezone.now()
    value = (recipe.metadata or {}).get("next_run_at")
    if not value:
        return True
    parsed = parse_datetime(str(value))
    return not parsed or parsed <= now


def _create_social_draft(recipe: GrowthAutomationRecipe) -> RuntimeResult:
    config = recipe.recipe or {}
    template = config.get("template") or {}
    title = str(template.get("title") or "Scheduled social draft").strip()
    body = str(template.get("body") or "").strip()
    if not body:
        return RuntimeResult("SKIPPED", "No approved template body configured.", {})

    draft = GrowthContentDraft.objects.create(
        title=title[:180],
        body=body,
        source="BOT_RUNTIME",
        status=GrowthContentDraft.Status.DRAFT,
        created_by=recipe.created_by,
        metadata={
            "automation_recipe_id": recipe.id,
            "bot_key": config.get("bot_key", "content_calendar"),
            "requires_approval": True,
            "target_platform": str(config.get("target_platform") or "facebook").lower(),
            "media_url": str(template.get("media_url") or "").strip(),
        },
    )
    return RuntimeResult(
        "COMPLETED",
        "Created an approval-required social draft.",
        {"draft_id": draft.id, "outbound_sent": False},
    )


def _create_lead_follow_up_drafts(recipe: GrowthAutomationRecipe) -> RuntimeResult:
    config = recipe.recipe or {}
    age_hours = max(1, int(config.get("lead_age_hours") or 24))
    limit = min(25, max(1, int(config.get("max_items_per_run") or 10)))
    cutoff = timezone.now() - timedelta(hours=age_hours)

    leads = PlatformLead.objects.filter(
        status__in=[PlatformLead.Status.NEW, PlatformLead.Status.QUALIFIED],
        last_activity_at__lte=cutoff,
    )
    if recipe.created_by_id:
        leads = leads.filter(assigned_to=recipe.created_by)
    leads = leads.order_by("last_activity_at", "id")[:limit]

    created = []
    for lead in leads:
        exists = GrowthContentDraft.objects.filter(
            source="BOT_RUNTIME",
            created_by=recipe.created_by,
            metadata__bot_key="lead_follow_up",
            metadata__lead_id=lead.id,
            status__in=[
                GrowthContentDraft.Status.DRAFT,
                GrowthContentDraft.Status.READY,
                GrowthContentDraft.Status.APPROVED,
            ],
        ).exists()
        if exists:
            continue
        name = (lead.full_name or "there").strip() or "there"
        draft = GrowthContentDraft.objects.create(
            title=f"Follow up: {name}"[:180],
            body=f"Hi {name}, just following up to see if we can help with what you need.",
            source="BOT_RUNTIME",
            status=GrowthContentDraft.Status.DRAFT,
            created_by=recipe.created_by,
            metadata={
                "automation_recipe_id": recipe.id,
                "bot_key": "lead_follow_up",
                "lead_id": lead.id,
                "requires_approval": True,
            },
        )
        created.append(draft.id)

    return RuntimeResult(
        "COMPLETED",
        f"Prepared {len(created)} approval-required lead follow-up draft(s).",
        {"draft_ids": created, "outbound_sent": False},
    )


HANDLERS: dict[str, Callable[[GrowthAutomationRecipe], RuntimeResult]] = {
    "content_calendar": _create_social_draft,
    "lead_follow_up": _create_lead_follow_up_drafts,
}


def run_recipe(recipe: GrowthAutomationRecipe, *, force=False, now=None) -> RuntimeResult:
    now = now or timezone.now()
    if not recipe.is_active:
        return RuntimeResult("SKIPPED", "Recipe is disabled.", {})
    if not force and not recipe_is_due(recipe, now=now):
        return RuntimeResult("SKIPPED", "Recipe is not due yet.", {})

    bot_key = str((recipe.recipe or {}).get("bot_key") or "").strip()
    handler = HANDLERS.get(bot_key)
    if not handler:
        result = RuntimeResult("SKIPPED", f"No runtime handler registered for '{bot_key}'.", {})
    else:
        try:
            result = handler(recipe)
        except Exception as exc:
            result = RuntimeResult("FAILED", str(exc), {})

    metadata = dict(recipe.metadata or {})
    metadata.update(
        {
            "last_runtime_status": result.status,
            "last_runtime_message": result.message,
            "last_runtime_result": result.data,
            "last_runtime_at": now.isoformat(),
            "next_run_at": _next_run(recipe, now).isoformat(),
        }
    )
    recipe.last_run_at = now
    recipe.metadata = metadata
    recipe.save(update_fields=["last_run_at", "metadata", "updated_at"])
    return result


def prepare_due_scheduled_posts(*, limit=50, now=None):
    """Legacy queue rows stay internal; only sealed founder entries can advance."""
    return prepare_due(limit=limit,now=now)


def publish_ready_scheduled_posts(*, limit=25, now=None):
    """Default off; no client-written READY status is a publishing permission."""
    return publish_due(limit=limit,now=now)


def run_due_recipes(*, limit=100, now=None) -> list[tuple[int, RuntimeResult]]:
    now = now or timezone.now()
    recipes = GrowthAutomationRecipe.objects.filter(is_active=True).order_by("id")[:limit]
    output = []
    for recipe in recipes:
        if recipe_is_due(recipe, now=now):
            output.append((recipe.id, run_recipe(recipe, now=now)))
    return output
