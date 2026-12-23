"""The "Health and setup checklist": what works on this site and what is still to do.

Read-only, except for one thing: a person's answer to "did the barrier
open?". No program can see that, so it is asked after a test and kept here.
The test itself is the ordinary manual open command (``/gates/{id}/open``).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.services.integrations_overview import ATTENTION, OFF, READY

log = logging.getLogger("smartpark.setup_checklist")

ANSWERS_KEY = "setup_barrier_tests"
SIDES = ("ENTRY", "EXIT")
BACKUP_WITHIN = timedelta(hours=36)     # one night missed is still seen the next day
COPY_ELSEWHERE_WITHIN = timedelta(days=7)
LOW_DISK_PERCENT = 20
LOW_DISK_BYTES = 2 * 1024**3


def _row(state: str, text_: str, **more: Any) -> dict[str, Any]:
    return {"state": state, "text": text_, **more}


def _names(rows: list[str]) -> str:
    return ", ".join(rows[:4]) + (f" and {len(rows) - 4} more" if len(rows) > 4 else "")


def _database(db: Session) -> dict[str, Any]:
    if db.get_bind().dialect.name != "postgresql":
        db.execute(text("SELECT 1"))
        return _row(READY, "The database file answers. A site with more than one computer needs PostgreSQL.")
    version = str(db.scalar(text("SHOW server_version")) or "").split(" ")[0]
    return _row(READY, f"PostgreSQL {version} answers.")


def _cameras(db: Session, devices: list) -> dict[str, Any]:
    from app.deployment_report import HW_CONFIGURED, HW_CONNECTED, HW_ERROR

    cameras = [d for d in devices if d.kind == "ALPR camera" and d.detail != "disabled"]
    if not cameras:
        return _row(ATTENTION, "No camera yet. Add one for each lane.")
    down = [d.name for d in cameras if d.state in {HW_ERROR, HW_CONFIGURED}]
    if down:
        return _row(ATTENTION, f"{len(down)} of {len(cameras)} not connected: {_names(down)}.")
    unread = [d.name for d in cameras if d.state == HW_CONNECTED]
    if unread:
        return _row(ATTENTION, f"Connected, but no plate read yet: {_names(unread)}. Drive a car past.")
    return _row(READY, f"{len(cameras)} connected and reading plates.")


def _answers(db: Session) -> dict[str, Any]:
    from app.models import SiteSetting

    row = db.get(SiteSetting, ANSWERS_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _wiring(gate, side: str) -> str:
    """Which cameras and controllers move this side. A test counts only for the wiring it was done with."""
    rows = [c for c in (gate.cameras or []) if str(c.lane_direction or "").upper() == side]
    return ";".join(f"{c.id}:{c.controller_ip or c.ip_address or ''}" for c in sorted(rows, key=lambda c: c.id))


def _barriers(db: Session, devices: list) -> dict[str, Any]:
    from app.deployment_report import HW_ERROR, HW_OPERATIONAL
    from app.models import Gate
    from app.services.developer import gate_opening_enabled

    gates = list(db.scalars(select(Gate).order_by(Gate.id)))
    states = [d for d in devices if d.kind == "Barrier / gate"]          # the same gates, in the same order
    answers, items = _answers(db), []
    for gate, device in zip(gates, states):
        if not gate.enabled:
            continue
        for side in SIDES:
            wiring = _wiring(gate, side)
            if not wiring:
                continue
            answer = answers.get(f"{gate.id}:{side}") or {}
            answer = answer if answer.get("wiring") == wiring else {}
            if answer.get("moved") is False:
                state, words = ATTENTION, "It did not open in the last test. Check its power, the cable and the controller."
            elif device.state == HW_ERROR:
                state, words = ATTENTION, "The last command failed."
            elif answer.get("moved"):
                state, words = READY, f"Seen opening on {str(answer.get('at') or '')[:10]}."
            elif device.state == HW_OPERATIONAL:
                state, words = READY, "In daily use."
            else:
                state, words = ATTENTION, "Not tested yet."
            items.append({"gate_id": gate.id, "gate": gate.name, "side": side, "state": state, "text": words})
    if not items:
        return _row(OFF, "No barrier yet. It comes with a lane's camera.", items=[])
    allowed = gate_opening_enabled(db)
    todo = [i for i in items if i["state"] != READY]
    if not allowed:
        words = "Opening barriers is switched off on this site (Settings, Developer), so none can be tested."
        return _row(ATTENTION, words, items=items, can_test=False)
    return _row(ATTENTION if todo else READY,
                f"{len(todo)} of {len(items)} still to test." if todo else f"{len(items)} open when told to.", items=items, can_test=True)


def _printer(db: Session, _devices: list) -> dict[str, Any]:
    from app.infrastructure.hardware.printers import printer_adapter
    from app.services.simulation import parking_settings

    cfg = parking_settings(db)
    adapter = printer_adapter(cfg.get("printer_adapter"), printer_name=cfg.get("printer_name") or "")
    if adapter.id == "simulated":
        return _row(OFF, "No ticket printer. Tickets are kept as files and no paper comes out.")
    health = asyncio.run(adapter.health())
    if not health.get("ok"):
        name = health.get("printer_name")
        return _row(ATTENTION, f"Windows on the Site Server does not see the printer {name}." if name else "A printer is chosen, but not which one.")
    return _row(READY, "Set up. Print a test ticket to be sure.", can_test=True)


def _kiosks(db: Session, devices: list) -> dict[str, Any]:
    from app.deployment_report import HW_CONNECTED

    kiosks = [d for d in devices if d.kind == "Payment kiosk" and d.detail != "revoked or inactive"]
    if not kiosks:
        return _row(OFF, "No payment kiosk. Drivers pay an attendant.")
    away = [d.name for d in kiosks if d.state != HW_CONNECTED]
    if away:
        return _row(ATTENTION, f"Not seen in the last 10 minutes: {_names(away)}.")
    return _row(READY, f"{len(kiosks)} signed in.")


def _card(name: str) -> Callable[[Session, list], dict[str, Any]]:
    def read(db: Session, _devices: list) -> dict[str, Any]:
        from app.services.integrations_overview import cards

        card = next(c for c in cards(db) if c["id"] == name)
        words = f"{card['badge']['label']}. {card['text']}" if card.get("badge") else card["text"]
        return _row(card["state"], words)
    return read


def _backup(db: Session, _devices: list) -> dict[str, Any]:
    from app.services.backup import public_backup_status

    status = public_backup_status(db)
    times = [status.get("last_offline_at"), status.get("last_cloud_at") if status.get("last_cloud_ok") else None]
    done = []
    for value in times:
        try:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            continue
        done.append(when if when.tzinfo else when.replace(tzinfo=timezone.utc))
    now = datetime.now(timezone.utc)
    nightly = _last_nightly()
    saved = max(done) if done else None
    elsewhere = "Save one outside this computer too, under Reports: a broken disk takes the nightly copies with it."
    if nightly and now - nightly <= BACKUP_WITHIN:
        text_ = f"Zirp made its last nightly copy on {nightly.date().isoformat()}."
        return _row(READY, text_ if saved and now - saved <= COPY_ELSEWHERE_WITHIN else f"{text_} {elsewhere}")
    if nightly:
        return _row(ATTENTION, f"The last nightly copy is from {nightly.date().isoformat()}. Zirp should make one every night at 02:30: "
                               "is this computer on, and is there room on the disk?")
    first = "Zirp makes one by itself every night at 02:30; there is none on this computer yet."
    if saved and now - saved <= BACKUP_WITHIN:
        return _row(READY, f"Last saved by hand on {saved.date().isoformat()}. {first}")
    return _row(ATTENTION, f"{first} Save one now under Reports.")


def _last_nightly() -> datetime | None:
    """When the newest copy of the "Zirp Nightly Backup" task (zirpctl backup -Daily) was finished."""
    from app.services.database_dump import backup_files

    # No files either when the folder cannot be read: it is for the services and administrators only.
    files = backup_files(Path(settings.data_dir) / "backups" / "daily")
    return datetime.fromtimestamp(files[0].stat().st_mtime, timezone.utc) if files else None


def _disk(_db: Session, _devices: list) -> dict[str, Any]:
    folder = Path(settings.data_dir)
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    usage = shutil.disk_usage(folder)
    percent = int(100 * usage.free / max(1, usage.total))
    low = percent < LOW_DISK_PERCENT or usage.free < LOW_DISK_BYTES
    words = f"{usage.free / 1024**3:.0f} GB free ({percent}%) on the Site Server."
    return _row(ATTENTION if low else READY, words + (" Make room before photos and backups stop." if low else ""))


ROWS: tuple[tuple[str, str, Callable[[Session, list], dict[str, Any]]], ...] = (
    ("database", "Database", lambda db, _devices: _database(db)),
    ("cameras", "Cameras", _cameras),
    ("barriers", "Barriers", _barriers),
    ("printer", "Ticket printer", _printer),
    ("kiosks", "Payment kiosk", _kiosks),
    ("payments", "Mobile money", _card("payments")),
    ("alerts", "Alerts", _card("alerts")),
    ("backup", "Nightly backup", _backup),
    ("disk", "Free disk space", _disk),
)


def checklist(db: Session) -> dict[str, Any]:
    from app.deployment_report import collect_hardware

    problem = False
    try:
        devices = collect_hardware(db, now=datetime.now(timezone.utc))
    except Exception as exc:  # noqa: BLE001 - the other rows are still worth showing
        log.warning("Checklist: devices could not be read: %s", type(exc).__name__)
        db.rollback()
        devices, problem = [], True
    rows = []
    for name, title, read in ROWS:
        try:
            if problem and name in {"cameras", "barriers", "kiosks"}:
                raise RuntimeError("devices unreadable")
            found = read(db, devices)
        except Exception as exc:  # noqa: BLE001 - one part that fails must not hide the rest
            log.warning("Checklist: %s could not be checked: %s", name, type(exc).__name__)
            db.rollback()
            found = _row(ATTENTION, "Could not be checked. See the log on the Site Server.")
        rows.append({"id": name, "title": title, **found})
    todo = sum(1 for row in rows if row["state"] == ATTENTION)
    return {"rows": rows, "todo": todo}


def save_barrier_answer(db: Session, gate, side: str, moved: bool, username: str) -> None:
    """What a person saw. The caller commits, together with its audit row."""
    from app.models import SiteSetting

    side = str(side or "").upper()
    wiring = _wiring(gate, side) if side in SIDES else ""
    if not wiring:
        raise ValueError("This gate has no barrier on that side.")
    answers = _answers(db)
    answers[f"{gate.id}:{side}"] = {"moved": bool(moved), "wiring": wiring, "by": username,
                                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    row = db.get(SiteSetting, ANSWERS_KEY)
    if row is None:
        db.add(SiteSetting(key=ANSWERS_KEY, value=answers))
    else:
        row.value = answers
