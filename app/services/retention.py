"""How long lane records are kept, and what is never thrown away.

Every pass of a car leaves a read with photos, a decision and a barrier
command. After ``record_retention_days`` they are deleted, so that the disk and
the database stop growing. Visits, payments, receipts, manual openings and the
audit log are never deleted here, and neither are the reads, decisions and
commands of a visit that somebody may still have to look into (``_kept_visit``).

Photos follow their record: once no record points at a photo any more,
``prune_unreferenced_media`` removes the file.
"""

from __future__ import annotations

import logging
import shutil
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AccessDecision, ExitConfirmation, GateCommandRecord, ManualOpenEvent, ParkingSession, PaymentIntent, VehicleCapture,
)

log = logging.getLogger("smartpark.retention")

BATCH = 500
MAX_A_RUN = 50_000                   # rows deleted per table; the next run goes on
SETTLED_INTENTS = ("SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED")
AROUND = timedelta(days=1)           # reads this close to a kept visit or manual opening belong to it

LOW_PERCENT, CRITICAL_PERCENT = 20, 10
CRITICAL_BYTES = 2 * 1024**3


def _aware(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=timezone.utc) if when is not None and when.tzinfo is None else when


def _kept_visit():
    """Not finished, not fully paid, a payment that is open or did not match, opened by hand, or an exit in doubt."""
    from app.services.simulation import OPEN_STATUSES

    return or_(
        ParkingSession.status.in_(tuple(OPEN_STATUSES)),
        ParkingSession.amount_due > ParkingSession.amount_paid,
        ParkingSession.id.in_(select(PaymentIntent.session_id).where(
            PaymentIntent.session_id.is_not(None), PaymentIntent.status.not_in(SETTLED_INTENTS))),
        ParkingSession.id.in_(select(ManualOpenEvent.session_id).where(ManualOpenEvent.session_id.is_not(None))),
        ParkingSession.id.in_(select(ExitConfirmation.session_id).where(ExitConfirmation.session_id.is_not(None))),
    )


class _Keep:
    """What must stay, for one batch of rows."""

    def __init__(self, db: Session, rows: list[Any]):
        plates = {row.plate for row in rows if getattr(row, "plate", "")}
        sessions = {row.session_id for row in rows if getattr(row, "session_id", None)}
        marks = {value for row in rows for value in (getattr(row, "visit_id", ""), getattr(row, "event_id", "")) if value}
        self.sessions: set[int] = set()
        self.marks: set[str] = set()
        self.spans: dict[str, list[tuple[datetime, datetime | None]]] = defaultdict(list)
        wanted = [column.in_(values) for column, values in (
            (ParkingSession.id, sessions), (ParkingSession.plate, plates), (ParkingSession.visit_id, marks),
            (ParkingSession.entry_event_id, marks), (ParkingSession.exit_event_id, marks)) if values]
        if wanted:
            for visit in db.execute(select(
                ParkingSession.id, ParkingSession.plate, ParkingSession.visit_id, ParkingSession.entry_event_id,
                ParkingSession.exit_event_id, ParkingSession.entry_time, ParkingSession.exit_time, ParkingSession.closed_at,
            ).where(or_(*wanted), _kept_visit())):
                self.sessions.add(visit.id)
                self.marks.update(value for value in (visit.visit_id, visit.entry_event_id, visit.exit_event_id) if value)
                end = visit.exit_time or visit.closed_at
                self.spans[visit.plate].append((_aware(visit.entry_time) - AROUND, _aware(end) + AROUND if end else None))
        if plates:
            for plate, when in db.execute(select(ManualOpenEvent.plate, ManualOpenEvent.created_at).where(ManualOpenEvent.plate.in_(plates))):
                self.spans[plate].append((_aware(when) - AROUND, _aware(when) + AROUND))
        ids = [row.id for row in rows if hasattr(row, "event_id")]
        self.captures = set(db.scalars(select(ManualOpenEvent.capture_id).where(ManualOpenEvent.capture_id.in_(ids)))) if ids else set()

    def __call__(self, row: Any) -> bool:
        if getattr(row, "session_id", None) in self.sessions:
            return True
        if hasattr(row, "event_id") and (row.id in self.captures or row.event_id in self.marks or row.visit_id in self.marks):
            return True
        when = _aware(row.created_at)
        return any(start <= when and (end is None or when <= end) for start, end in self.spans.get(getattr(row, "plate", ""), ()))


_TABLES = (
    (AccessDecision, ("id", "session_id", "plate", "created_at"), ()),
    # Opened by hand: that is the record of a manual opening. Still waiting for its answer: not finished.
    (GateCommandRecord, ("id", "session_id", "created_at"),
     (GateCommandRecord.automatic.is_(True), GateCommandRecord.state != "REQUESTED")),
    (VehicleCapture, ("id", "plate", "visit_id", "event_id", "created_at"), ()),
)


def prune_records(new_session: Callable[[], Any], *, days: int | None = None, now: datetime | None = None,
                  pause: float = 0.05, max_rows: int = MAX_A_RUN) -> dict[str, int]:
    """Delete expired lane records, a small batch per transaction so that no lane waits for it."""
    days = max(30, int(days if days is not None else settings.record_retention_days))
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    removed: dict[str, int] = {"days": days}
    for model, names, only in _TABLES:
        last = gone = 0
        while gone < max_rows:
            with new_session() as db:
                # By id, oldest first: it stops at the first young row and never reads the whole table.
                rows = db.execute(select(*(getattr(model, name) for name in names), *(rule.label(f"ok{i}") for i, rule in enumerate(only)))
                                  .where(model.id > last).order_by(model.id).limit(BATCH)).all()
                old = [row for row in rows if _aware(row.created_at) < cutoff]
                if old:
                    keep = _Keep(db, old)
                    ids = [row.id for row in old if all(row[len(names):]) and not keep(row)]
                    if ids:
                        gone += db.execute(delete(model).where(model.id.in_(ids))).rowcount
                        db.commit()
            if len(rows) < BATCH or not old:
                break
            last = rows[-1].id
            time.sleep(pause)
        removed[model.__tablename__] = gone
    return removed


# ------------------------------------------------------------------ free disk

def _places() -> list[Path]:
    """The folders that grow: photos, backups, and the site database when it is on this computer."""
    from app.postgres_bundle import managed

    found = [Path(settings.data_dir), Path(settings.media_dir)]
    own = str(managed().get("data_dir") or "")
    return [*found, Path(own)] if own else found


def disk_state(places: list[Path] | None = None) -> dict[str, Any]:
    """The fullest disk Zirp writes to: ``level`` is ok, low (under 20% free) or critical (under 10%)."""
    worst: dict[str, Any] = {"level": "ok", "percent": 100, "free_bytes": 0, "text": ""}
    seen = set()
    for place in places if places is not None else _places():
        while not place.exists() and place.parent != place:
            place = place.parent
        try:
            usage = shutil.disk_usage(place)
        except OSError:
            continue
        drive = place.absolute().drive or str(place.absolute())
        percent = 100 * usage.free / max(1, usage.total)
        if drive in seen or (seen and percent >= worst["exact"]):
            continue
        seen.add(drive)
        level = "critical" if percent < CRITICAL_PERCENT or usage.free < CRITICAL_BYTES else "low" if percent < LOW_PERCENT else "ok"
        worst = {"level": level, "percent": int(percent), "exact": percent, "free_bytes": usage.free, "drive": drive}
    worst.pop("exact", None)
    size = f"{worst['free_bytes'] / 1024**3:.0f} GB, {worst['percent']}%"
    worst["text"] = {
        "ok": "",
        "low": f"The disk of the Site Server is filling up: {size} free. Make room, or keep lane records for fewer days.",
        "critical": f"The disk of the Site Server is almost full: {size} free. Make room now: when it is full, "
                    "the database stops and no car can be let in or out.",
    }[worst["level"]]
    return worst
