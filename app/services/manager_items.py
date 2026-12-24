"""The list behind a number of the Manager view, and one item of it.

A list never holds a plate, a ticket code, a photo or what somebody typed. Those
come with one item, for ``manager.plates`` only, and the route writes each look
in the audit log. A list and its number are the same conditions, from
app/services/figures, so they cannot disagree.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (AuditLog, KioskDevice, ManualOpenEvent, ParkingSession, PaymentIntent, PaymentTransaction, Subscription,
                        SubscriptionApplication, SubscriptionPlan, User, VehicleCapture)
from app.services import figures
from app.services.dashboard_summary import period_bounds
from app.services.kiosk_lookup import format_stay
from app.services.manager_view import OPENED, _gates_of, _iso, gate_names, only, sites
from app.services.site_policy import format_money, format_when, site_policy

PAGE = 50
_INTENT_STATES = {"PENDING": "Still open", "MISMATCH": "The amount did not match", "FAILED": "Refused", "CANCELLED": "Cancelled",
                  "EXPIRED": "Not answered in time", "RECOVERY_REQUIRED": "Kiosk cash to check"}
_CASES = {"seq_gap": "The kiosk skipped a note number", "seq_conflict": "The kiosk reported one note twice with different amounts",
          "uncertain_note": "The kiosk is not sure it kept a note"}


@dataclass(frozen=True)
class _Ask:
    db: Session
    start: datetime
    end: datetime
    now: datetime
    site: int | None
    hours: int

    @property
    def period(self) -> tuple[datetime, datetime, int | None]:
        return self.start, self.end, self.site


@dataclass(frozen=True)
class Kind:
    title: str
    explain: str
    model: Any
    time: Any
    where: Callable[[_Ask], tuple]
    oldest_first: bool = False


def _often(ask: _Ask) -> tuple:
    newest = figures.often_by_hand(ask.now, ask.site).subquery()
    return (ManualOpenEvent.id.in_(select(newest.c.id)),)


def _applications(ask: _Ask) -> tuple:
    return (SubscriptionApplication.status == "SUBMITTED", *(() if ask.site is None else (SubscriptionApplication.site_id == ask.site,)))


def _accounts(kind: str) -> Callable[[_Ask], tuple]:
    return lambda ask: figures.subscriptions(kind, ask.start, ask.end, ask.now, ask.site)


_V, _P, _I, _S = ParkingSession, PaymentTransaction, PaymentIntent, Subscription
KINDS: dict[str, Kind] = {
    "payments": Kind("Money collected", "Payments confirmed in the period: all methods, subscriptions and tax included.",
                     _P, _P.confirmed_at, lambda ask: figures.counted_payments(*ask.period)),
    "reversed": Kind("Money taken back", "Payments the provider reported as taken back in the period.",
                     _P, _P.reversed_at, lambda ask: figures.taken_back(*ask.period)),
    "failed": Kind("Failed payments", "Mobile prompts sent in the period that brought no money.",
                   _I, _I.created_at, lambda ask: figures.failed(*ask.period)),
    "waiting": Kind("Payments waiting for a decision",
                    "Mobile prompts still open after 15 minutes, amounts that did not match in the last 30 days, and kiosk cash to check.",
                    _I, _I.created_at, lambda ask: figures.waiting(ask.db, ask.now, ask.site), True),
    "entries": Kind("Entries", "Visits by entry time, without cancelled entries.", _V, _V.entry_time, lambda ask: figures.entered(*ask.period)),
    "exits": Kind("Exits", "Visits by exit time, also those a supervisor closed.", _V, _V.exit_time, lambda ask: figures.left(*ask.period)),
    "free": Kind("Free exits", "Casual exits with no fee, those within the free minutes included.",
                 _V, _V.exit_time, lambda ask: figures.left_free(*ask.period)),
    "unpaid": Kind("Unpaid exits", "Casual exits where the fee was higher than what was paid.",
                   _V, _V.exit_time, lambda ask: figures.left_unpaid(*ask.period)),
    "inside": Kind("Cars inside", "Visits not closed at this moment.", _V, _V.entry_time, lambda ask: figures.inside(ask.site)),
    "unpaid_inside": Kind("Unpaid and inside", "Casual cars inside and not fully paid. The fee may not be fixed yet.",
                          _V, _V.entry_time, lambda ask: figures.inside_unpaid(ask.site)),
    "no_exit": Kind("Entry without exit", "Casual cars inside longer than the limit in the site settings.",
                    _V, _V.entry_time, lambda ask: figures.no_exit(ask.now, ask.hours, ask.site), True),
    "manual": Kind("Opened by hand", "Each recorded opening that Zirp did not authorise itself.",
                   ManualOpenEvent, ManualOpenEvent.created_at, lambda ask: figures.opened_by_hand(*ask.period)),
    "often_by_hand": Kind("Often opened by hand", "Cars let through by hand three times or more in 30 days. The newest opening of each.",
                          ManualOpenEvent, ManualOpenEvent.created_at, _often),
    "corrections": Kind("Corrected plates", "Plate reads that a person corrected.",
                        VehicleCapture, VehicleCapture.created_at, lambda ask: figures.corrected(*ask.period)),
    "ticket_exits": Kind("Exits by ticket", "Exits opened by scanning the ticket.", AuditLog, AuditLog.created_at,
                         lambda ask: figures.ticket_exits(ask.start, ask.end, _gates_of(ask.db, ask.site))),
    "applications": Kind("Applications", "Subscription applications waiting for an answer.",
                         SubscriptionApplication, SubscriptionApplication.created_at, _applications, True),
    "subscriptions_active": Kind("Active subscriptions", "Paid and covering this moment.", _S, _S.ends_at, _accounts("active"), True),
    "subscriptions_new": Kind("New subscriptions", "Accounts whose first paid period began to count in the period.",
                              _S, _S.activated_at, _accounts("new")),
    "subscriptions_ending": Kind("Ending soon", "Paid until a day in the next 14, and not renewed.", _S, _S.ends_at, _accounts("ending"), True),
    "subscriptions_ended": Kind("Ended without renewal", "Ended in the last 30 days, and not renewed.", _S, _S.ends_at, _accounts("ended")),
}


# How things stand now, whatever period is chosen.
AS_OF_NOW = {"waiting", "inside", "unpaid_inside", "no_exit", "often_by_hand", "applications", "subscriptions_active", "subscriptions_ending",
             "subscriptions_ended"}


# What each number of the Manager view counts: shown as help beside it, in the back office and on the desktop.
HELP: dict[str, str] = {
    **{name: kind.explain for name, kind in KINDS.items()},
    "today": "All money confirmed today until now: every method, subscriptions and tax included. It is compared with yesterday until the same "
             "time, and with the average of the last four same weekdays until the same time.",
    "week": "Money confirmed since Monday, compared with last week until the same day and time.",
    "month": "Money confirmed since the first of the month, compared with last month until the same day and time.",
    "at_risk": "Cash taken since the last approved count of that person or kiosk.",
    "last_close": "The newest approved count: counted minus expected.",
    "line": "Money confirmed on each day: every method, subscriptions and tax included. The last day is today, so far. A marked day is more than "
            "30% away from the usual for that weekday.",
    "average_stay": "Exit minus entry, for cars that left in the period. Visits closed by a supervisor are left out.",
    "subscription_income": "Subscription payments confirmed in the period. They are part of the money collected.",
    "gates": "Visits by the gate they came in at, and by the gate they left from.",
    "visitors": "Entries in the period by kind of visitor.",
    "decisions": "How the barrier opened, how often a car was held, and how many commands to the barrier failed.",
    "methods": "Money collected in the period by payment method.",
    "taken_by": "Money collected in the period by who took it: the kiosk, the person who was signed in, or nobody for phone payments.",
    "money_gates": "Money collected in the period by the gate where the car came in. Subscriptions have no gate.",
    "by_person": "Openings by hand in the period, by who was signed in.",
    "by_reason": "Openings by hand in the period, by the reason given. Words used fewer than three times are counted together.",
    "leaks_by_hour": "Free exits, openings by hand and unpaid exits together, by hour of the day.",
    "leaks_by_gate": "Free exits, openings by hand and unpaid exits at each gate.",
    "plate_reading": "Plate reads that a person corrected, as a part of all reads at that gate.",
    "status": "Down: no contact with a lane PC, or no entry or no exit camera works. Needs attention: a camera, printer, backup, disk or payment "
              "problem. Good: neither.",
    "money_per_entry": "Money without subscriptions, divided by the casual entries of that day.",
    "entries_per_day": "Visits by entry time on each day, without cancelled entries. The last day is today, so far.",
    "busy_hours": "Entries by hour of the day, all days added up, without today.",
    "busy_days": "Average entries for each weekday, without today.",
    "inside_by_hour": "Average number of cars inside at each hour, without today.",
}


class _Rows:
    """How each table's row is written. ``open_``: one item, with the plate, the photo and the words."""

    def __init__(self, db: Session, policy: dict[str, Any], now: datetime) -> None:
        self.db, self.policy, self.now, self.gates = db, policy, now, gate_names(db)
        self.people = dict(db.execute(select(User.id, User.username)).all())
        self.kiosks = dict(db.execute(select(KioskDevice.device_id, KioskDevice.name)).all())

    def row(self, kind: Kind, row: Any) -> dict[str, Any]:
        when = getattr(row, kind.time.key)
        base = {"id": row.id, "when": _iso(when), "when_label": format_when(when, self.policy) if when else "",
                "gate": None, "who": None, "amount": None, "amount_label": None, "state": None}
        return {**base, **getattr(self, "_" + kind.model.__tablename__)(row)}

    def _amount(self, amount: Any) -> dict[str, Any]:
        return {"amount": float(amount or 0), "amount_label": format_money(amount, self.policy)}

    def _gate(self, *numbers: int | None) -> str | None:
        return next((self.gates[number] for number in numbers if number in self.gates), None)

    def _taker(self, row: Any) -> str:
        if row.provider_id == "kiosk_cash":
            device = str((row.extra or {}).get("device_id") or "")
            return self.kiosks.get(device) or "Kiosk"
        return self.people.get(row.operator_id) or figures.NO_OPERATOR

    # -- one of each table

    def _parking_sessions(self, row: ParkingSession) -> dict[str, Any]:
        owed = float(row.amount_due or 0) - float(row.amount_paid or 0)
        entry, end = (when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc) for when in (row.entry_time, row.exit_time or self.now))
        return {"what": f"Visit {row.id}", "gate": self._gate(row.exit_gate_id if row.exit_time else None, row.entry_gate_id, row.gate_id),
                "who": "Closed by a supervisor" if row.closed_by_supervisor else None, **self._amount(row.amount_due),
                "paid": float(row.amount_paid or 0), "owed": max(0.0, owed), "owed_label": format_money(max(0.0, owed), self.policy),
                "stay_label": format_stay(int((end - entry).total_seconds())), "visitor": row.parker_kind or "CASUAL",
                "state": "Left" if row.exit_time else "Inside" if row.status != "CLOSED" else "Closed, exit not seen"}

    def _payment_transactions(self, row: PaymentTransaction) -> dict[str, Any]:
        bought = (row.extra or {}).get("kind") == figures.SUBSCRIPTIONS
        visit = self.db.get(ParkingSession, row.session_id) if row.session_id else None
        return {"what": "Subscription" if bought else f"Visit {row.session_id}" if row.session_id else "Payment",
                "gate": self._gate(visit.entry_gate_id, visit.gate_id) if visit else None, "who": self._taker(row),
                **self._amount(row.amount), "method": figures.method_name(row.method), "state": "Taken back" if row.reversed_at else "Paid"}

    def _payment_intents(self, row: PaymentIntent) -> dict[str, Any]:
        state = _INTENT_STATES.get(row.status, "To check")
        if row.provider_id == "kiosk_cash":
            state = _CASES.get(str((row.extra or {}).get("kind")), "Kiosk cash to check" if row.status != "PENDING" else "A cash payment was not finished")
        return {"what": "Subscription" if (row.extra or {}).get("kind") == figures.SUBSCRIPTIONS else f"Visit {row.session_id}" if row.session_id
                else "Payment", "who": self._taker(row), **self._amount(row.amount), "method": figures.method_name(row.method), "state": state}

    def _manual_open_events(self, row: ManualOpenEvent) -> dict[str, Any]:
        return {"what": OPENED.get(row.source, "Opened by hand"), "gate": self._gate(row.gate_id), "who": row.operator_name or None,
                **({} if row.session_id is None else self._amount(row.amount_owed)),
                "state": "Seen by a supervisor" if row.acknowledged_at else "Not looked at yet"}

    def _vehicle_captures(self, row: VehicleCapture) -> dict[str, Any]:
        return {"what": "Entry" if row.lane_direction == "ENTRY" else "Exit", "gate": self._gate(row.gate_id), "state": "Corrected"}

    def _audit_logs(self, row: AuditLog) -> dict[str, Any]:
        number = row.detail.split(" ", 1)[0].removeprefix("gate=")
        return {"what": f"Visit {row.target_id}", "gate": self._gate(int(number)) if number.isdigit() else None, "who": row.actor or None,
                "state": "Opened by ticket"}

    def _subscription_applications(self, row: SubscriptionApplication) -> dict[str, Any]:
        plan = self.db.get(SubscriptionPlan, row.requested_plan_id) if row.requested_plan_id else None
        return {"what": f"{'Company' if row.applicant_type == 'COMPANY' else 'Private'} application" + (f" for {plan.name}" if plan else ""),
                "cars": len(row.plates or []), "state": "Waiting for an answer"}

    def _subscriptions(self, row: Subscription) -> dict[str, Any]:
        return {"what": row.plan_name or "Subscription", **self._amount(row.amount), "cars": row.cars,
                "from_label": format_when(row.starts_at, self.policy) if row.starts_at else None,
                "until_label": format_when(row.ends_at, self.policy) if row.ends_at else None,
                "state": "Active" if row.ends_at and (row.ends_at if row.ends_at.tzinfo else row.ends_at.replace(tzinfo=timezone.utc)) > self.now
                else "Ended"}

    # -- with the plate and the photo

    def _photo(self, *stored: str | None) -> str | None:
        from app.services.manual_open import _read_media

        for ref in stored:
            data = _read_media(ref or "")
            if data[:2] == b"\xff\xd8":
                return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return None

    def _car(self, visit: ParkingSession | None) -> dict[str, Any]:
        from app.services.kiosk_lookup import capture_for_session

        if visit is None:
            return {"plate": None, "photo": None}
        capture = capture_for_session(self.db, visit)
        return {"plate": visit.plate, "visit": self._parking_sessions(visit), "entry_label": format_when(visit.entry_time, self.policy),
                "exit_label": format_when(visit.exit_time, self.policy) if visit.exit_time else None,
                "photo": self._photo(capture.snapshot_path, capture.crop_path) if capture else None}

    def open_(self, name: str, kind: Kind, row: Any) -> dict[str, Any]:
        if isinstance(row, ManualOpenEvent):
            more = {"plate": row.plate or None, "photo": self._photo(row.photo_ref, (row.extra or {}).get("crop_ref")), "reason": row.reason,
                    "note": row.acknowledge_note or None}
            if name == "often_by_hand":
                more["openings"] = [
                    {"when_label": format_when(other.created_at, self.policy), "gate": self._gate(other.gate_id), "who": other.operator_name or None,
                     "reason": other.reason}
                    for other in self.db.scalars(select(ManualOpenEvent).where(
                        *figures.opened_by_hand(self.now - timedelta(days=figures.REPEAT_DAYS), self.now, row.site_id),
                        ManualOpenEvent.plate == row.plate).order_by(ManualOpenEvent.id.desc()).limit(PAGE))]
        elif isinstance(row, VehicleCapture):
            box = row.bbox if isinstance(row.bbox, dict) else {}
            more = {"plate": str(box.get("operator_plate") or row.plate), "read_as": row.plate_raw or None,
                    "photo": self._photo(row.snapshot_path, row.crop_path)}
        elif isinstance(row, SubscriptionApplication):
            more = {"plate": ", ".join(str(plate) for plate in row.plates or []) or None, "photo": None, "reference": row.reference}
        elif isinstance(row, Subscription):
            more = {"plate": None, "photo": None}
        else:
            number = row.id if isinstance(row, ParkingSession) else row.target_id if isinstance(row, AuditLog) else row.session_id
            more = self._car(self.db.get(ParkingSession, int(number)) if str(number or "").isdigit() else None)
        return {**self.row(kind, row), **more}


def _ask(db: Session, period: str, site: int | None, now: datetime | None) -> tuple[_Ask, dict[str, Any]]:
    policy, now = site_policy(db), now or datetime.now(timezone.utc)
    bounds = period_bounds(period, now, policy)
    return _Ask(db, bounds["start"], bounds["end"], now, only(sites(db), site), int(policy.get("long_stay_hours") or 24)), policy


def items(db: Session, name: str, period: str = "today", site: int | None = None, page: int = 1, now: datetime | None = None) -> dict[str, Any]:
    kind = KINDS[name]
    ask, policy = _ask(db, period, site, now)
    where = kind.where(ask)
    total = figures.count(db, kind.model, where)
    order = (kind.time.asc(), kind.model.id.asc()) if kind.oldest_first else (kind.time.desc(), kind.model.id.desc())
    found = db.scalars(select(kind.model).where(*where).order_by(*order).offset((page - 1) * PAGE).limit(PAGE)).all()
    rows = _Rows(db, policy, ask.now)
    return {"kind": name, "title": kind.title, "explain": kind.explain, "period": period, "by_period": name not in AS_OF_NOW, "site": site, "total": total, "page": page,
            "pages": max(1, -(-total // PAGE)), "rows": [rows.row(kind, row) for row in found]}


def item(db: Session, name: str, number: int, now: datetime | None = None) -> dict[str, Any] | None:
    """One item of this kind, of any day. None if there is none, or if it is no longer on that list."""
    kind = KINDS[name]
    ask, policy = _ask(db, "today", None, now)
    ask = _Ask(db, datetime(2000, 1, 1, tzinfo=timezone.utc), ask.now + timedelta(days=1), ask.now, None, ask.hours)
    row = db.scalar(select(kind.model).where(kind.model.id == number, *kind.where(ask)))
    if row is None:
        return None
    return {"kind": name, "title": kind.title, **_Rows(db, policy, ask.now).open_(name, kind, row)}
