from __future__ import annotations

from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from user_accounts.services.sync_alert_operational_sources import refresh_operational_sync_alerts
from user_accounts.services.sync_alerts import refresh_sync_alerts

from .github_oidc import CalendarOIDCError, verify_calendar_runtime_token
from .sync_runner import sync_due_connections
from .travel_monitor import refresh_due_trip_monitors


class CalendarRuntimeAPIView(APIView):
    """GitHub-OIDC protected entry point for unattended calendar, travel and SYNC alerts."""

    authentication_classes = []
    permission_classes = []

    def post(self, request):
        authorization = str(request.headers.get("Authorization") or "").strip()
        if not authorization.lower().startswith("bearer "):
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        token = authorization.split(" ", 1)[1].strip()
        try:
            claims = verify_calendar_runtime_token(token)
        except CalendarOIDCError:
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        from sync_ai.assist_followup_worker import run_due_followups
        followup_result = run_due_followups()

        calendar_result = sync_due_connections()
        travel_result = refresh_due_trip_monitors()

        # Alert intelligence is intentionally bounded. The runtime is hit by a
        # frequent GitHub schedule and previously tried to build finance,
        # health and calendar context for every active user in one web request,
        # which exceeded Gunicorn's worker timeout.
        alert_batch_size = 6
        slot = int(timezone.now().timestamp() // 300)
        alert_result = refresh_sync_alerts(
            user_limit=alert_batch_size,
            user_offset=slot * alert_batch_size,
        )
        operational_alert_result = refresh_operational_sync_alerts()
        from sync_ai.assist_chief_views import refresh_due_sydney_sports, refresh_due_sydney_daily_review
        sports_result = refresh_due_sydney_sports()
        daily_result = refresh_due_sydney_daily_review()
        from sync_ai.assist_assignment_views import run_pending_sydney_qa
        qa_result = run_pending_sydney_qa()
        from sync_ai.assist_chief_views import refresh_due_sydney_property_review
        property_result = refresh_due_sydney_property_review()
        return Response(
            {
                "ok": True,
                "ran_at": timezone.now().isoformat(),
                "identity": f"github:{claims.get('run_id') or 'scheduled'}",
                **calendar_result,
                "travel_monitoring": travel_result,
                "sync_alerts": alert_result,
                "sync_operational_alerts": operational_alert_result,
                "sydney_sports": sports_result,
                "sydney_daily_review": daily_result,
                "sydney_qa": qa_result,
                "sydney_property": property_result,
                "sydney_followups": followup_result,
            }
        )
