"""Whether each site is Good, Needs attention or Down, in words for a manager.

Down: no contact with a lane PC, or no entry camera or no exit camera works.
Needs attention: a camera, printer, backup, disk or payment problem.

Nothing technical leaves here: no address, computer name, folder or error text.
The full story is in the setup checklist and the log, for the Admin.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Camera, Gate, Node, NodeGateAssignment, Receipt
from app.services.lane_status import ONLINE_CAMERA
from app.services.site_policy import as_site_local, format_when

log = logging.getLogger("smartpark")

GOOD, ATTENTION, DOWN = "good", "attention", "down"
SILENT_AFTER = timedelta(minutes=5)
ADMIN, SUPERVISOR = "Admin", "Supervisor"
SIDES = {"ENTRY": "entry", "EXIT": "exit"}


@dataclass(frozen=True)
class Problem:
    text: str
    who: str                    # who should handle it
    since: datetime | None = None
    down: bool = False


@dataclass
class Health:
    server: list[Problem] = field(default_factory=list)            # of the Site Server, so of every site
    sites: dict[int, list[Problem]] = field(default_factory=dict)
    stale: dict[int, list[str]] = field(default_factory=dict)      # lanes whose numbers may be old

    def of(self, site: int) -> list[Problem]:
        return sorted([*self.sites.get(site, []), *self.server], key=lambda problem: not problem.down)


def level(problems: list[Problem]) -> str:
    return DOWN if any(problem.down for problem in problems) else ATTENTION if problems else GOOD


def _aware(when: datetime | None) -> datetime | None:
    return when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)


def clock(when: datetime, now: datetime, policy: dict[str, Any]) -> str:
    """The time, and the day too when it is not today."""
    if as_site_local(when, policy).date() != as_site_local(now, policy).date():
        return format_when(when, policy)
    return format_when(when, {**policy, "date_format": "YYYY-MM-DD"}).split(" ", 1)[1]


def ago(span: timedelta) -> str:
    hours = int(span.total_seconds() // 3600)
    if hours < 1:
        return f"{max(1, int(span.total_seconds() // 60))} min"
    return f"{hours} h" if hours < 48 else f"{hours // 24} days"


def _lanes(db: Session, now: datetime, policy: dict[str, Any], health: Health) -> None:
    gates = {gate.id: gate for gate in db.scalars(select(Gate))}
    quiet: set[int] = set()
    for node in db.scalars(select(Node).where(Node.node_type == "EDGE_NODE", Node.status == "ACTIVE", Node.revoked_at.is_(None))):
        own = [gates[gate_id] for gate_id in db.scalars(select(NodeGateAssignment.gate_id).where(
            NodeGateAssignment.node_id == node.id, NodeGateAssignment.enabled.is_(True)).order_by(NodeGateAssignment.gate_id)) if gate_id in gates]
        if not own:
            continue
        names, problems = " and ".join(gate.name for gate in own), health.sites.setdefault(node.site_id, [])
        seen = _aware(node.last_seen_at)
        if seen is None:
            problems.append(Problem(f"The lane PC of {names} has never been connected", ADMIN))
        elif now - seen > SILENT_AFTER:
            when = clock(seen, now, policy)
            problems.append(Problem(f"No contact with the lane PC of {names} since {when}", ADMIN, seen, down=True))
            health.stale.setdefault(node.site_id, []).append(f"{names}: nothing new since {when}")
            quiet.update(gate.id for gate in own)
    cameras: dict[int, list[Camera]] = {}
    for camera in db.scalars(select(Camera).where(Camera.enabled.is_(True)).order_by(Camera.id)):
        cameras.setdefault(camera.site_id, []).append(camera)
    for site, rows in cameras.items():
        problems = health.sites.setdefault(site, [])
        # What a silent lane PC last said about its cameras is old news: the line above covers them.
        off = [camera for camera in rows if camera.status not in ONLINE_CAMERA and camera.gate_id not in quiet]
        for side, word in SIDES.items():
            lane = [camera for camera in rows if str(camera.lane_direction or "").upper() == side]
            if lane and all(camera in off for camera in lane):
                since = max((seen for camera in lane if (seen := _aware(camera.last_seen_at))), default=None)
                problems.append(Problem(f"No {word} camera is working" + (f" since {clock(since, now, policy)}" if since else ""),
                                        ADMIN, since, down=True))
                off = [camera for camera in off if camera not in lane]
        for camera in off:
            seen = _aware(camera.last_seen_at)
            side = SIDES.get(str(camera.lane_direction or "").upper(), "")
            gate = gates.get(camera.gate_id)
            words = " ".join(part for part in (gate.name if gate else "A", side, "camera", "" if gate else "without a gate") if part)
            problems.append(Problem(f"{words} offline" + (f" since {clock(seen, now, policy)}" if seen else ""), ADMIN, seen))


def _printer(db: Session, now: datetime, _policy: dict[str, Any]) -> Problem | None:
    from app.infrastructure.hardware.printers import printer_adapter
    from app.services.simulation import parking_settings

    settings = parking_settings(db)
    adapter = printer_adapter(settings.get("printer_adapter"), printer_name=settings.get("printer_name") or "")
    if adapter.id == "simulated":
        return None
    if not asyncio.run(adapter.health()).get("ok"):
        return Problem("The ticket printer is not ready", SUPERVISOR)
    last = db.scalar(select(Receipt).order_by(Receipt.id.desc()).limit(1))
    if last is not None and last.printer_error and now - _aware(last.created_at) < timedelta(days=1):
        return Problem("The last ticket did not print. Check the paper", SUPERVISOR, _aware(last.created_at))
    return None


def _backup(db: Session, now: datetime, _policy: dict[str, Any]) -> Problem | None:
    from app.services.backup import STALE_AFTER, public_backup_status

    status = public_backup_status(db, now=now)
    if not status["warnings"]:
        return None
    good = datetime.fromisoformat(status["last_good_at"].replace("Z", "+00:00")) if status["last_good_at"] else None
    if good is None:
        return Problem("There is no backup yet", ADMIN)
    if now - good > STALE_AFTER:
        return Problem(f"Last backup {ago(now - good)} ago", ADMIN, good)
    return Problem("The backup was made, but a copy or a test of it failed", ADMIN)


def _disk(_db: Session, _now: datetime, _policy: dict[str, Any]) -> Problem | None:
    from app.services.retention import disk_state

    state = disk_state()
    return None if state["level"] == "ok" else Problem(
        f"The disk of the Site Server is {'almost full' if state['level'] == 'critical' else 'filling up'}: {state['percent']}% free", ADMIN)


def _payments(db: Session, _now: datetime, _policy: dict[str, Any]) -> Problem | None:
    from app.api.payment_settings import payment_settings_view

    badge = payment_settings_view(db)["badge"]["id"]
    return {"test": Problem("Mobile payments are in TEST mode: no real money comes in", ADMIN),
            "off": Problem("Drivers can't pay by phone", ADMIN)}.get(badge)


SERVER: tuple[tuple[str, Callable[[Session, datetime, dict[str, Any]], Problem | None]], ...] = (
    ("ticket printer", _printer), ("backup", _backup), ("disk", _disk), ("mobile payments", _payments))


def read(db: Session, now: datetime, policy: dict[str, Any]) -> Health:
    health = Health()
    _lanes(db, now, policy, health)
    for name, check in SERVER:
        try:
            found = check(db, now, policy)
        except Exception as exc:  # noqa: BLE001 - one part that fails must not hide the rest
            log.warning("Manager view: %s could not be checked: %s", name, type(exc).__name__)
            db.rollback()
            found = Problem(f"The {name} could not be checked", ADMIN)
        if found:
            health.server.append(found)
    return health
