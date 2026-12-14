"""Chief of Staff issue register and deterministic on-demand briefing for private pilot.

Cases are owner-entered and append-only. No claim of independent reconciliation or
mailbox access. Resolution requires an explicit owner action with a resolution note.
"""
from collections import Counter
from uuid import uuid4
from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from user_accounts.models import AuditLog
from .assist_pilot_views import _pilot
from .assist_daily_views import _build
from .assist_outlook_views import _settings, _latest
from .assist_assignment_views import _snapshot as assignment_snapshot
from .assist_property_portfolio import PropertyPortfolioBriefView

CREATED="sync_assist.chief.case_created"
CHANGED="sync_assist.chief.case_changed"
SEVERITIES={"HIGH","MEDIUM","LOW"}
AREAS={"PROPERTY","BUSINESS","GROWTH","FINANCE","PERSONAL"}
STATES={"OPEN","WAITING","RESOLVED"}
MAX_CASES=100

def _cases(user):
    records={}
    for event in AuditLog.objects.filter(actor=user,action__in=[CREATED,CHANGED]).order_by("id"):
        m=event.metadata or {}
        key=str(m.get("case_id") or "")
        if event.action==CREATED:
            if not key or key in records:continue
            records[key]={
                "id":key,"title":m.get("title",""),"details":m.get("details",""),
                "next_step":m.get("next_step",""),"category":m.get("category","BUSINESS"),
                "priority":m.get("priority","MEDIUM"),"status":"OPEN",
                "resolution_note":"","created_at":event.created_at.isoformat(),
                "updated_at":event.created_at.isoformat(),"source":"owner_entered",
            }
        elif key in records:
            state=str(m.get("status") or "")
            if state in STATES:
                records[key]["status"]=state
                records[key]["resolution_note"]=str(m.get("resolution_note") or "")
                records[key]["updated_at"]=event.created_at.isoformat()
    return sorted(records.values(),key=lambda x:(
        x["status"]=="RESOLVED",x["status"]=="WAITING",
        {"HIGH":0,"MEDIUM":1,"LOW":2}.get(x["priority"],2),x["created_at"]
    ))

class JarvisCasesView(APIView):
    permission_classes=[IsAuthenticated]
    def get(self,request):
        if not _pilot(request.user):return Response({"detail":"Private pilot only."},status=403)
        cases=_cases(request.user)
        return Response({"cases":cases,"counts":dict(Counter(x["status"] for x in cases)),
            "notice":"Owner-entered case files. Jarvis has not independently verified amounts or read associated email threads."})

    def post(self,request):
        if not _pilot(request.user):return Response({"detail":"Private pilot only."},status=403)
        title=str(request.data.get("title") or "").strip()
        details=str(request.data.get("details") or "").strip()
        next_step=str(request.data.get("next_step") or "").strip()
        category=str(request.data.get("category") or "").upper().strip()
        priority=str(request.data.get("priority") or "").upper().strip()
        if not title or len(title)>140 or len(details)>2000 or len(next_step)>500 or category not in AREAS or priority not in SEVERITIES:
            return Response({"detail":"Enter a valid title, details, next step, category and priority."},status=400)
        with transaction.atomic():
            from django.contrib.auth import get_user_model
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            if AuditLog.objects.filter(actor=request.user,action=CREATED).count()>=MAX_CASES:
                return Response({"detail":"Private pilot case limit reached."},status=429)
            case_id=str(uuid4())
            AuditLog.objects.create(actor=request.user,action=CREATED,metadata={
                "case_id":case_id,"title":title,"details":details,
                "next_step":next_step,"category":category,"priority":priority,
                "origin":"manual","verified":False,"external_actions":False,
            })
        return Response({"case_id":case_id,"cases":_cases(request.user)},status=201)

class JarvisCaseDecisionView(APIView):
    permission_classes=[IsAuthenticated]
    def post(self,request,case_id):
        if not _pilot(request.user):return Response({"detail":"Private pilot only."},status=403)
        state=str(request.data.get("status") or "").strip().upper()
        note=str(request.data.get("resolution_note") or "").strip()
        if state not in STATES or len(note)>1000 or (state=="RESOLVED" and len(note)<8):
            return Response({"detail":"Valid status required. Resolution needs a note describing evidence or owner confirmation."},status=400)
        with transaction.atomic():
            from django.contrib.auth import get_user_model
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            current=next((x for x in _cases(request.user) if x["id"]==str(case_id)),None)
            if not current:return Response({"detail":"Case not found."},status=404)
            AuditLog.objects.create(actor=request.user,action=CHANGED,metadata={
                "case_id":case_id,"status":state,"resolution_note":note,
                "external_actions":False,"owner_confirmed":True,
            })
        return Response({"cases":_cases(request.user)})

class JarvisChiefBriefingView(APIView):
    permission_classes=[IsAuthenticated]
    def get(self,request):
        if not _pilot(request.user):return Response({"detail":"Private pilot only."},status=403)
        daily=_build(request.user)
        cases=_cases(request.user)
        open_cases=[x for x in cases if x["status"]!="RESOLVED"]
        tasks=[x for x in daily["items"] if x["status"]=="OPEN"]
        high=[x for x in tasks if x["priority"]=="HIGH"]
        priority_cases=[x for x in open_cases if x["priority"]=="HIGH"]
        pending_assignments=[x for x in assignment_snapshot(request.user)["assignments"] if x["state"]=="AWAITING_REVIEW"]
        cfg=_settings()
        outlook_connected=bool(cfg and _latest(request.user))
        portfolio = PropertyPortfolioBriefView().get(request).data
        pm_totals = portfolio.get("operations_totals") or {}
        pm_properties = portfolio.get("properties") or []
        pm_actions = sorted(
            [p for p in pm_properties if
             p.get("operations", {}).get("overdue_projects", 0)
             or p.get("operations", {}).get("recorded_leases_ending_within_60_days", 0)
             or p.get("correspondence_count", 0)],
            key=lambda p: (
                -(p.get("operations", {}).get("overdue_projects", 0)),
                -(p.get("operations", {}).get("recorded_leases_ending_within_60_days", 0)),
                -(p.get("correspondence_count", 0)),
            ),
        )
        # Piper reports only owner-recorded internal task outcomes and handoffs.
        # Do not represent these as Upwork-verified updates or autonomous completion.
        from .freelance_piper_handoffs import _read_handoffs as piper_handoffs
        from .freelance_piper_task_workroom import _tasks as piper_tasks
        piper_queue = [x for x in piper_handoffs(request.user) if x["status"] == "NEEDS_REVIEW"]
        piper_current = piper_tasks(request.user)
        sections=[
            {"key":"today","title":"Today","headline":f"{len(tasks)} open tasks, {len(high)} high priority","items":[
                {"title":x["title"],"source":x["source"],"category":x["category"],"next_action":x["action"]}
                for x in tasks[:3]],"scope":"Owner tasks and selected SyncWorks records"},
            {"key":"cases","title":"Unresolved issues","headline":f"{len(open_cases)} unresolved case files ({len(priority_cases)} high priority)","items":[
                {"title":x["title"],"source":"owner_entered","category":x["category"],"next_action":x["next_step"] or "Review case"}
                for x in open_cases[:3]],"scope":"Cases manually entered or updated by account owner"},
            {"key":"delegation","title":"AI assignments awaiting review","headline":f"{len(pending_assignments)} tasks or tickets need owner review","items":[{"title":str(x.get("description") or x["role"].replace("_"," ").title())[:180]+(f" #{x['ticket_id']}" if x.get("ticket_id") else ""),"source":"owner_assigned","category":"BUSINESS","next_action":x["suggested_next_action"]} for x in pending_assignments[:3]],"scope":"Review-only owner assignments; no external actions"},
            {"key":"portfolio","title":"Sarah · Property Management","headline":f"{len(pm_actions)} properties with recorded follow-up evidence","items":[
                {"title":p["name"],"source":"property_management_and_reviewed_correspondence","category":"PROPERTY",
                 "next_action":f"Review {p['operations']['overdue_projects']} overdue projects, {p['operations']['recorded_leases_ending_within_60_days']} upcoming lease end dates, {p['correspondence_count']} reviewed email references"}
                for p in pm_actions[:5]],"scope":"Owner-scoped PM project status, recorded lease dates and reviewed email references; no payment or inspection verification"},
            {"key":"sarah_correspondence","title":"Sarah · Correspondence follow-ups",
             "headline":f"{sum(len(p.get('correspondence_issues', [])) for p in pm_properties)} issue categories to verify",
             "items":[{"title":f"{p['name']} · {issue['category'].title()}",
                       "source":"sarah_reviewed_correspondence","category":"PROPERTY",
                       "next_action":issue["next_action"],"priority":issue["priority"],
                       "detail_url":p["detail_url"],"latest_subject":issue.get("latest_subject"),
                       "email_count":issue["email_count"]}
                      for p, issue in sorted(
                          [(p, i) for p in pm_properties for i in p.get("correspondence_issues", [])],
                          key=lambda pair: (pair[1]["priority"] != "HIGH", pair[0]["id"], pair[1]["category"])
                      )[:15]],
             "scope":"Suggested verification actions from owner-reviewed emails; no payment, inspection or resolution confirmed."},
            {"key":"piper_freelance","title":"Piper · Freelance Operations",
             "headline":f"{len(piper_queue)} handoffs awaiting Sydney review; {len([t for t in piper_current if t['status'] not in {'COMPLETED','CANCELLED'}])} internal tasks open",
             "items":[{
                "title":f"{h['client_label']} · {h['kind'].replace('_', ' ').title()}",
                "source":h["source"].lower(),
                "category":"BUSINESS",
                "next_action":h["next_action"] + ((" · Owner confirmation: " + h["completion_note"][:160]) if h.get("completion_note") else ""),
                "priority":"HIGH" if h["priority"] >= 80 else "MEDIUM",
                "detail_url":"/customer/freelance",
             } for h in piper_queue[:5]],
             "scope":"Founder-only manual metadata and owner-confirmed task outcomes. No Upwork authentication or external work verification."},
            {"key":"email","title":"Email","headline":"Outlook connected; open Mail Desk for an on-demand inbox brief" if outlook_connected else "Outlook is not connected inside SyncWorks","items":[],"scope":"Reviewed property email reference counts only; no direct mailbox scan"},
        ]
        # Reuse the existing owner-scoped daily context instead of inventing
        # weather, calendar or finance data. Failure must not hide other work.
        from .assistant_daily_state import build_daily_state
        from .assist_growth_prospects import _snapshot as prospect_snapshot
        from .assist_workday_views import _snapshot as workday_snapshot
        from zoneinfo import ZoneInfo
        local = timezone.now().astimezone(ZoneInfo("America/Chicago"))
        context = {"local_time": local.isoformat(), "local_date": local.date().isoformat(),
                   "timezone": "America/Chicago", "weather": {"available": False},
                   "calendar": {"available": False}, "money": {"available": False},
                   "status": "UNAVAILABLE"}
        try:
            state = build_daily_state(request.user)
            context.update({k: state.get(k) for k in ("local_time", "local_date", "timezone", "weather", "calendar", "money", "business", "personal_requests", "needs_attention", "health")})
            context["status"] = "CONNECTED_RECORDS"
        except Exception:
            import logging
            logging.getLogger(__name__).warning("Executive daily context unavailable", exc_info=False)
        for key, title, summary, link in [
            ("weather", "Local weather", "Weather forecast", "/customer/weather"),
            ("calendar", "Today's schedule", "Calendar appointments", "/calendar"),
            ("money", "Personal finances", "Recorded accounts and upcoming obligations", "/customer/finance"),
            ("business", "Business operations", "Recorded business tickets needing attention", "/sbo"),
            ("personal_requests", "Personal requests", "Open personal service requests", "/customer/tickets"),
        ]:
            data = context.get(key) or {}
            available = bool(data.get("available"))
            items = []
            if available and key == "weather":
                period = data.get("current_period") or {}
                items = [{"title": str(period.get("short_forecast") or "Forecast available"),
                          "next_action": "Review forecast and alerts", "source": "weather", "category": "PERSONAL"}]
            elif available and key == "calendar":
                items = [{"title": row.get("title"), "next_action": row.get("start_at"), "source": "calendar", "category": "PERSONAL"} for row in data.get("events", [])[:5]]
            elif available and key == "money":
                items = [{"title": row.get("name"), "next_action": "Review payment due " + str(row.get("due_date")), "source": "finance_records", "category": "FINANCE"} for row in data.get("due_next_7_days", [])[:5]]
            elif available and key == "business":
                items = [{"title": row.get("name"), "next_action": f"Review {row.get('needs_attention', 0)} tickets needing attention", "source": "business_records", "category": "BUSINESS"} for row in data.get("businesses", [])[:5]]
            elif available and key == "personal_requests":
                items = [{"title": row.get("title"), "next_action": row.get("status_label"), "source": "personal_requests", "category": "PERSONAL"} for row in data.get("items", [])[:5]]
            sections.append({"key": key, "title": title, "headline": summary if available else "Source unavailable or not configured", "items": items, "scope": "Existing account records; no external actions", "detail_url": link})
        health = context.get("health") or {}
        today_health = health.get("today") or {}
        nutrition = health.get("nutrition") or {}
        health_items = []
        if health.get("available"):
            workout = today_health.get("planned_workout")
            if workout:
                health_items.append({"title": "Planned workout", "next_action": str(workout)[:300], "source": "health_records"})
            breakfast = nutrition.get("planned_breakfast")
            if breakfast:
                health_items.append({"title": "Nutrition plan", "next_action": str(breakfast)[:300], "source": "health_records"})
        sections.append({"key": "health", "title": "Health and fitness",
            "headline": "Review your recorded wellness plan" if health.get("available") else "Health information unavailable",
            "items": health_items, "detail_url": "/customer/health",
            "scope": "Recorded wellness plans only; no inferred readiness or medical advice."})
        prospects = prospect_snapshot(request.user)
        counts = prospects["counts"]
        actionable = {"RESEARCH", "READY_FOR_REVIEW", "CONTACTED_MANUALLY", "RESPONDED", "DEMO_BOOKED", "TRIAL"}
        sections.append({"key": "scarlett_sales", "title": "Olivia · Sales and lead generation",
            "headline": f"{sum(counts.get(k, 0) for k in actionable)} active prospects in saved pipeline",
            "items": [{"title": row["company"], "source": "saved_prospect", "category": "GROWTH",
                       "next_action": "Review pipeline stage: " + row["stage"]} for row in prospects["prospects"] if row.get("stage") in actionable][:8],
            "scope": "Saved prospects only; no new leads discovered or contacted by this briefing."})
        goals = workday_snapshot(request.user)["goals"]
        from user_accounts.models import SyncAssistJob
        jobs = list(SyncAssistJob.objects.filter(owner=request.user).values("state").annotate(
            total=__import__("django.db.models",fromlist=["Count"]).Count("id")))
        steps = [s for g in goals for s in g.get("steps", [])]
        verified = [s for s in steps if s.get("status")=="COMPLETED" and s.get("verified_by")=="owner" and (s.get("worker_receipt") or {}).get("status")=="AWAITING_APPROVAL"]
        pending = [s for s in steps if s.get("status")=="AWAITING_APPROVAL"]
        blocked = [s for s in steps if s.get("status")=="BLOCKED"]
        workforce = {"scope":"Recent saved workday goals (up to 100)",
                     "owner_attested_receipts":len(verified),"pending_approval":len(pending),
                     "blocked_steps":len(blocked),"job_states":{j["state"]:j["total"] for j in jobs}}
        sections.append({"key":"workforce_execution","title":"Sydney · Workforce execution",
            "headline":f"{len(verified)} owner-attested worker results · {len(pending)} awaiting approval · {len(blocked)} blocked",
            "items":[{"title":s["task"],"source":"worker_receipt" if s.get("worker_receipt") else "recorded_assignment",
                      "category":"BUSINESS","next_action":(s.get("worker_receipt") or {}).get("message") or s["status"]}
                     for s in (blocked+pending)[:10]],
            "scope":"Recorded internal results and job states; not proof of external sales or message delivery."})
        for role, name, key in [("MARKETING_MANAGER", "Naomi · Marketing", "elizabeth_marketing"),
                                ("RESEARCH_ANALYST", "Sophia · Research", "sophia_research"),
                                ("CHIEF_OF_STAFF", "Sydney · Product and executive work", "victoria_work"),
                                ("EXECUTIVE_ASSISTANT", "Christy · Executive assistance", "christy_work"),
                                ("BUSINESS_MANAGER", "Whitney · Operations", "whitney_work"),
                                ("TECHNOLOGY_RESEARCH", "Yasmine · Technology research", "yasmine_work"),
                                ("QUALITY_ASSURANCE", "Kylee · Quality assurance", "kylee_work")]:
            work = [(g, s) for g in goals for s in g.get("steps", []) if s.get("role") == role and s.get("status") != "COMPLETED"]
            sections.append({"key": key, "title": name, "headline": f"{len(work)} recorded assignments needing attention",
                "items": [{"title": s["task"], "source": "workday_assignment", "category": "BUSINESS",
                           "next_action": s.get("status"), "goal_id": g["id"], "step_id": s["id"]} for g, s in work[:8]],
                "scope": "Recorded assignments only; no claim of autonomous execution or completed audits."})
        from user_accounts.models.support_requests import SupportRequest
        from user_accounts.viewsets.support_requests import _is_platform_admin
        support = {"available": False, "open": None, "in_progress": None}
        if _is_platform_admin(request.user):
            queue = SupportRequest.objects.filter(status__in=["OPEN", "IN_PROGRESS"])
            support = {"available": True, "open": queue.filter(status="OPEN").count(),
                       "in_progress": queue.filter(status="IN_PROGRESS").count()}
            actions = {"BUG": "Reproduce the reported issue and register verified defects for product review.",
                       "BILLING": "Review the billing record before proposing a response.",
                       "UNLOCK": "Verify account eligibility and escalate access issues.",
                       "FEATURE": "Assess the request for the product backlog."}
            sections.append({"key": "customer_support", "title": "Rebecca · Customer Support",
                "headline": f"{support['open']} open · {support['in_progress']} in progress",
                "items": [{"title": f"Support #{row.id} · {row.title or row.kind}",
                           "source": "platform_support", "category": "BUSINESS",
                           "next_action": actions.get(row.kind, "Review the request and prepare an appropriate response."),
                           "detail_url": "/platform/support", "support_id": row.id,
                           "status": row.status}
                          for row in queue.order_by("created_at", "id")[:10]],
                "scope": "Platform-admin-only active support queue; no responses sent or ticket status changes.",
                "detail_url": "/platform/support"})
        else:
            sections.append({"key": "customer_support", "title": "Customer Support",
                "headline": "Platform administrator access required", "items": [],
                "scope": "No platform support records accessed."})
        from personal_calendar.models import PersonalCalendarEvent
        from datetime import timedelta
        rows = PersonalCalendarEvent.objects.filter(owner=request.user, status="ACTIVE")
        workspace = list(rows.filter(metadata__entity_type__in=["PROJECT", "TASK"]).order_by("id")[:1000])
        projects = []
        for row in workspace:
            meta = row.metadata or {}
            if meta.get("entity_type") != "PROJECT":
                continue
            linked = [t for t in workspace if (t.metadata or {}).get("entity_type") == "TASK" and str((t.metadata or {}).get("project_id")) == str(row.pk)]
            done = sum((t.metadata or {}).get("task_status") == "DONE" for t in linked)
            projects.append({"id": row.pk, "title": row.title, "status": meta.get("project_status", "ACTIVE"),
                             "total": len(linked), "done": done, "next_tasks": [{"id": t.pk, "title": t.title} for t in linked if (t.metadata or {}).get("task_status", "OPEN") == "OPEN"][:5]})
        active_projects = [p for p in projects if p["status"] == "ACTIVE"]
        sections.append({"key":"production_project","title":"Active projects",
                         "headline":f"{len(active_projects)} active projects in the workspace",
                         "items":[{"title": t["title"], "next_action": "Review project: " + p["title"], "detail_url":"/customer/projects"} for p in active_projects for t in p["next_tasks"]][:10],
                         "scope":"Recorded task completion only; not a software readiness audit."})
        schedule = []
        for event in rows.filter(start_at__lt=local + timedelta(days=31), end_at__gt=local-timedelta(days=1)).order_by("start_at")[:300]:
            meta = event.metadata or {}
            if meta.get("entity_type") in {"PROJECT","TASK"} or meta.get("task_unscheduled"):
                continue
            start, end = event.start_at, event.end_at
            status = "ENDED" if end and end <= local else "IN_PROGRESS" if start <= local else "UPCOMING"
            schedule.append({"id":event.pk,"title":event.title,"start_at":start.isoformat(),"end_at":end.isoformat() if end else None,
                             "status":status,"minutes_until":int((start-local).total_seconds()/60)})
        return Response({
            # This endpoint already enforces the authenticated founder pilot.
            # Do not represent a static plan as live GitHub progress.
            "founder_development": {
                "title": "SyncWorks build review",
                "objective": "100% implemented and ready for integrated testing",
                "target_date": "2026-12-13",
                "progress_status": "NOT_CONNECTED",
                "checklist_url": "https://github.com/syncworksai/syncworks-frontend-prod/blob/main/UI_CHECKLIST.md",
                "morning": ["Review build priorities", "Resolve owner decisions and access blockers", "Identify newly deployed features ready for testing"],
                "evening": ["Review test evidence and exact failures", "Recount accepted checkpoints", "Review tomorrow's priorities"],
                "notice": "Daily review plan only. Live engineering progress has not been connected to Sydney.",
            },
            "workforce_execution": workforce,
            "project_progress": projects,
            "schedule_outlook": schedule,
            "support": support,
            "executive_context": context,
            "date":context["local_date"],"generated_at":timezone.now().isoformat(),"mode":"on_demand",
            "sections":sections,"counts":{
                "tasks_open":len(tasks),"tasks_high":len(high),
                "cases_open":len(open_cases),"cases_high":len(priority_cases),
                "ai_assignments_pending":len(pending_assignments),
            },"outlook_connected":outlook_connected,"auto_send":False,
            "scheduled_delivery":False,"verified_health_monitoring":False,
            "notice":"Snapshot from authorized owner records only. No automatic sending, email inspection, market feed or claimed background execution.",
        })


class JarvisChiefDailyReviewView(APIView):
    """Idempotent, owner-scoped task reconciliation on explicit briefing start."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        try:
            return Response(reconcile_sydney_daily_tasks(request.user,request.data.get("completed_task_ids", [])))
        except ValueError:
            return Response({"detail":"Invalid task IDs or invalid source data."},status=400)


def reconcile_sydney_daily_tasks(user, confirmed=None):
    confirmed=[] if confirmed is None else confirmed
    from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
    from django.contrib.auth import get_user_model
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from .assistant_daily_state import _finance_state, _health_state
    now = timezone.now()
    today = now.astimezone(ZoneInfo("America/Chicago")).date()
    money = _finance_state(user, today)
    health = _health_state(user)
    proposals = []
    for bill in money.get("due_next_7_days", []):
        amount = bill.get("amount")
        title = "Review " + str(bill["name"]) + (" payment of $" + format(amount, ",.2f") if amount is not None else " payment") + " due " + bill["due_date"]
        proposals.append(("bill:"+bill["type"]+":"+str(bill["id"])+":"+bill["due_date"], title, "/customer/finance", bill["due_date"]))
    if not (health.get("today") or {}).get("planned_workout"):
        proposals.append(("health:plan:recurring", "Set today's workout plan", "/customer/health", today.isoformat()))
    if not isinstance(confirmed, list) or len(confirmed)>100 or any(not isinstance(i,int) or isinstance(i,bool) for i in confirmed):
        raise ValueError("Invalid task IDs.")
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        qs = PersonalCalendarEvent.objects.filter(owner=user,status="ACTIVE",metadata__entity_type="TASK")
        tasks = list(qs.select_for_update())
        keys = {str((t.metadata or {}).get("sydney_action_key")) for t in tasks}
        # Match only this exact generated obligation, never manual tasks by title.
        import re
        def is_workout_obligation(row):
            meta = row.metadata or {}
            return (row.source == "SYNC" and row.created_by_sync and
                    meta.get("origin") == "SYDNEY" and
                    meta.get("action_url") == "/customer/health" and
                    re.fullmatch(r"health:plan:(?:recurring|\d{4}-\d{2}-\d{2})", str(meta.get("sydney_action_key", ""))) is not None)
        recurring = [t for t in tasks if is_workout_obligation(t)]
        active_recurring = [t for t in recurring if (t.metadata or {}).get("task_status", "OPEN") != "ARCHIVED"]
        # Prefer an existing stable row, then today's row, then an open row.
        canonical = min(active_recurring, key=lambda t: (
            (t.metadata or {}).get("sydney_action_key") != "health:plan:recurring",
            (t.metadata or {}).get("due_date") != today.isoformat(),
            (t.metadata or {}).get("task_status", "OPEN") != "OPEN", t.pk
        ), default=None)
        if canonical is not None:
            meta = canonical.metadata or {}
            old_due = meta.get("due_date")
            next_meta = {**meta, "sydney_action_key": "health:plan:recurring", "recurrence": "DAILY"}
            if old_due != today.isoformat():
                if meta.get("task_status") == "DONE":
                    PersonalCalendarEventAudit.objects.create(event=canonical, actor=user, action="UPDATED", changes={
                        "origin":"SYDNEY_RECURRING_WORKOUT", "previous_due_date":old_due,
                        "previous_status":"DONE", "previous_completed_at":meta.get("completed_at") or meta.get("task_completed_at"),
                        "previous_completion_source":meta.get("completion_source"),
                    })
                next_meta.update({"due_date": today.isoformat(), "task_status": "OPEN",
                                  "completed_at": None, "task_completed_at": None, "completion_source": None})
            if next_meta != meta:
                canonical.metadata = next_meta
                canonical.save(update_fields=["metadata", "updated_at"])
                PersonalCalendarEventAudit.objects.create(event=canonical, actor=user, action="UPDATED", changes={"origin":"SYDNEY_RECURRING_WORKOUT"})
            keys.add("health:plan:recurring")
            # Retain original records and audit history; supersede only duplicate open generated rows.
            for duplicate in active_recurring:
                if duplicate.pk == canonical.pk or (duplicate.metadata or {}).get("task_status", "OPEN") != "OPEN":
                    continue
                duplicate.metadata = {**(duplicate.metadata or {}), "task_status":"ARCHIVED",
                                      "superseded_by_task_id":canonical.pk, "task_archived_at":now.isoformat()}
                duplicate.save(update_fields=["metadata", "updated_at"])
                PersonalCalendarEventAudit.objects.create(event=duplicate, actor=user, action="UPDATED", changes={
                    "origin":"SYDNEY_RECURRING_WORKOUT", "task_status":"ARCHIVED", "superseded_by_task_id":canonical.pk})
        else:
            # A deliberately archived canonical task must not be silently reactivated.
            if any((t.metadata or {}).get("sydney_action_key") == "health:plan:recurring" for t in recurring):
                keys.add("health:plan:recurring")
        created = 0
        for key,title,url,due in proposals:
            if key in keys:
                continue
            row = PersonalCalendarEvent.objects.create(owner=user,title=title[:180],start_at=now,end_at=now+timedelta(minutes=30),source="SYNC",created_by_sync=True,metadata={"entity_type":"TASK","task_status":"OPEN","task_unscheduled":True,"origin":"SYDNEY","sydney_action_key":key,"action_url":url,"due_date":due,**({"recurrence":"DAILY"} if key=="health:plan:recurring" else {})})
            PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="CREATED",changes={"origin":"SYDNEY_DAILY_REVIEW"})
            tasks.append(row)
            keys.add(key)
            created += 1
        for row in tasks:
            meta = row.metadata or {}
            if meta.get("task_status","OPEN")!="OPEN":
                continue
            key = str(meta.get("sydney_action_key",""))
            owner_confirmed = row.pk in confirmed
            workout_planned = is_workout_obligation(row) and key=="health:plan:recurring" and bool((health.get("today") or {}).get("planned_workout"))
            if not (owner_confirmed or workout_planned):
                continue
            evidence = "owner_confirmation" if owner_confirmed else "recorded_workout_plan"
            row.metadata = {**meta,"task_status":"DONE","completed_at":now.isoformat(),"completion_source":evidence}
            row.save(update_fields=["metadata","updated_at"])
            PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="UPDATED",changes={"task_status":"DONE","completion_source":evidence})
    last = AuditLog.objects.filter(actor=user,action="sync_assist.chief.briefing_saved").order_by("-id").first()
    cutoff = last.created_at if last else now-timedelta(days=1)
    return {"created":created,"since":cutoff.isoformat(),"tasks":[{"id":t.pk,"title":t.title,"status":(t.metadata or {}).get("task_status","OPEN"),"url":(t.metadata or {}).get("action_url"),"note":(t.metadata or {}).get("task_note",""),"due_date":(t.metadata or {}).get("due_date"),"recently_completed":(t.metadata or {}).get("task_status")=="DONE" and t.updated_at>=cutoff} for t in tasks],"scope":"Recorded obligations and workout planning; no payments or completed workouts inferred."}


class JarvisChiefArchiveView(APIView):
    """Owner-only saved written briefing, with bounded retention by count."""
    permission_classes = [IsAuthenticated]
    action = "sync_assist.chief.briefing_saved"

    def get(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        rows = AuditLog.objects.filter(actor=request.user, action=self.action).order_by("-id")[:90]
        return Response({"briefings": [{"id": row.pk, "saved_at": row.created_at.isoformat(), **(row.metadata or {})} for row in rows]})

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        text = request.data.get("text")
        generated = request.data.get("generated_at")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 16000 or not isinstance(generated, str) or not 1 <= len(generated) <= 80:
            return Response({"detail": "Valid briefing text and timestamp required."}, status=400)
        with transaction.atomic():
            from django.contrib.auth import get_user_model
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            existing = AuditLog.objects.filter(actor=request.user, action=self.action, metadata__generated_at=generated).first()
            if existing:
                return Response({"id": existing.pk, "created": False})
            row = AuditLog.objects.create(actor=request.user, action=self.action,
                metadata={"text": text.strip(), "generated_at": generated, "source": "owner_saved_displayed_briefing"})
        return Response({"id": row.pk, "created": True}, status=201)


class JarvisChiefScheduleView(APIView):
    """Private, deterministic weekly planner. Preview is read-only; apply rechecks conflicts."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        from datetime import datetime, time, timedelta
        from zoneinfo import ZoneInfo
        from django.contrib.auth import get_user_model
        from django.db.models import Q
        from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
        from .assistant_daily_state import _finance_state, _health_state, _tz
        from .jarvis_product import load_profile
        mode = request.data.get("mode", "preview")
        if mode not in {"preview", "apply", "auto"}:
            return Response({"detail":"Invalid mode."},status=400)
        _, profile = load_profile(request.user)
        tz = _tz(profile)
        now = timezone.now().astimezone(tz)
        today = now.date()
        end = datetime.combine(today+timedelta(days=7),time.min,tzinfo=tz)
        money = _finance_state(request.user,today)
        health = _health_state(request.user)
        def plan():
            records = PersonalCalendarEvent.objects.filter(owner=request.user,status="ACTIVE")
            events = list(records.filter(start_at__lt=end).filter(Q(end_at__gt=now)|Q(end_at__isnull=True,start_at__gte=now)).exclude(metadata__entity_type__in=["TASK","PROJECT"]).exclude(metadata__task_unscheduled=True).order_by("start_at"))
            tasks = list(records.filter(metadata__entity_type="TASK").exclude(metadata__task_status="DONE").order_by("id")[:100])
            busy = [(e.start_at,e.end_at or e.start_at+timedelta(minutes=30)) for e in events]
            keys = set(PersonalCalendarEvent.objects.filter(owner=request.user,metadata__sydney_plan_key__isnull=False).values_list("metadata__sydney_plan_key",flat=True))
            proposed, skipped = [], []
            def slot(day,hour,minute,duration,title,url,category,key):
                if key in keys:
                    return
                start = datetime.combine(day,time(hour,minute),tzinfo=tz)
                finish = start+timedelta(minutes=duration)
                if start<now:
                    return
                if any(start<b and finish>a for a,b in busy):
                    skipped.append({"title":title,"date":day.isoformat(),"reason":"Conflicts with an existing or proposed event"})
                    return
                busy.append((start,finish))
                proposed.append({"key":key,"title":title,"start_at":start.isoformat(),"end_at":finish.isoformat(),"url":url,"category":category})
            for offset in range(7):
                day=today+timedelta(days=offset)
                prefix=day.isoformat()+":"
                slot(day,6,30,20,"Sydney morning review","/customer","planning",prefix+"review")
                slot(day,9,0,60,"Health — workout or recovery plan","/customer/health","health",prefix+"health")
                if day.weekday()<5:
                    slot(day,12,30,120,"SyncWorks — focused development","/customer/projects","development",prefix+"build")
                    slot(day,14,30,30,"Review employee work and leads","/sync/assist/assignments","business",prefix+"employees")
                slot(day,18,0,20,"Daily progress and tomorrow's priorities","/customer","planning",prefix+"evening")
            day=today+timedelta(days=(5-today.weekday())%7)
            slot(day,11,0,45,"Plan groceries and meals","/customer/health","personal",day.isoformat()+":groceries")
            slot(day,12,0,30,"Review property obligations and Sarah's follow-ups","/pm/properties","property",day.isoformat()+":property")
            for offset in range(7):
                day=today+timedelta(days=offset)
                due=[b for b in money.get("due_next_7_days",[]) if b["due_date"]<=day.isoformat() and (offset==0 or b["due_date"]==day.isoformat())]
                if due:
                    slot(day,10,15,20,"Review recorded bills due","/customer/finance","finance",day.isoformat()+":bills")
            return proposed,skipped,[{"id":e.id,"title":e.title,"start_at":e.start_at.isoformat(),"end_at":e.end_at.isoformat() if e.end_at else None} for e in events],[{"id":t.id,"title":t.title,"note":(t.metadata or {}).get("task_note","")} for t in tasks]
        created=[]
        if mode in {"apply","auto"}:
            approved=request.data.get("approved_keys")
            if mode=="apply" and (not isinstance(approved,list) or len(approved)>100 or any(not isinstance(k,str) for k in approved)):
                return Response({"detail":"Approved schedule keys required."},status=400)
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                proposed,skipped,existing,tasks=plan()
                for item in proposed:
                    if mode=="apply" and item["key"] not in approved:
                        continue
                    row=PersonalCalendarEvent.objects.create(owner=request.user,title=item["title"],start_at=datetime.fromisoformat(item["start_at"]),end_at=datetime.fromisoformat(item["end_at"]),timezone=str(tz),source="SYNC",created_by_sync=True,metadata={"sydney_plan_key":item["key"],"action_url":item["url"],"deep_link":item["url"],"fixed":False,"category":item["category"],"origin":"SYDNEY_WEEKLY_PLAN"})
                    PersonalCalendarEventAudit.objects.create(event=row,actor=request.user,action="CREATED",changes={"origin":"SYDNEY_WEEKLY_PLAN"})
                    created.append(row.pk)
                proposed,skipped,existing,tasks=plan()
        else:
            proposed,skipped,existing,tasks=plan()
        return Response({"mode":mode,"timezone":str(tz),"proposed":proposed,"skipped":skipped,"existing":existing,"tasks":tasks,"created_ids":created,"workout_plan_recorded":bool((health.get("today") or {}).get("planned_workout")),"scope":"Proposed routine blocks only; existing appointments unchanged. No workout, grocery purchase, payment or development completion is inferred."})


class JarvisChiefExecutionView(APIView):
    """Narrow, authenticated founder commands. Never executes model-generated code."""
    permission_classes = [IsAuthenticated]
    preference_action = "sync_assist.chief.sports_preferences.v1"
    preferences = {
        "teams": ["Pittsburgh Steelers (NFL)", "Alabama Crimson Tide (all sports except women's basketball)", "Vanderbilt baseball"],
        "calendar": "SyncWorks", "external_calendar": "Outlook", "notification_channel": "email",
        "reminder_minutes": 15, "busy": True, "conflicts": "notify_only", "free_sources_only": True,
        "tv_notes": True, "blackout_notes": True, "odds_refresh_requested": True,
    }

    def get(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        from personal_calendar.models import PersonalCalendarEvent
        saved = AuditLog.objects.filter(actor=request.user, action=self.preference_action).order_by("-id").first()
        rows = PersonalCalendarEvent.objects.filter(owner=request.user, status="ACTIVE", metadata__origin="SYDNEY_SPORTS", start_at__gte=timezone.now())
        return Response({"preferences": saved.metadata if saved else None, "upcoming_saved": rows.count(),
                         "events": list(rows.order_by("start_at").values("id","title","start_at")[:20]),
                         "outlook_writeback": False, "monitor": sports_monitor_status(request.user), "automatic_refresh": sports_refresh_enabled(request.user), "last_refresh": AuditLog.objects.filter(actor=request.user,action=SPORTS_IMPORT_ACTION).order_by("-id").values_list("created_at",flat=True).first()})

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail": "Private pilot only."}, status=403)
        from django.contrib.auth import get_user_model
        from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
        from datetime import timedelta
        from django.utils.dateparse import parse_datetime
        import requests
        command = request.data.get("command")
        if command=="christy_create_folder_tree":
            from .assist_multi_mailbox_views import settings, snapshot, create_native_folder
            root=request.data.get("name")
            children=request.data.get("children")
            def valid_name(value):
                return isinstance(value,str) and 1<=len(value.strip())<=100 and not any(ord(ch)<32 for ch in value)
            if not valid_name(root) or not isinstance(children,list) or not 1<=len(children)<=3 or not all(valid_name(x) for x in children):
                return Response({"detail":"Specify one root and one to three named subfolders."},status=400)
            children=[x.strip() for x in children]
            if len({x.casefold() for x in children})!=len(children):
                return Response({"detail":"Subfolder names must be distinct."},status=400)
            cfg=settings()
            accounts=[a for a in snapshot(request.user) if a.get("email","").lower()==str(request.user.email).lower()]
            if not cfg or len(accounts)!=1:
                return Response({"detail":"A single matching primary Outlook mailbox is required."},status=409)
            account=accounts[0]["account_id"]
            receipts=[]
            parent=None
            for index,name in enumerate([root.strip()]+children):
                result=create_native_folder(request.user,cfg,account,name,parent)
                data=result.data
                if result.status_code not in (200,201) or data.get("status") not in ("CREATED","EXISTS"):
                    return Response({"status":"PARTIAL" if receipts else "BLOCKED","folders":receipts,
                        "failed_name":name,"detail":data.get("detail","Folder creation not confirmed."),
                        "mailbox_changes":sum(x["status"]=="CREATED" for x in receipts),
                        "note":"Stopped at first unconfirmed operation. Refresh Outlook before retrying. No emails moved."})
                folder=data.get("folder") or {}
                if not folder.get("id"):
                    return Response({"status":"PARTIAL" if receipts else "BLOCKED","folders":receipts,
                        "failed_name":name,"detail":"Missing folder receipt. Refresh Outlook before retrying."})
                receipts.append({"name":folder["name"],"status":data["status"],"parent":root.strip() if index else None})
                if index==0:
                    parent=folder["id"]
            return Response({"status":"DONE","folders":receipts,
                "mailbox_changes":sum(x["status"]=="CREATED" for x in receipts),
                "note":"Outlook confirmed all folders. No emails moved."})
        if command=="christy_create_folder":
            from .assist_multi_mailbox_views import settings, snapshot, create_native_folder
            # This explicit command targets only the founder's matching mailbox.
            # No model-generated actions or implicit instructions from email.
            name=request.data.get("name")
            if not isinstance(name,str) or not name.strip() or len(name.strip())>100 or any(ord(ch)<32 for ch in name):
                return Response({"detail":"Provide a folder name of 1–100 printable characters."},status=400)
            accounts=[a for a in snapshot(request.user) if a.get("email","").lower()==str(request.user.email).lower()]
            cfg=settings()
            if not cfg or len(accounts)!=1:
                return Response({"detail":"A single matching primary Outlook mailbox is required."},status=409)
            return create_native_folder(request.user,cfg,accounts[0]["account_id"],name.strip(),None)
        if command=="christy_archive_five":
            from .assist_followup_worker import christy_archive_five
            return Response(christy_archive_five(request.user))
        if command=="christy_archive_consent":
            from .assist_multi_mailbox_views import MultiMailboxConnect
            # Use the existing signed OAuth flow with explicit write opt-in.
            request._full_data={"label":"Personal Outlook","category":"PERSONAL","priority":"HIGH","write_access":True}
            return MultiMailboxConnect().post(request)

        if command in {"enable_daily_review","disable_daily_review"}:
            enabled=command=="enable_daily_review"
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                if daily_monitor_status(request.user)["enabled"] != enabled:
                    AuditLog.objects.create(actor=request.user,action=DAILY_MONITOR_ACTION,metadata={"enabled":enabled})
            return Response(daily_monitor_status(request.user))
        if command=="run_kylee_audit":
            from .assist_assignment_views import execute_dashboard_audit
            return Response(execute_dashboard_audit(request.user))
        if command=="show_kylee_findings":
            from .assist_assignment_views import _snapshot
            reports=[a["audit_receipt"] for a in _snapshot(request.user)["assignments"] if a.get("role")=="QUALITY_ASSURANCE" and a.get("audit_receipt") and a.get("state")!="ARCHIVED"]
            return Response({"reports":reports[:5]})
        if command in {"enable_property_review","disable_property_review"}:
            enabled=command=="enable_property_review"
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                if property_monitor_status(request.user)["enabled"]!=enabled:
                    AuditLog.objects.create(actor=request.user,action=PROPERTY_MONITOR,metadata={"enabled":enabled})
            return Response(property_monitor_status(request.user))
        if command=="run_property_review":
            return Response(run_property_review(request.user))
        if command=="show_property_findings":
            row=AuditLog.objects.filter(actor=request.user,action=PROPERTY_RECEIPT).order_by("-id").first()
            return Response({"report":row.metadata if row else None})
        if command=="executive_correspondence_review":
            from .assist_followup_worker import executive_correspondence_review
            keys=request.data.get("keys")
            if keys == ["christy_batch"]:
                from .assist_followup_worker import christy_next_batch
                return Response({"christy_batch":christy_next_batch(request.user),"model_calls":0,"emails_sent":0})
            if keys is not None and (not isinstance(keys,list) or len(keys)>3 or any(k not in ("inspection","tiffany","marcus") for k in keys)):
                return Response({"detail":"Unsupported correspondence objective."},status=400)
            return Response(executive_correspondence_review(request.user,keys))
        if command=="run_next_followup":
            from .assist_followup_worker import run_user_followup
            return Response(run_user_followup(request.user))
        if command=="save_reconciliation_baseline":
            from .assist_followup_worker import save_reconciliation_baseline
            return Response(save_reconciliation_baseline(request.user,request.data))
        if command=="confirm_roxana_accounting":
            from .assist_followup_worker import confirm_roxana_accounting
            return Response(confirm_roxana_accounting(request.user))
        if command=="roxana_accounting_report":
            from .assist_followup_worker import roxana_accounting_report
            return Response(roxana_accounting_report(request.user))
        if command=="rerun_roxana_ledger":
            from .assist_followup_worker import rerun_roxana_ledger
            return Response(rerun_roxana_ledger(request.user))
        if command=="confirm_roxana_resident":
            from .assist_followup_worker import record_roxana_guidance
            return Response(record_roxana_guidance(request.user))
        if command=="read_followup_email":
            from .assist_followup_worker import read_saved_followup_messages
            key=request.data.get("key")
            if not isinstance(key,str): return Response({"detail":"Choose a tracked contact."},status=400)
            return Response(read_saved_followup_messages(request.user,key))
        if command=="finance_followup_evidence":
            from .assist_followup_worker import followup_evidence
            items=followup_evidence(request.user)["items"]
            return Response({"items":[t for t in items if t.get("role")=="FINANCE_MANAGER"]})
        if command=="followup_evidence":
            from .assist_followup_worker import followup_evidence
            return Response(followup_evidence(request.user))
        if command in {"save_followups","list_followups"}:
            return Response(sydney_followups(request.user,request.data.get("objectives") if command=="save_followups" else None))
        if command=="employee_status":
            from .assist_assignment_views import _snapshot
            items=_snapshot(request.user)["assignments"]
            audits=[a["audit_receipt"] for a in items if a.get("audit_receipt") and a.get("state")!="ARCHIVED"]
            attention=[a for a in audits if any(f.get("count",0)>0 for f in a.get("findings",[]))]
            prop=AuditLog.objects.filter(actor=request.user,action=PROPERTY_RECEIPT).order_by("-id").first()
            return Response({"pending":sum(a.get("state")=="AWAITING_REVIEW" and not a.get("audit_receipt") for a in items),"qa_reports":len(audits),"reports_awaiting_review":sum(bool(a.get("audit_receipt")) and a.get("state")=="AWAITING_REVIEW" for a in items),"qa_attention":len(attention),"property_flags":(prop.metadata or {}).get("flags",[]) if prop else [],"property_review_available":bool(prop)})
        if command=="list_responsibilities":
            return Response({"responsibilities":[sports_monitor_status(request.user),daily_monitor_status(request.user),property_monitor_status(request.user)]})

        if command not in {"save_preferences","import_sports","complete_task","enable_sports_refresh","disable_sports_refresh"}:
            return Response({"detail":"Unsupported command."},status=400)
        if command == "complete_task":
            title = request.data.get("title")
            if not isinstance(title,str) or not title.strip() or len(title)>180:
                return Response({"detail":"A task title is required."},status=400)
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                matches = list(PersonalCalendarEvent.objects.filter(owner=request.user,status="ACTIVE",metadata__entity_type="TASK",title__iexact=title.strip())[:3])
                if len(matches)!=1:
                    return Response({"detail":"No unique exact task match. Open your task list to select the correct record."},status=409)
                row=matches[0]
                if row.metadata.get("task_status")!="DONE":
                    row.metadata={**row.metadata,"task_status":"DONE","completed_at":timezone.now().isoformat(),"completion_source":"owner_confirmation"}
                    row.save(update_fields=["metadata","updated_at"])
                    PersonalCalendarEventAudit.objects.create(event=row,actor=request.user,action="UPDATED",changes={"task_status":"DONE","source":"owner_confirmation"})
                return Response({"task_id":row.pk,"title":row.title,"status":"DONE"})
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            if not AuditLog.objects.filter(actor=request.user,action=self.preference_action).exists():
                AuditLog.objects.create(actor=request.user,action=self.preference_action,metadata=self.preferences)
        if command in {"enable_sports_refresh","disable_sports_refresh"}:
            enabled=command=="enable_sports_refresh"
            AuditLog.objects.create(actor=request.user,action=SPORTS_AUTO_ACTION,metadata={"enabled":enabled})
            return Response({"automatic_refresh":enabled,"interval_hours":24})
        if command=="save_preferences":
            return Response({"saved":True,"preferences":self.preferences})
        return Response(import_sydney_sports(request.user))


SPORTS_AUTO_ACTION = "sync_assist.chief.sports_auto.v1"
SPORTS_IMPORT_ACTION = "sync_assist.chief.sports_import"

def sports_refresh_enabled(user):
    row=AuditLog.objects.filter(actor=user,action=SPORTS_AUTO_ACTION).order_by("-id").first()
    return bool(row and (row.metadata or {}).get("enabled") is True)

def sports_monitor_status(user):
    from datetime import timedelta
    enabled=sports_refresh_enabled(user)
    latest=AuditLog.objects.filter(actor=user,action__in=[SPORTS_IMPORT_ACTION,"sync_assist.chief.sports_refresh_claim"]).order_by("-id").first()
    receipt=AuditLog.objects.filter(actor=user,action=SPORTS_IMPORT_ACTION).order_by("-id").first()
    error=AuditLog.objects.filter(actor=user,action="sync_assist.chief.sports_refresh_error").order_by("-id").first()
    next_due=max(timezone.now(),latest.created_at+timedelta(hours=24)) if latest else timezone.now()
    return {"kind":"standing","objective":"Maintain sports calendar","enabled":enabled,"interval_hours":24,"next_due_at":next_due.isoformat() if enabled else None,"last_success_at":receipt.created_at.isoformat() if receipt else None,"last_error_at":error.created_at.isoformat() if error else None,"last_feed_results":(receipt.metadata or {}).get("feed_results",[]) if receipt else [],"last_failed_feeds":(receipt.metadata or {}).get("failed_feeds",[]) if receipt else [],"requires_runtime":True}

def import_sydney_sports(user):
    from django.contrib.auth import get_user_model
    from personal_calendar.models import PersonalCalendarEvent, PersonalCalendarEventAudit
    from datetime import timedelta
    from django.utils.dateparse import parse_datetime
    import requests
    # Initial coverage intentionally limited to four leagues; no paid API,
    # arbitrary URL input, account credentials, or speculative fixtures.
    feeds = [
        ("Pittsburgh Steelers","football","nfl","23",180),
        ("Alabama football","football","college-football","333",210),
        ("Alabama men's basketball","basketball","mens-college-basketball","333",135),
        ("Vanderbilt baseball","baseball","college-baseball","238",180),
    ]
    fixtures, failures, undated, feed_results, inactive = {}, [], 0, [], {}
    now=timezone.now()
    from concurrent.futures import ThreadPoolExecutor
    def fetch_feed(feed, season):
        label,sport,league,team,duration=feed
        try:
            response=requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/teams/{team}/schedule",params={"season":season},timeout=(2,4))
            response.raise_for_status()
            events=response.json().get("events")
            if not isinstance(events,list): raise ValueError("Invalid schedule")
            return feed,season,events,None
        except (requests.RequestException,ValueError,TypeError,AttributeError):
            return feed,season,[],"unavailable"
    year=now.year
    # Include next season, including basketball's ending-year convention.
    jobs=[(feed,season) for feed in feeds for season in ([year,year+1,year+2] if feed[1]=="basketball" else [year,year+1])]
    with ThreadPoolExecutor(max_workers=5) as pool:
        results=list(pool.map(lambda args:fetch_feed(*args),jobs))
    for (label,sport,league,team,duration),season,events,error in results:
        if error:
            failures.append(label+" "+str(season))
            feed_results.append({"team":label,"season":season,"status":"unavailable"})
            continue
        feed_results.append({"team":label,"season":season,"status":"available" if events else "not_published","events":len(events)})
        try:
            for event in events[:250]:
                comps=event.get("competitions") or []
                if not comps: continue
                comp=comps[0]
                state=(comp.get("status") or event.get("status") or {}).get("type") or {}
                eid=str(event.get("id") or "")
                if not eid.isdigit(): continue
                key=f"{league}:{eid}"
                state_name=str(state.get("name","")).upper()
                if any(word in state_name for word in ("CANCEL","POSTPON","SUSPEND")):
                    inactive[key]=state_name
                    continue
                if state.get("completed") or state.get("state") in {"post","in"}:
                    continue
                if comp.get("timeValid") is False or event.get("timeValid") is False or comp.get("date") is None:
                    undated+=1
                    continue
                start=parse_datetime(str(comp.get("date") or event.get("date") or ""))
                if start is None or timezone.is_naive(start) or start<now:
                    continue
                eid=str(event.get("id") or "")
                if not eid.isdigit(): continue
                broadcasters=[]
                for broadcast in comp.get("broadcasts") or []:
                    broadcasters.extend(str(v) for v in (broadcast.get("names") or []) if isinstance(v,str))
                for broadcast in comp.get("geoBroadcasts") or []:
                    name=(broadcast.get("media") or {}).get("shortName")
                    if name: broadcasters.append(str(name))
                tv=", ".join(dict.fromkeys(broadcasters))[:300]
                title=str(event.get("name") or event.get("shortName") or label)[:180]
                fixtures[f"{league}:{eid}"]={"title":title,"start_at":start,"end_at":start+timedelta(minutes=duration),"description":"TV: "+(tv or "Not yet published")+". End time is estimated. Regional blackout and odds data not verified.","metadata":{"origin":"SYDNEY_SPORTS","sport":sport,"league":league,"team":label,"busy":True,"fixed":True,"estimated_end":True,"tv":tv,"source_provider":"ESPN","source_event_id":eid,"deep_link":"/calendar"}}
        except (requests.RequestException,ValueError,TypeError,AttributeError):
            failures.append(label)
    created,updated,unchanged,conflicts,released=[],[],[],[],[]
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        for key,state_name in inactive.items():
            if key in fixtures: continue
            row=PersonalCalendarEvent.objects.filter(owner=user,source="SYNC",external_calendar_id="sydney-sports",external_event_id=key,status="ACTIVE",start_at__gte=now).first()
            if row:
                row.status="CANCELLED"
                row.metadata={**(row.metadata or {}),"sports_provider_status":state_name,"sports_auto_released":True}
                row.save(update_fields=["status","metadata","updated_at"])
                released.append(row.pk)
                PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="UPDATED",changes={"origin":"SYDNEY_SPORTS","provider_status":state_name})
        for key,values in fixtures.items():
            row=PersonalCalendarEvent.objects.filter(owner=user,source="SYNC",external_calendar_id="sydney-sports",external_event_id=key).first()
            if row and row.status!="ACTIVE":
                if row.status=="CANCELLED" and (row.metadata or {}).get("sports_auto_released") is True:
                    row.status="ACTIVE"
                    row.save(update_fields=["status","updated_at"])
                else: continue
            if row:
                changes={k:v for k,v in values.items() if getattr(row,k)!=v}
                if changes:
                    for k,v in changes.items(): setattr(row,k,v)
                    row.save(update_fields=[*changes,"updated_at"])
                    updated.append(row.pk)
                    PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="UPDATED",changes={"origin":"SYDNEY_SPORTS","fields":list(changes)})
                else: unchanged.append(row.pk)
            else:
                row=PersonalCalendarEvent.objects.create(owner=user,source="SYNC",external_calendar_id="sydney-sports",external_event_id=key,created_by_sync=True,reminder_minutes=15,**values)
                created.append(row.pk)
                PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="CREATED",changes={"origin":"SYDNEY_SPORTS"})
            overlaps=PersonalCalendarEvent.objects.filter(owner=user,status="ACTIVE",start_at__lt=row.end_at,end_at__gt=row.start_at).exclude(pk=row.pk).exclude(metadata__entity_type__in=["TASK","PROJECT"])
            for other in overlaps[:10]:
                conflicts.append({"game":row.title,"with":other.title,"event_id":row.pk})
        receipt=AuditLog.objects.create(actor=user,action="sync_assist.chief.sports_import",metadata={"created_ids":created,"updated_ids":updated,"unchanged_ids":unchanged,"failed_feeds":failures,"feed_results":feed_results,"released_ids":released,"conflicts":conflicts[:30]})
    return {"receipt_id":receipt.pk,"created_ids":created,"updated_ids":updated,"unchanged_ids":unchanged,"failed_feeds":failures,"feed_results":feed_results,"released_ids":released,"undated_skipped":undated,"conflicts":conflicts[:30],"conflict_count":len(conflicts),"coverage":"NFL, Alabama football and men's basketball, Vanderbilt baseball only; remaining Alabama sports not connected","outlook_writeback":False,"automatic_refresh":sports_refresh_enabled(user),"email_sent":False}


class JarvisChiefAgentView(APIView):
    """Bounded owner-scoped memory and read-only planning; writes require explicit commands."""
    permission_classes = [IsAuthenticated]
    memory_action = "sync_assist.chief.memory.v1"
    reset_action = "sync_assist.chief.memory_reset.v1"

    def _history(self,user):
        reset=AuditLog.objects.filter(actor=user,action=self.reset_action).order_by("-id").first()
        rows=AuditLog.objects.filter(actor=user,action=self.memory_action)
        if reset: rows=rows.filter(id__gt=reset.pk)
        return [r.metadata for r in reversed(list(rows.order_by("-id")[:12]))]

    def _conversations(self,user):
        reset=AuditLog.objects.filter(actor=user,action=self.reset_action).order_by("-id").first()
        rows=AuditLog.objects.filter(actor=user,action=self.memory_action)
        if reset: rows=rows.filter(id__gt=reset.pk)
        groups={}
        for row in reversed(list(rows.order_by("-id")[:240])):
            data=row.metadata or {}
            key=data.get("conversation_id") or "legacy"
            if key not in groups:
                groups[key]={"id":key,"title":str(data.get("question") or "Conversation")[:90],"turns":[],"updated_at":""}
            groups[key]["turns"].append({"question":data.get("question",""),"answer":data.get("answer",""),"speaker_id":data.get("speaker_id","executive-female")})
            groups[key]["updated_at"]=row.created_at.isoformat()
        return sorted(groups.values(),key=lambda g:g["updated_at"],reverse=True)[:30]


    def get(self,request):
        if not _pilot(request.user):
            return Response({"detail":"Private pilot only."},status=403)
        from personal_calendar.models import PersonalCalendarEvent
        from django.db.models import Q
        now=timezone.now()
        records=PersonalCalendarEvent.objects.filter(owner=request.user,status="ACTIVE")
        tasks=records.filter(metadata__entity_type="TASK").filter(Q(metadata__task_status="OPEN")|Q(metadata__task_status__isnull=True))
        upcoming=records.filter(start_at__gte=now).exclude(metadata__entity_type__in=["TASK","PROJECT"]).order_by("start_at")
        if request.query_params.get("view")=="responsibilities":
            return Response({"responsibilities":[sports_monitor_status(request.user),daily_monitor_status(request.user),property_monitor_status(request.user)],"notice":"Sports, daily task review and property review have registered recurring handlers."})
        if request.query_params.get("view")=="conversations":
            return Response({"conversations":self._conversations(request.user)})
        return Response({"history":self._history(request.user),"open_task_count":tasks.count(),
            "tasks":list(tasks.order_by("start_at").values("id","title")[:12]),
            "upcoming":list(upcoming.values("id","title","start_at")[:8])})

    def post(self,request):
        if not _pilot(request.user):
            return Response({"detail":"Private pilot only."},status=403)
        from django.contrib.auth import get_user_model
        action=request.data.get("action")
        if action in {"enable_daily_review","disable_daily_review"}:
            AuditLog.objects.create(actor=request.user,action=DAILY_MONITOR_ACTION,metadata={"enabled":action=="enable_daily_review"})
            return Response(daily_monitor_status(request.user))
        if action=="reset":
            AuditLog.objects.create(actor=request.user,action=self.reset_action,metadata={})
            return Response({"reset":True})
        if action!="remember_turn":
            return Response({"detail":"Unsupported memory action."},status=400)
        question=request.data.get("question")
        answer=request.data.get("answer")
        from uuid import UUID
        raw_id=request.data.get("conversation_id")
        try: conversation_id=str(UUID(str(raw_id))) if raw_id else "legacy"
        except (ValueError,TypeError,AttributeError):
            return Response({"detail":"Invalid conversation identifier."},status=400)

        if not isinstance(question,str) or not isinstance(answer,str) or not question.strip() or not answer.strip():
            return Response({"detail":"A conversation turn is required."},status=400)
        # Explicitly opt-in conversation memory; avoid persisting likely credentials.
        import re
        if re.search(r"(?i)(password|passcode|api[_ -]?key|secret|access[_ -]?token|recovery code|social security|routing number|account number)\s*(?:is|=|:)",question+" "+answer):
            return Response({"saved":False,"reason":"Potential credential omitted."})
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            row=AuditLog.objects.create(actor=request.user,action=self.memory_action,metadata={"conversation_id":conversation_id,"question":question[:1000],"answer":answer[:1200],"recorded_at":timezone.now().isoformat(),"source":"conversation_not_verified","speaker_id":request.data.get("speaker_id") if request.data.get("speaker_id") in ("property-female","quality-assurance","executive-female","business-manager") else "executive-female"})
        return Response({"saved":True,"receipt_id":row.pk})


class JarvisChiefOrchestratorView(APIView):
    """Deterministic tool selection for explicit, supported internal objectives."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _pilot(request.user):
            return Response({"detail":"Private pilot only."},status=403)
        from uuid import UUID
        from .assist_workday_views import CREATED as GOAL_CREATED, MAX_GOALS, _snapshot
        from .assist_job_queue import enqueue_goal, serialize_job
        from .assist_assignment_views import CREATED as ASSIGNMENT_CREATED, MAX_ITEMS
        from django.contrib.auth import get_user_model
        import re
        text=request.data.get("objective")
        if not isinstance(text,str) or not 1<=len(text.strip())<=500:
            return Response({"detail":"Provide an objective of 1–500 characters."},status=400)
        try: key=str(UUID(str(request.data.get("request_id"))))
        except (ValueError,TypeError,AttributeError):
            return Response({"detail":"Stable request ID required."},status=400)
        objective=text.strip()
        # Allow only positively identified, explicit owner requests; no inferred
        # permissions, arbitrary model-selected code, payment or outbound actions.
        match=re.fullmatch(r"(?:please )?(?:assign|ask|delegate to)\s+(sarah|kylee|yasmine|christy|whitney|olivia|naomi|rebecca|sophia|fitness coach)\s+(?:to\s+)?(.+)",objective,re.I)
        roles={"sarah":"PROPERTY_MANAGER","kylee":"QUALITY_ASSURANCE","yasmine":"TECHNOLOGY_RESEARCH","christy":"EXECUTIVE_ASSISTANT","whitney":"BUSINESS_MANAGER","olivia":"SALES_MANAGER","naomi":"MARKETING_MANAGER","rebecca":"CUSTOMER_SERVICE","sophia":"RESEARCH_ANALYST","fitness coach":"PERSONAL_TRAINER"}
        growth=bool(re.fullmatch(r"(?:please )?(?:coordinate|run|prepare|review) (?:my |the )?(?:internal )?(?:prospect|sales) (?:review|outreach review|research workflow)[.!]?",objective,re.I))
        # Narrow explicit business-acquisition command, never a hiring request.
        growth_review = bool(re.fullmatch(
            r"(?:please )?(?:run|coordinate|review) (?:our |my |the )?(?:current )?(?:business growth review|business recruitment pipeline|business acquisition pipeline)[.!]?",
            objective,re.I))
        if growth_review:
            from user_accounts.services.god_mode import is_god_mode
            if not is_god_mode(request.user):
                return Response({"detail":"Founder access required."},status=403)
        if not match and not growth and not growth_review:
            return Response({"handled":False,"reason":"No supported execution objective matched."})
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            prior=AuditLog.objects.filter(actor=request.user,action__in=[GOAL_CREATED,ASSIGNMENT_CREATED],metadata__sydney_request_id=key).first()
            if prior:
                m=prior.metadata
                if m.get("sydney_objective")!=objective:
                    return Response({"detail":"Request ID reused for a different objective."},status=409)
                return Response({"handled":True,"kind":"goal" if prior.action==GOAL_CREATED else "assignment","id":m.get("goal_id") or m.get("assignment_id"),"created":False,"message":"This request was already recorded. Check the existing work queue."})
            if match:
                name=match.group(1).lower()
                task=match.group(2).strip()
                if AuditLog.objects.filter(actor=request.user,action=ASSIGNMENT_CREATED).count()>=MAX_ITEMS:
                    return Response({"detail":"Pilot assignment limit reached."},status=429)
                identifier=str(uuid4())
                AuditLog.objects.create(actor=request.user,action=ASSIGNMENT_CREATED,metadata={"request_id":key,"sydney_request_id":key,"sydney_objective":objective,"assignment_id":identifier,"role":roles[name],"kind":"TASK","description":task,"ticket_id":None,"requires_approval":True,"suggested_next_action":"Review assignment scope and available tools before execution."})
                return Response({"handled":True,"kind":"assignment","id":identifier,"created":True,"message":name.title()+" has a saved assignment awaiting review. Work has not yet been executed.","url":"/sync/assist/assignments"},status=201)
            if AuditLog.objects.filter(actor=request.user,action=GOAL_CREATED).count()>=MAX_GOALS:
                return Response({"detail":"Pilot goal limit reached."},status=429)
            identifier=str(uuid4())
            from .assist_delegation_views import TEMPLATES
            assignments = TEMPLATES["BUSINESS_GROWTH_REVIEW"] if growth_review else [
                ("RESEARCH_ANALYST","Review existing internal prospect records."),
                ("SALES_MANAGER","Prepare unsent outreach from approved research."),
                ("CHIEF_OF_STAFF","Summarize approved results and decisions.")]
            steps=[{"id":str(uuid4()),"role":role,"task":task} for role,task in assignments]
            AuditLog.objects.create(actor=request.user,action=GOAL_CREATED,metadata={"goal_id":identifier,"goal":objective,"steps":steps,"source_mode":"INTERNAL_ONLY","public_search_query":"","sydney_request_id":key,"sydney_objective":objective})
            job,result=enqueue_goal(request.user,identifier)
            if job is None:
                transaction.set_rollback(True)
                return Response({"detail":"Could not enroll internal workflow."},status=409)
            return Response({"handled":True,"kind":"goal","id":identifier,"created":True,"job":serialize_job(job),"message":("Business acquisition review queued. Goal "+identifier+"; job "+job.state+". Sophia, Olivia, Naomi, Rebecca and Sydney are assigned. Each handoff requires review; no external messages will be sent." if growth_review else "Internal prospect review queued with research, sales drafts and executive review. Each handoff requires review. No external messages will be sent."),"url":"/sync/assist/daily"},status=201)


def refresh_due_sydney_sports():
    """One opted-in pilot per invocation, with atomic daily claim before network I/O."""
    from datetime import timedelta
    from django.contrib.auth import get_user_model
    from .assist_pilot_views import _pilot
    claim_action="sync_assist.chief.sports_refresh_claim"
    now=timezone.now()
    ids=AuditLog.objects.filter(action=SPORTS_AUTO_ACTION).order_by().values_list("actor_id",flat=True).distinct()[:20]
    for user in get_user_model().objects.filter(pk__in=list(ids),is_active=True):
        if not _pilot(user): continue
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            if not sports_refresh_enabled(user): continue
            if AuditLog.objects.filter(actor=user,action__in=[claim_action,SPORTS_IMPORT_ACTION],created_at__gte=now-timedelta(hours=24)).exists(): continue
            AuditLog.objects.create(actor=user,action=claim_action,metadata={"claimed_at":now.isoformat()})
        try:
            result=import_sydney_sports(user)
            return {"processed":1,"created":len(result["created_ids"]),"updated":len(result["updated_ids"]),"failed_feeds":result["failed_feeds"]}
        except Exception:
            AuditLog.objects.create(actor=user,action="sync_assist.chief.sports_refresh_error",metadata={"reason":"Refresh failed; retry on next daily cycle."})
            return {"processed":1,"failed":True}
    return {"processed":0}


DAILY_MONITOR_ACTION="sync_assist.chief.daily_monitor.v1"
DAILY_MONITOR_RECEIPT="sync_assist.chief.daily_monitor.receipt"
DAILY_MONITOR_CLAIM="sync_assist.chief.daily_monitor.claim"

def daily_monitor_status(user):
    from datetime import timedelta
    setting=AuditLog.objects.filter(actor=user,action=DAILY_MONITOR_ACTION).order_by("-id").first()
    enabled=bool(setting and (setting.metadata or {}).get("enabled") is True)
    claim=AuditLog.objects.filter(actor=user,action=DAILY_MONITOR_CLAIM).order_by("-id").first()
    receipt=AuditLog.objects.filter(actor=user,action=DAILY_MONITOR_RECEIPT).order_by("-id").first()
    return {"kind":"standing","objective":"Daily executive task review","enabled":enabled,"interval_hours":24,
        "next_due_at":max(timezone.now(),claim.created_at+timedelta(hours=24)).isoformat() if enabled and claim else timezone.now().isoformat() if enabled else None,
        "last_success_at":receipt.created_at.isoformat() if receipt and receipt.metadata.get("ok") else None,
        "last_result":receipt.metadata if receipt else None,"requires_runtime":True}

def refresh_due_sydney_daily_review():
    from datetime import timedelta
    from django.contrib.auth import get_user_model
    now=timezone.now()
    ids=AuditLog.objects.filter(action=DAILY_MONITOR_ACTION).order_by().values_list("actor_id",flat=True).distinct()[:20]
    for user in get_user_model().objects.filter(pk__in=list(ids),is_active=True):
        if not _pilot(user): continue
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            if not daily_monitor_status(user)["enabled"]: continue
            if AuditLog.objects.filter(actor=user,action=DAILY_MONITOR_CLAIM,created_at__gte=now-timedelta(hours=24)).exists(): continue
            AuditLog.objects.create(actor=user,action=DAILY_MONITOR_CLAIM,metadata={})
        try:
            result=reconcile_sydney_daily_tasks(user)
            receipt={"ok":True,"created":result["created"],"open_tasks":sum(t["status"]=="OPEN" for t in result["tasks"])}
        except Exception:
            receipt={"ok":False,"reason":"Daily review failed; retry on next cycle."}
        AuditLog.objects.create(actor=user,action=DAILY_MONITOR_RECEIPT,metadata=receipt)
        return {"processed":1,**receipt}
    return {"processed":0}


PROPERTY_MONITOR="sync_assist.chief.property_monitor.v1"
PROPERTY_RECEIPT="sync_assist.chief.property_monitor.receipt"
PROPERTY_CLAIM="sync_assist.chief.property_monitor.claim"

def property_monitor_status(user):
    from datetime import timedelta
    setting=AuditLog.objects.filter(actor=user,action=PROPERTY_MONITOR).order_by("-id").first()
    enabled=bool(setting and (setting.metadata or {}).get("enabled") is True)
    claim=AuditLog.objects.filter(actor=user,action=PROPERTY_CLAIM).order_by("-id").first()
    receipt=AuditLog.objects.filter(actor=user,action=PROPERTY_RECEIPT).order_by("-id").first()
    return {"kind":"standing","objective":"Sarah's property review","enabled":enabled,"interval_hours":24,
        "next_due_at":max(timezone.now(),claim.created_at+timedelta(hours=24)).isoformat() if enabled and claim else timezone.now().isoformat() if enabled else None,
        "last_success_at":receipt.created_at.isoformat() if receipt and receipt.metadata.get("ok") else None,"requires_runtime":True}

def run_property_review(user):
    from .assist_property_portfolio import build_property_review
    from django.contrib.auth import get_user_model
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        result=build_property_review(user)
        properties=result["properties"]
        flags=[{"id":p["id"],"name":p["name"],"detail_url":p["detail_url"],
            "overdue_projects":p["operations"]["overdue_projects"],
            "leases_ending":p["operations"]["recorded_leases_ending_within_60_days"],
            "correspondence_issues":p["correspondence_issues"]} for p in properties
            if p["operations"]["overdue_projects"] or p["operations"]["recorded_leases_ending_within_60_days"] or p["correspondence_issues"]]
        previous=AuditLog.objects.filter(actor=user,action=PROPERTY_RECEIPT).order_by("-id").first()
        changed=not previous or (previous.metadata or {}).get("flags")!=flags
        report={"ok":True,"property_count":len(properties),"flags":flags,"changed":changed,
            "generated_at":timezone.now().isoformat(),"coverage_note":result["coverage_note"],
            "ledger_verified":False,"mailbox_scanned":False,"model_calls":0}
        AuditLog.objects.create(actor=user,action=PROPERTY_RECEIPT,metadata=report)
        return report

def refresh_due_sydney_property_review():
    from django.contrib.auth import get_user_model
    from datetime import timedelta
    import logging
    ids=AuditLog.objects.filter(action=PROPERTY_MONITOR).order_by().values_list("actor_id",flat=True).distinct()[:20]
    for user in get_user_model().objects.filter(pk__in=list(ids),is_active=True):
        if not _pilot(user): continue
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            if not property_monitor_status(user)["enabled"]: continue
            if AuditLog.objects.filter(actor=user,action=PROPERTY_CLAIM,created_at__gte=timezone.now()-timedelta(hours=24)).exists(): continue
            AuditLog.objects.create(actor=user,action=PROPERTY_CLAIM,metadata={})
        try:
            report=run_property_review(user)
            return {"processed":1,"properties":report["property_count"],"flagged":len(report["flags"]),"changed":report["changed"]}
        except Exception:
            logging.getLogger(__name__).exception("Sarah property review failed")
            return {"processed":1,"failed":True}
    return {"processed":0}


FOLLOWUP_CATALOG={
    "ymca":("Follow up on YMCA Vice President of Athletics application (Job 308)","CHIEF_OF_STAFF","/customer/tasks"),
    "tiffany":("Follow up on Tiffany Tolliver debt consolidation response","FINANCE_MANAGER","/customer/finance"),
    "inspection":("Follow up on Roxana Section 8 inspection correspondence","PROPERTY_MANAGER","/pm/properties"),
    "marcus":("Follow up on Marcus Poole correspondence regarding Roxana","PROPERTY_MANAGER","/pm/properties"),
    "abatement":("Resolve Roxana housing assistance abatement","PROPERTY_MANAGER","/pm/properties"),
    "rent":("Reconcile Roxana rent and housing assistance ledger","PROPERTY_MANAGER","/pm/properties"),
    "loan":("Review consolidation loan approval and terms","FINANCE_MANAGER","/customer/finance"),
}
def sydney_followups(user, objectives=None):
    from django.contrib.auth import get_user_model
    from datetime import timedelta
    from personal_calendar.models import PersonalCalendarEvent,PersonalCalendarEventAudit
    if objectives is not None and (not isinstance(objectives,list) or len(objectives)>len(FOLLOWUP_CATALOG) or any(not isinstance(k,str) or k not in FOLLOWUP_CATALOG for k in objectives)):
        from rest_framework.exceptions import ValidationError
        raise ValidationError("Unsupported follow-up objective.")
    created=[]
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        rows=PersonalCalendarEvent.objects.filter(owner=user,status="ACTIVE",metadata__entity_type="TASK")
        for key in dict.fromkeys(objectives or []):
            title,role,url=FOLLOWUP_CATALOG[key]
            if rows.filter(metadata__sydney_action_key="followup:"+key).exists(): continue
            now=timezone.now()
            row=PersonalCalendarEvent.objects.create(owner=user,title=title,start_at=now,end_at=now+timedelta(minutes=15),source="SYNC",created_by_sync=True,metadata={"entity_type":"TASK","task_status":"OPEN","task_unscheduled":True,"origin":"SYDNEY","sydney_action_key":"followup:"+key,"action_url":url,"assigned_role":role,"execution_status":"PENDING","due_date":now.astimezone(__import__("zoneinfo").ZoneInfo("America/Chicago")).date().isoformat()})
            PersonalCalendarEventAudit.objects.create(event=row,actor=user,action="CREATED",changes={"origin":"SYDNEY_FOLLOWUP"})
            created.append(row.pk)
        items=[{"id":r.pk,"title":r.title,"status":r.metadata.get("task_status","OPEN"),"role":r.metadata.get("assigned_role"),"execution_status":r.metadata.get("execution_status"),"url":r.metadata.get("action_url")} for r in rows.filter(metadata__sydney_action_key__startswith="followup:").order_by("id")[:30]]
    return {"created_ids":created,"followups":items,"mail_monitor_active":False,"ledger_modified":False,"financial_sheet_modified":False}
