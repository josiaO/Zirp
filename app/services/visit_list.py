"""The list of visits: newest first, one page at a time, or every car inside.

``light`` rows carry only what a list shows. They skip the photo lookup and
read columns instead of whole records, so a list of every car inside can be
asked for again and again without loading the site's computer.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DEFAULT_SITE_ID, ParkingSession
from app.services.fee_engine import calculate_car1_fee, load_active_rules, normalize_tariff_rules
from app.services.simulation import OPEN_STATUSES
from app.services.site_policy import site_policy, site_zoneinfo

PAGE = 1000            # full rows, with their photo
LIGHT_PAGE = 5000      # rows for a list

_COLUMNS = tuple(getattr(ParkingSession, name) for name in (
    "id", "plate", "parker_kind", "status", "receipt_status", "entry_time", "exit_time", "currency", "gate_id",
    "amount_due", "amount_paid", "public_token", "car_type", "site_id", "tariff_rules"))


def visits_query(what, *, q: str = "", status: str = "", inside: bool = False, before_id: int | None = None):
    query = select(*what)
    needle = "".join(ch for ch in (q or "").upper() if ch.isalnum())
    if needle:
        query = query.where(ParkingSession.plate.contains(needle))
    if status:
        query = query.where(ParkingSession.status == status)
    if inside:
        # The same words the Dashboard counts with: a car that has paid and not yet left is inside.
        query = query.where(ParkingSession.status.in_(sorted(OPEN_STATUSES)))
    if before_id:
        query = query.where(ParkingSession.id < int(before_id))
    return query.order_by(ParkingSession.id.desc())


class LiveDue:
    """What a visit owes right now (read only: nothing is saved).

    The stored ``amount_due`` is written when a fee is quoted (exit, pay
    page), so an open visit otherwise shows 0 however long it has stayed.
    """

    def __init__(self, db: Session):
        self.db = db
        self.now = datetime.now(timezone.utc)
        self.rules: dict = {}

    def _rules(self, row) -> dict:
        kind = row.car_type or "Car1"
        if row.tariff_rules:
            key = (kind, json.dumps(row.tariff_rules, sort_keys=True))
            if key not in self.rules:
                self.rules[key] = normalize_tariff_rules(row.tariff_rules, car_type=kind)
        else:
            key = (kind, int(row.site_id or DEFAULT_SITE_ID))
            if key not in self.rules:
                self.rules[key] = load_active_rules(self.db, kind, site_id=key[1])
        return self.rules[key]

    def add(self, row, body: dict) -> None:
        body["due_now"] = None
        if row.exit_time is not None or (row.status or "").upper() in {"PAID", "CLOSED", "REVOKED"}:
            return
        if (row.parker_kind or "CASUAL").upper() != "CASUAL" or not row.entry_time:
            return
        try:
            due = float(calculate_car1_fee(row.entry_time, self.now, self._rules(row)).due)
        except Exception:
            return          # a tariff that cannot be read must not hide the visit
        body["due_now"] = max(0.0, due - float(row.amount_paid or 0))
        body["amount_due"] = max(float(body.get("amount_due") or 0), due)


def light_visits(db: Session, *, limit: int, **filters) -> list[dict]:
    zone = site_zoneinfo(site_policy(db))
    due = LiveDue(db)

    def local(when):
        if when is None:
            return None
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(zone).isoformat()

    out = []
    for row in db.execute(visits_query(_COLUMNS, **filters).limit(limit)):
        body = {
            "id": row.id, "plate": row.plate, "parker_kind": row.parker_kind or "CASUAL", "status": row.status,
            "receipt_status": row.receipt_status or "", "entry_time": local(row.entry_time), "exit_time": local(row.exit_time),
            "currency": row.currency, "gate_id": row.gate_id, "amount_due": float(row.amount_due or 0),
            "amount_paid": float(row.amount_paid or 0), "public_token": row.public_token or "",
        }
        due.add(row, body)
        out.append(body)
    return out
