from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import CustomerHealthProfile

ACTIVE_WORKOUT_KEY = "_active_workout"
MAX_WORKOUT_HISTORY = 500
DELETED_WORKOUT_KEY = "_deleted_workout_ids"


def _profile_for_user(user, *, lock: bool = False) -> CustomerHealthProfile:
    queryset = CustomerHealthProfile.objects
    if lock:
        queryset = queryset.select_for_update()

    profile, _created = queryset.get_or_create(user=user)
    return profile


def _clean_session(value):
    return deepcopy(value) if isinstance(value, dict) else None


def _session_identity(session: dict) -> str:
    if isinstance(session.get("session"), dict):
        session = session["session"]
    return str(
        session.get("id")
        or session.get("session_id")
        or session.get("client_session_id")
        or ""
    ).strip()


def _manual_number(value):
    raw = str(value if value is not None else "").strip()
    if not re.fullmatch(r"\d{1,4}(?:\.\d{1,3})?", raw):
        raise ValueError("Enter the actual load as a number.")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("Invalid load.") from exc
    if not 0 <= number <= 2000:
        raise ValueError("Load is outside the supported range.")
    return number.normalize().to_eng_string() if number == 0 or number < 1 else format(number.normalize(), "f")


def _manual_signature(day, exercises, *, loose=False):
    ordered = []
    for exercise in exercises:
        name = " ".join(str(exercise.get("name") or "").casefold().split())
        sets = []
        for row in exercise.get("set_logs", []):
            reps = str(row.get("actual_reps") if row.get("actual_reps") is not None else row.get("reps", "")).strip()
            weight = _manual_number(row.get("actual_weight", row.get("weight")))
            unit = str(row.get("weight_unit") or "").lower().replace("lbs", "lb")
            if not name or not re.fullmatch(r"[1-9]\d{0,2}", reps):
                raise ValueError("Missing actual set data.")
            values = [int(reps), weight, unit, str(row.get("set_type") or "working")]
            if not loose:
                values.extend([str(row.get("reps_basis") or "total"), str(row.get("weight_basis") or "unspecified")])
            sets.append(values)
        if not sets:
            raise ValueError("Missing actual set data.")
        ordered.append([name, sets])
    return sha256(json.dumps([day, sorted(ordered, key=lambda item: item[0])], separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _build_manual_workout(payload, profile):
    if not isinstance(payload, dict):
        raise ValueError("A reviewed workout is required.")
    day = str(payload.get("date") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("Enter the actual workout date.")
    selected_date = date.fromisoformat(day)
    snapshot = profile.snapshot_json if isinstance(profile.snapshot_json, dict) else {}
    try:
        zone = ZoneInfo(str((profile.profile_json or {}).get("timezone") or snapshot.get("timezone") or "America/Chicago"))
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("America/Chicago")
    if selected_date > timezone.now().astimezone(zone).date():
        raise ValueError("The workout date cannot be in the future.")
    rows = payload.get("exercises")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 40:
        raise ValueError("Enter at least one exercise and no more than 40.")
    duration = payload.get("duration_minutes")
    if duration in ("", None):
        duration = None
    elif not isinstance(duration, (int, str)) or isinstance(duration, bool) or not str(duration).isdigit() or not 1 <= int(duration) <= 720:
        raise ValueError("Enter actual elapsed minutes, or leave duration unknown.")
    else:
        duration = int(duration)
    notes = str(payload.get("notes") or "").strip()
    if len(notes) > 2000:
        raise ValueError("Notes are too long.")
    exercises = []
    total_sets = 0
    for index, exercise in enumerate(rows):
        if not isinstance(exercise, dict):
            raise ValueError("Invalid exercise.")
        name = " ".join(str(exercise.get("name") or "").split())
        sets = exercise.get("sets")
        if not name or len(name) > 120 or not isinstance(sets, list) or not 1 <= len(sets) <= 30:
            raise ValueError("Every exercise needs a name and actual sets.")
        logs = []
        for ordinal, row in enumerate(sets):
            if not isinstance(row, dict):
                raise ValueError("Invalid actual set.")
            reps = str(row.get("reps") or "").strip()
            if not re.fullmatch(r"[1-9]\d{0,2}", reps) or not 1 <= int(reps) <= 100:
                raise ValueError("Enter actual reps from 1 to 100.")
            weight = _manual_number(row.get("weight"))
            unit = str(row.get("unit") or "").strip().lower()
            basis = str(row.get("weight_basis") or "").strip()
            reps_basis = str(row.get("reps_basis") or "").strip()
            set_type = str(row.get("set_type") or "").strip()
            if set_type not in {"working","warmup"}:
                raise ValueError("Confirm whether each set was working or warm-up.")
            if basis not in {"total","per_hand","per_side","bodyweight","unspecified"} or reps_basis not in {"total","each_side"}:
                raise ValueError("Confirm repetition and load conventions.")
            if basis == "bodyweight":
                if Decimal(weight) != 0 or unit not in {"","lb","kg"}:
                    raise ValueError("Bodyweight must have zero external load.")
                unit = ""
            elif Decimal(weight) < 0 or unit not in {"lb","kg"}:
                raise ValueError("Confirm pounds or kilograms.")
            logs.append({"id": f"manual-{index+1}-set-{ordinal+1}","set_type":set_type,"actual_reps":reps,"reps":reps,"actual_weight":weight,"weight":weight,
                        "weight_unit":unit,"weight_basis":basis,"reps_basis":reps_basis,
                        "set_duration_seconds":None,"manual_reported":True})
        total_sets += len(logs)
        exercises.append({"id":f"manual-exercise-{index+1}","name":name,"completed":True,"skipped":False,"set_logs":logs})
    if total_sets > 100:
        raise ValueError("A manual workout is limited to 100 sets.")
    digest = _manual_signature(day, exercises)
    return {"id":f"manual-{day}-{digest[:24]}","manual_fingerprint":digest,"workout_name":"Logged workout",
            "status":"completed","source":"manual_history","manual_entry":True,"ymd":day,"actual_completion_date":day,
            "completed_at":day,"finished_at":day,"completion_time_unknown":True,
            "duration_known":duration is not None,"total_seconds":duration*60 if duration is not None else None,
            "active_seconds":None,"rest_seconds":None,"idle_seconds":None,"completed_sets":total_sets,
            "working_sets":sum(row["set_type"]=="working" for e in exercises for row in e["set_logs"]),
            "warmup_sets":sum(row["set_type"]=="warmup" for e in exercises for row in e["set_logs"]),
            "scheduled_instance_completed":False,"completion_notes":notes,"exercises":exercises}


class HealthWorkoutSessionsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = _profile_for_user(request.user)
        history = profile.history_json if isinstance(profile.history_json, list) else []

        return Response(
            {
                "count": len(history),
                "results": history,
                "updated_at": profile.updated_at,
            },
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def post(self, request):
        if "manual_history" in request.data:
            if set(request.data.keys()) != {"manual_history"}:
                return Response({"detail":"Manual history must be a separate action."}, status=400)
            return self._save_manual_history(request)
        session = _clean_session(request.data.get("session"))
        if not session:
            return Response(
                {"detail": "A workout session object is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session_id = _session_identity(session)
        if not session_id:
            return Response(
                {"detail": "Workout session id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        saved_at = timezone.now().isoformat()
        session["server_saved_at"] = saved_at
        session.setdefault("status", "completed")

        profile = _profile_for_user(request.user, lock=True)
        history = list(profile.history_json or [])
        if session_id in (profile.snapshot_json or {}).get(DELETED_WORKOUT_KEY, []):
            return Response({"detail": "This workout was deleted.", "code": "workout_deleted"}, status=status.HTTP_409_CONFLICT)

        next_history = [
            item
            for item in history
            if not (
                isinstance(item, dict)
                and _session_identity(item) == session_id
            )
        ]
        next_history.insert(0, session)
        next_history = next_history[:MAX_WORKOUT_HISTORY]

        snapshot = dict(profile.snapshot_json or {})
        active = snapshot.get(ACTIVE_WORKOUT_KEY)
        if isinstance(active, dict):
            active_session = active.get("session")
            if isinstance(active_session, dict) and _session_identity(active_session) == session_id:
                snapshot.pop(ACTIVE_WORKOUT_KEY, None)

        profile.history_json = next_history
        profile.snapshot_json = snapshot
        profile.save(update_fields=["history_json", "snapshot_json", "updated_at"])

        return Response(
            {
                "saved": True,
                "session": session,
                "count": len(next_history),
                "updated_at": profile.updated_at,
            },
            status=status.HTTP_200_OK,
        )


    def _save_manual_history(self, request):
        # Transaction on post() holds this owner-only row lock. Never touch the
        # dedicated active-workout snapshot or schedule when backfilling history.
        profile = _profile_for_user(request.user, lock=True)
        try:
            session = _build_manual_workout(request.data["manual_history"], profile)
        except (ValueError, TypeError):
            return Response({"detail":"Invalid historical date, actual set count, unit, convention or duration. Review your entry."}, status=400)
        history = list(profile.history_json or [])
        if session["id"] in (profile.snapshot_json or {}).get(DELETED_WORKOUT_KEY, []):
            return Response({"detail":"This matching historical workout was deleted. Review your history first."}, status=409)
        loose = _manual_signature(session["ymd"],session["exercises"],loose=True)
        active = (profile.snapshot_json or {}).get(ACTIVE_WORKOUT_KEY) or {}
        active_session = active.get("session") if isinstance(active, dict) else None
        if isinstance(active_session, dict):
            active_day = str(active_session.get("actual_completion_date") or active_session.get("ymd") or active_session.get("started_at") or "")[:10]
            if active_day == session["ymd"] and any(isinstance(e,dict) and e.get("set_logs") for e in active_session.get("exercises") or []):
                return Response({"detail":"An active workout already has recorded sets for that date. Review it first; it has not been changed."}, status=409)
        for row in history:
            if not isinstance(row, dict):
                continue
            existing = row.get("session") if isinstance(row.get("session"), dict) else row
            if _session_identity(existing) == session["id"] and existing.get("manual_fingerprint") == session["manual_fingerprint"]:
                try:
                    same = _manual_signature(session["ymd"],existing.get("exercises") or []) == session["manual_fingerprint"]
                except (ValueError,TypeError,AttributeError):
                    same = False
                if not same:
                    return Response({"detail":"The matching workout was edited. Review the existing entry."}, status=409)
                return Response({"saved":True,"replayed":True,"session":existing,"count":len(history),"updated_at":profile.updated_at})
            if str(existing.get("actual_completion_date") or existing.get("ymd") or existing.get("finished_at") or existing.get("completed_at") or "")[:10] != session["ymd"]:
                continue
            try:
                if _manual_signature(session["ymd"],existing.get("exercises") or [],loose=True) == loose:
                    return Response({"detail":"A matching workout is already in history. Review it before adding another."}, status=409)
            except (ValueError, TypeError, AttributeError):
                continue
        session["server_saved_at"] = timezone.now().isoformat()
        profile.history_json = [session, *history][:MAX_WORKOUT_HISTORY]
        profile.save(update_fields=["history_json", "updated_at"])
        return Response({"saved":True,"replayed":False,"session":session,"count":len(profile.history_json),"updated_at":profile.updated_at})


    @transaction.atomic
    def delete(self, request):
        session_id = str(request.query_params.get("session_id") or "").strip()
        if not session_id:
            return Response({"detail": "Workout session id is required."}, status=status.HTTP_400_BAD_REQUEST)
        profile = _profile_for_user(request.user, lock=True)
        snapshot = dict(profile.snapshot_json or {})
        deleted = list(snapshot.get(DELETED_WORKOUT_KEY) or [])
        history = list(profile.history_json or [])
        exists = any(isinstance(row, dict) and _session_identity(row) == session_id for row in history)
        if not exists and session_id not in deleted:
            return Response({"detail": "Workout record not found."}, status=status.HTTP_404_NOT_FOUND)
        if session_id not in deleted:
            deleted.append(session_id)
        snapshot[DELETED_WORKOUT_KEY] = deleted
        profile.history_json = [row for row in history if not (isinstance(row, dict) and _session_identity(row) == session_id)]
        profile.snapshot_json = snapshot
        profile.save(update_fields=["history_json", "snapshot_json", "updated_at"])
        return Response({"deleted": True, "session_id": session_id}, status=status.HTTP_200_OK)


class HealthActiveWorkoutView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = _profile_for_user(request.user)
        snapshot = dict(profile.snapshot_json or {})
        active = snapshot.get(ACTIVE_WORKOUT_KEY)

        return Response(
            {
                "active_workout": active if isinstance(active, dict) else None,
                "updated_at": profile.updated_at,
            },
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def put(self, request):
        session = _clean_session(request.data.get("session"))
        if not session:
            return Response(
                {"detail": "An active workout session object is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session_id = _session_identity(session)
        if not session_id:
            return Response(
                {"detail": "Workout session id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        state = {
            "session": session,
            "planner_item_id": str(request.data.get("planner_item_id") or ""),
            "workout_id": str(request.data.get("workout_id") or ""),
            "saved_at": timezone.now().isoformat(),
            "version": 1,
        }

        profile = _profile_for_user(request.user, lock=True)
        snapshot = dict(profile.snapshot_json or {})
        if session_id in snapshot.get(DELETED_WORKOUT_KEY, []):
            return Response({"detail": "This workout was deleted.", "code": "workout_deleted"}, status=status.HTTP_409_CONFLICT)
        if any(isinstance(item, dict) and _session_identity(item) == session_id
               for item in (profile.history_json or [])):
            return Response({"detail": "This workout is already recorded in history.",
                             "code": "workout_already_saved"}, status=status.HTTP_409_CONFLICT)
        existing = snapshot.get(ACTIVE_WORKOUT_KEY)
        if isinstance(existing, dict) and isinstance(existing.get("session"), dict):
            existing_id = _session_identity(existing["session"])
            if existing_id and existing_id != session_id:
                return Response({"detail": "Resume or finish the existing workout before starting another.",
                                 "code": "active_workout_conflict",
                                 "active_workout": existing}, status=status.HTTP_409_CONFLICT)
        snapshot[ACTIVE_WORKOUT_KEY] = state
        profile.snapshot_json = snapshot
        profile.save(update_fields=["snapshot_json", "updated_at"])

        return Response(
            {
                "saved": True,
                "active_workout": state,
                "updated_at": profile.updated_at,
            },
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def delete(self, request):
        profile = _profile_for_user(request.user, lock=True)
        snapshot = dict(profile.snapshot_json or {})
        expected_id = str(request.query_params.get("session_id") or "").strip()
        active = snapshot.get(ACTIVE_WORKOUT_KEY)
        if request.query_params.get("discard_empty") == "true":
            # This distinct action never removes history or a workout with a
            # recorded set. Lock and tombstone the matching empty draft before
            # responding so another stale checkpoint cannot resurrect it.
            if not expected_id:
                return Response({"detail": "Workout session id is required."}, status=400)
            deleted = list(snapshot.get(DELETED_WORKOUT_KEY) or [])
            if any(isinstance(row, dict) and _session_identity(row) == expected_id
                   for row in (profile.history_json or [])):
                return Response({"detail": "Workout is in History; no record was changed."}, status=409)
            if not isinstance(active, dict) or not isinstance(active.get("session"), dict):
                if expected_id in deleted:
                    return Response({"cleared": True, "discarded_session_id": expected_id, "empty_only": True})
                return Response({"detail": "Matching active workout not found."}, status=404)
            draft = active["session"]
            if _session_identity(draft) != expected_id:
                return Response({"detail": "A different workout is active.", "code": "active_workout_conflict"}, status=409)
            exercises = draft.get("exercises")
            if (draft.get("status") != "active" or draft.get("source") != "user_led_workout" or
                    not isinstance(exercises, list) or not exercises or draft.get("set_logs") or
                    any(not isinstance(row, dict) or row.get("set_logs") != [] for row in exercises)):
                return Response({"detail": "Only an empty Open Workout draft can be discarded here. Finish or review recorded sets instead.", "code": "workout_not_empty"}, status=409)
            if expected_id not in deleted:
                deleted.append(expected_id)
            snapshot[DELETED_WORKOUT_KEY] = deleted
            snapshot.pop(ACTIVE_WORKOUT_KEY, None)
            profile.snapshot_json = snapshot
            profile.save(update_fields=["snapshot_json", "updated_at"])
            return Response({"cleared": True, "discarded_session_id": expected_id, "empty_only": True})
        if expected_id and isinstance(active, dict) and isinstance(active.get("session"), dict) and _session_identity(active["session"]) != expected_id:
            return Response({"detail": "A different workout is active.", "code": "active_workout_conflict"}, status=status.HTTP_409_CONFLICT)
        existed = ACTIVE_WORKOUT_KEY in snapshot
        snapshot.pop(ACTIVE_WORKOUT_KEY, None)
        profile.snapshot_json = snapshot
        profile.save(update_fields=["snapshot_json", "updated_at"])

        return Response(
            {
                "cleared": existed,
                "updated_at": profile.updated_at,
            },
            status=status.HTTP_200_OK,
        )
