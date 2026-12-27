from __future__ import annotations

from django.urls import path

from .views import (
    CustomerHealthMeView,
    HealthBetaFeedbackView,
    HealthGodModeFeedbackListView,
    HealthGodModeFeedbackDetailView,
    HealthAIStatusView,
    HealthCoachChatView,
    NutritionAnalyzeView,
    RedeemHealthAIPromoView,
    RedeemHealthAccessCodeView,
)
from .voice_views import (
    HealthVoiceOptionsView,
    HealthVoiceSpeakView,
)
from .forge_voice_views import ForgeVoiceSpeakView
from .realtime_voice_pilot import HealthRealtimeVoiceReadinessView
from .realtime_voice_webhook import health_realtime_terminal_webhook
from .workout_progression import HealthWorkoutProgressionView
from .workout_views import (
    HealthActiveWorkoutView,
    HealthWorkoutSessionsView,
)

app_name = "customer_health"

urlpatterns = [
    path("forge/voice/speak/", ForgeVoiceSpeakView.as_view(), name="forge-voice-speak"),
    path(
        "beta-feedback/",
        HealthBetaFeedbackView.as_view(),
        name="beta-feedback",
    ),
    path(
        "god-mode/beta-feedback/",
        HealthGodModeFeedbackListView.as_view(),
        name="god-mode-beta-feedback",
    ),
    path(
        "god-mode/beta-feedback/<int:feedback_id>/",
        HealthGodModeFeedbackDetailView.as_view(),
        name="god-mode-beta-feedback-detail",
    ),
    path(
        "ai/status/",
        HealthAIStatusView.as_view(),
        name="ai-status",
    ),
    path(
        "coach/chat/",
        HealthCoachChatView.as_view(),
        name="coach-chat",
    ),
    path(
        "ai/redeem-promo/",
        RedeemHealthAIPromoView.as_view(),
        name="ai-redeem-promo",
    ),
    path(
        "me/",
        CustomerHealthMeView.as_view(),
        name="me",
    ),
    path(
        "redeem-access-code/",
        RedeemHealthAccessCodeView.as_view(),
        name="redeem-access-code",
    ),
    path(
        "nutrition/analyze/",
        NutritionAnalyzeView.as_view(),
        name="nutrition-analyze",
    ),
    path("voice/live-terminal/", health_realtime_terminal_webhook, name="voice-live-terminal"),
    path("voice/live-readiness/", HealthRealtimeVoiceReadinessView.as_view(), name="voice-live-readiness"),
    path(
        "voice/options/",
        HealthVoiceOptionsView.as_view(),
        name="voice-options",
    ),
    path(
        "voice/speak/",
        HealthVoiceSpeakView.as_view(),
        name="voice-speak",
    ),
    path("workout-sessions/progression/", HealthWorkoutProgressionView.as_view(), name="workout-progression"),
    path(
        "workout-sessions/",
        HealthWorkoutSessionsView.as_view(),
        name="workout-sessions",
    ),
    path(
        "workout-sessions/active/",
        HealthActiveWorkoutView.as_view(),
        name="active-workout",
    ),
]
