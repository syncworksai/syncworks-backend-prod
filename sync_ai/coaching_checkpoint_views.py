"""Private, default-off coaching checkpoint API. No evaluator or voice routes."""
import os
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from .coaching_memory import (
    CONSENT_VERSION, CoachingConflict, CoachingDenied, begin_practice,
    read_practice, save_answer, correct_latest_answer, delete_practice,
)


class CoachingThrottle(UserRateThrottle):
    scope = "synccoach_checkpoint"

    def get_rate(self):
        return "60/hour"


class SyncCoachCheckpointView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    throttle_classes = [CoachingThrottle]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def _run(self, operation, *, status=200):
        try:
            return Response(operation(), status=status)
        except CoachingDenied:
            return Response({"detail": "Coaching access or consent unavailable."}, status=403)
        except CoachingConflict as exc:
            return Response({"detail": str(exc)}, status=409)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid coaching request."}, status=400)

    def get(self, request):
        return self._run(lambda: {
            "practice": read_practice(request.user),
            "memory_writes_enabled": os.getenv("SYNCCOACH_MEMORY_ENABLED") == "true",
            "consent_version": CONSENT_VERSION,
            "evaluation_available": False,
        })

    def post(self, request):
        data = request.data
        if not isinstance(data, dict):
            return Response({"detail": "Expected a JSON object."}, status=400)
        action = data.get("action")
        fields = {
            "begin": {"consent", "category", "goal", "question"},
            "answer": {"practice_id", "revision", "answer"},
            "correct": {"practice_id", "revision", "attempt_id", "answer"},
        }
        if not isinstance(action, str) or action not in fields or set(data) != fields[action] | {"action"}:
            return Response({"detail": "Unsupported action or fields."}, status=400)
        fn = {"begin": begin_practice, "answer": save_answer, "correct": correct_latest_answer}[action]
        return self._run(lambda: {"practice": fn(request.user, **{k: data[k] for k in fields[action]})},
                         status=201 if action == "begin" else 200)

    def delete(self, request):
        data = request.data
        if not isinstance(data, dict) or set(data) != {"practice_id", "revision"}:
            return Response({"detail": "Current practice ID and revision required."}, status=400)
        return self._run(lambda: {"deleted": delete_practice(request.user, **data)})
