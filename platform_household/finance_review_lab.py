"""Stateless, fictional household-finance consent lab.

This module deliberately imports no database/model/provider code. It does not
authorize real household finance. Every request replays bounded synthetic events
into memory. A future durable consent authority needs its own reviewed schema.
"""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
import re

SCOPES = ("summary", "balances", "bills", "income", "transactions", "budgets", "debt_plan", "with_ai")
AS_OF = date(2026, 12, 29)
PEOPLE = {
    "alex": "Alex (demo owner)", "sam": "Sam (demo partner)",
    "pending": "Taylor (invited demo member)", "visitor": "Morgan (other demo household)",
    "admin": "Platform admin (not a member)",
}
FIXTURES = {
    "alex": {
        "balance": "310.00", "debt": {"name": "Demo vehicle debt", "balance": "1200.00", "minimum": "80.00"},
        "bills": [{"name": "Demo internet", "amount": "65.00", "date": "2026-12-29"}],
        "income": [{"name": "Demo rent receipt", "kind": "RENTAL", "amount": "450.00", "date": "2026-12-28"}],
        "transactions": [{"category": "Groceries", "recorded_amount": "42.00"}], "budget": "250.00",
    },
    "sam": {
        "balance": "520.00", "debt": {"name": "Demo card debt", "balance": "900.00", "minimum": "40.00"},
        "bills": [{"name": "Demo insurance", "amount": "50.00", "date": "2027-01-01"}],
        "income": [{"name": "Demo paycheck", "kind": "PAYCHECK", "amount": "600.00", "date": "2026-12-30"}],
        "transactions": [{"category": "Fuel", "recorded_amount": "30.00"}], "budget": "180.00",
    },
    "pending": {
        "balance": "22.00", "debt": {"name": "Demo member debt", "balance": "100.00", "minimum": "10.00"},
        "bills": [], "income": [], "transactions": [], "budget": "55.00",
    },
    "visitor": {
        "balance": "999.00", "debt": {"name": "Other household debt", "balance": "777.00", "minimum": "30.00"},
        "bills": [{"name": "Other household bill", "amount": "99.00", "date": "2026-12-29"}],
        "income": [], "transactions": [], "budget": "111.00",
    },
}
INITIAL = {
    "home-demo": {"revision": 1, "owner": "alex", "members": {"alex": "ACTIVE", "sam": "ACTIVE", "pending": "INVITED"}},
    "other-demo": {"revision": 1, "owner": "visitor", "members": {"visitor": "ACTIVE"}},
}


class LabError(ValueError):
    def __init__(self, message, forbidden=False):
        super().__init__(message)
        self.forbidden = forbidden


def empty_scopes():
    return {name: False for name in SCOPES}


def _exact_scope_map(value):
    if type(value) is not dict or set(value) != set(SCOPES) or any(type(flag) is not bool for flag in value.values()):
        raise LabError("Review every demo category explicitly before confirming.")
    return value.copy()


def _assert_active(house, actor):
    if house["members"].get(actor) != "ACTIVE":
        raise LabError("This fictional person is not an active member of the selected household.", forbidden=True)


def _audience(house):
    return sorted(member for member, status in house["members"].items() if status == "ACTIVE")


def _receipt(records, key, house):
    record = records.get(key)
    if not record or record["type"] != "GRANT":
        return None
    if record["revision"] != house["revision"] or record["audience"] != _audience(house):
        return None
    return record


def _invite_status(house):
    invite = house["invite"]
    if invite is None:
        return "NONE"
    if invite["status"] in ("USED", "REVOKED"):
        return invite["status"]
    if house["clock_hours"] >= invite["expires_hour"]:
        return "EXPIRED"
    if invite["revision"] != house["revision"]:
        return "AUDIENCE_CHANGED"
    return invite["status"]


def _apply_invite_event(house, hid, actor, event, audit):
    """Fictional event replay only. This is not a token or authorization service."""
    kind, eid = event["type"], event["id"]
    base_fields = {"id", "type", "household", "actor"}
    owner = house["owner"]
    if kind == "invite_issue":
        if actor != owner:
            raise LabError("Only the fictional household owner may issue a demo invitation.", forbidden=True)
        if set(event) != base_fields | {"member"}:
            raise LabError("Unexpected invitation fields.")
        member = event.get("member")
        if type(member) is not str or member == owner or house["members"].get(member) not in ("INVITED", "REMOVED"):
            raise LabError("Choose a fictional person who is not an active member.")
        if _invite_status(house) in ("ISSUED", "REQUESTED"):
            raise LabError("Revoke the previous demo invitation first.")
        house["invite"] = {"id": eid, "target": member, "status": "ISSUED", "revision": house["revision"],
                           "expires_hour": house["clock_hours"] + 24}
    elif kind == "invite_advance_time":
        if actor != owner or set(event) != base_fields:
            raise LabError("Only the fictional owner may advance the demo clock.", forbidden=True)
        house["clock_hours"] += 25
    else:
        if set(event) != base_fields | {"invite_id"}:
            raise LabError("Unexpected invitation action fields.")
        invite = house["invite"]
        if invite is None or event["invite_id"] != invite["id"]:
            raise LabError("Unknown demo invitation.")
        state = _invite_status(house)
        if kind == "invite_accept":
            if actor != invite["target"]:
                raise LabError("Only the signed-in fictional addressee may request to join.", forbidden=True)
            if state != "ISSUED" or house["members"].get(actor) not in ("INVITED", "REMOVED"):
                raise LabError("This demo invitation is not usable.")
            invite["status"] = "REQUESTED"
        elif kind == "invite_admit":
            if actor != owner:
                raise LabError("Only the fictional manager may approve a join request.", forbidden=True)
            if state != "REQUESTED":
                raise LabError("An accepted, unexpired demo invitation is required.")
            invite["status"] = "USED"
            house["members"][invite["target"]] = "ACTIVE"
            house["revision"] += 1
        elif kind == "invite_revoke":
            if actor != owner:
                raise LabError("Only the fictional owner may revoke this invitation.", forbidden=True)
            if state not in ("ISSUED", "REQUESTED"):
                raise LabError("Only a current pending invitation may be revoked.")
            invite["status"] = "REVOKED"
    audit.append({"id": eid, "household": hid, "actor": actor, "action": kind.upper(), "revision": house["revision"]})


def replay(events):
    if not isinstance(events, list) or len(events) > 40:
        raise LabError("Preview accepts up to forty fictional events.")
    houses, records, audit, event_ids = deepcopy(INITIAL), {}, [], set()
    for house in houses.values():
        house.update(invite=None, clock_hours=0)
    for event in events:
        if type(event) is not dict:
            raise LabError("Invalid fictional event.")
        event_id, kind, hid, actor = (event.get(field) for field in ("id", "type", "household", "actor"))
        if not isinstance(event_id, str) or not re.fullmatch(r"e[1-9][0-9]{0,5}", event_id) or event_id in event_ids:
            raise LabError("Missing or duplicate simulated audit event.")
        event_ids.add(event_id)
        if type(hid) is not str or hid not in houses or type(actor) is not str or actor not in PEOPLE:
            raise LabError("Unknown fictional household or person.")
        house = houses[hid]
        if kind != "invite_accept":
            _assert_active(house, actor)
        if kind in ("invite_issue", "invite_accept", "invite_admit", "invite_revoke", "invite_advance_time"):
            _apply_invite_event(house, hid, actor, event, audit)
        elif kind in ("grant", "revoke", "preference"):
            owner = event.get("owner")
            if owner != actor:
                raise LabError("Only the data owner can choose or revoke their fictional finance sharing; managers and admins cannot grant it.", forbidden=True)
            expect = {"id", "type", "household", "actor", "owner"}
            if kind == "grant":
                expect |= {"revision", "scopes"}
                if type(event.get("revision")) is not int or event["revision"] != house["revision"]:
                    raise LabError("The audience changed. Review all current members again.")
                scopes = _exact_scope_map(event.get("scopes"))
                record = {"type": "GRANT", "event_id": event_id, "owner": owner, "household": hid,
                          "revision": house["revision"], "audience": _audience(house), "scopes": scopes}
            elif kind == "preference":
                expect |= {"scopes"}
                record = {"type": "PREFERENCE_CHANGE", "event_id": event_id, "owner": owner, "household": hid,
                          "scopes": _exact_scope_map(event.get("scopes"))}
            else:
                record = {"type": "REVOKED", "event_id": event_id, "owner": owner, "household": hid,
                          "scopes": empty_scopes()}
            if set(event) != expect:
                raise LabError("Unexpected event fields; no record is accepted.")
            # Only the latest in-memory record matters. A preference change or
            # revoke invalidates every previous grant, even if flags match again.
            records[(hid, owner)] = record
            audit.append({"id": event_id, "household": hid, "actor": actor, "action": record["type"],
                          "revision": house["revision"], "scopes": record["scopes"]})
        elif kind in ("join", "remove"):
            if set(event) != {"id", "type", "household", "actor", "member"}:
                raise LabError("Unexpected membership event fields.")
            member = event.get("member")
            if actor != house["owner"]:
                raise LabError("Only the fictional household owner can manage demo membership.", forbidden=True)
            if type(member) is not str or member not in house["members"] or member == house["owner"]:
                raise LabError("Choose a fictional invited or removable member.")
            # Existing audience-drift control may rejoin a removed fixture partner.
            # A previously invited new person must use the tested invitation flow.
            if kind == "join" and not (hid == "home-demo" and member == "sam" and house["members"][member] == "REMOVED"):
                raise LabError("New fictional members require an accepted demo invitation.", forbidden=True)
            if kind == "remove" and house["members"][member] != "ACTIVE":
                raise LabError("Only an active fictional member may be removed.")
            new_state = "ACTIVE" if kind == "join" else "REMOVED"
            if house["members"][member] == new_state:
                raise LabError("Duplicate membership state change.")
            house["members"][member] = new_state
            house["revision"] += 1
            audit.append({"id": event_id, "household": hid, "actor": actor,
                          "action": "MEMBERSHIP_" + new_state, "member": member, "revision": house["revision"]})
        else:
            raise LabError("Unsupported fictional event.")
    return houses, records, audit


def _scheduled(rows, through, income=False):
    result = []
    for row in rows:
        if date.fromisoformat(row["date"]) <= through:
            result.append({**row, "status": ("EXPECTED_RECEIPT_UNVERIFIED" if row["date"] < AS_OF.isoformat() else "EXPECTED_NOT_VERIFIED")
                           if income else ("PAST_DUE_DATE_REVIEW" if row["date"] < AS_OF.isoformat() else "DUE_DATE_REVIEW")})
    return result


def _visible(member, scopes, period, assistant=False):
    source = FIXTURES[member]
    through = AS_OF + timedelta(days=6 if period == "weekly" else 0)
    out = {}
    if scopes["summary"]:
        out["summary_note"] = "Selected fictional categories below; no live account balance or payment confirmation."
    if scopes["balances"]:
        out["balance"] = {"recorded_demo_amount": source["balance"], "status": "NOT_BANK_VERIFIED"}
    if scopes["bills"]:
        out["bills"] = _scheduled(source["bills"], through)
    if scopes["income"]:
        out["expected_income"] = _scheduled(source["income"], through, income=True)
        paychecks = [row for row in source["income"] if row["kind"] == "PAYCHECK" and row["date"] >= AS_OF.isoformat()]
        out["next_recorded_paycheck"] = {**min(paychecks, key=lambda row: row["date"]), "status": "EXPECTED_NOT_VERIFIED"} if paychecks else None
    if scopes["transactions"]:
        out["transaction_category_totals"] = deepcopy(source["transactions"])
    if scopes["budgets"]:
        out["monthly_demo_budget"] = source["budget"]
    if scopes["debt_plan"]:
        out["debt_plan"] = {**source["debt"], "status": "RECORDED_PLAN_ONLY"}
    if assistant:
        # Whitney's review does not forward account balances or raw transactions.
        # A plan uses selected, already-recorded due dates / income / debt only.
        out.pop("balance", None)
        out.pop("transaction_category_totals", None)
        out.pop("monthly_demo_budget", None)
    return out


def preview(payload):
    if type(payload) is not dict or set(payload) != {"household", "viewer", "period", "events"}:
        raise LabError("Use only the fictional household, viewer, period and event history.")
    hid, viewer, period = (payload[key] for key in ("household", "viewer", "period"))
    if type(hid) is not str or type(viewer) is not str or hid not in INITIAL or viewer not in PEOPLE or period not in ("daily", "weekly"):
        raise LabError("Choose a supported fictional household, viewer and period.")
    houses, records, audit = replay(payload["events"])
    house = houses[hid]
    _assert_active(house, viewer)
    through = AS_OF + timedelta(days=6 if period == "weekly" else 0)
    all_rows, assistant_rows, reminders = [], [], []
    for member in _audience(house):
        receipt = _receipt(records, (hid, member), house)
        self_view = viewer == member
        scopes = {name: True for name in SCOPES} if self_view else receipt["scopes"].copy() if receipt else empty_scopes()
        partner_visible = any(scopes[name] for name in SCOPES if name != "with_ai")
        all_rows.append({
            "person": member, "name": PEOPLE[member], "is_self": self_view,
            "visibility": "OWN_PRIVATE_VIEW" if self_view else "SHARED_BY_OWNER" if partner_visible else "PRIVATE",
            "details": _visible(member, scopes, period) if self_view or partner_visible else {},
        })
        ai_scopes = scopes if self_view or (receipt and scopes["with_ai"]) else empty_scopes()
        detail = _visible(member, ai_scopes, period, assistant=True)
        if detail:
            assistant_rows.append({"person": member, "name": PEOPLE[member], "details": detail})
            for bill in detail.get("bills", []):
                reminders.append({"owner": member, "kind": "BILL_REVIEW", "date": bill["date"], "draft": f"Review {bill['name']} and verify payment status."})
            for income in detail.get("expected_income", []):
                if income["status"] == "EXPECTED_RECEIPT_UNVERIFIED":
                    reminders.append({"owner": member, "kind": "RECEIPT_REVIEW", "date": income["date"],
                                      "draft": f"Verify whether {income['name']} was received. The recorded expected date alone does not prove it arrived or is missing."})
    owner_record = records.get((hid, viewer))
    receipt = _receipt(records, (hid, viewer), house)
    billed = sum((Decimal(bill["amount"]) for row in assistant_rows for bill in row["details"].get("bills", [])), Decimal("0"))
    upcoming = sum((Decimal(row["amount"]) for member in assistant_rows for row in member["details"].get("expected_income", []) if row["date"] >= AS_OF.isoformat()), Decimal("0"))
    return {
        "source": "SYNTHETIC_HOUSEHOLD_FINANCE_LAB", "household": hid, "viewer": viewer, "period": period,
        "demo_date": AS_OF.isoformat(), "through": through.isoformat(),
        "audience_revision": house["revision"], "audience": [{"person": member, "name": PEOPLE[member], "status": status} for member, status in house["members"].items()],
        "own_preferences": owner_record["scopes"] if owner_record else empty_scopes(), "own_consent_current": bool(receipt),
        "invite": ({"id": house["invite"]["id"], "target": house["invite"]["target"], "status": _invite_status(house),
                    "hours_remaining": max(0, house["invite"]["expires_hour"] - house["clock_hours"]),
                    "simulated": True, "shareable_token": False} if viewer == house["owner"] and house["invite"] else None),
        "members": all_rows,
        "whitney": {"source": "FICTIONAL_RECORDED_SCHEDULES", "recipient": "SYDNEY_REVIEW_ONLY", "period": period,
                    "members": assistant_rows, "draft_reminders": reminders,
                    "scheduled_demo_bill_total": str(billed), "upcoming_demo_expected_income": str(upcoming),
                    "balance_status": "NOT_VERIFIED", "delivery": "NOT_SENT_NO_ACTION",
                    "coverage": "Fictional schedule totals only. Expected income is not a confirmed deposit; possible overlap is for review. No available-cash claim or new bank data."},
        "audit": [entry for entry in audit if entry["household"] == hid],
        "read_receipt": {"household": hid, "viewer": viewer, "revision": house["revision"], "event_count": len(payload["events"]), "mode": "SIMULATED_READ_ONLY"},
        "live_actions": {"records_written": False, "money_moved": False, "messages_sent": False, "provider_called": False},
    }
