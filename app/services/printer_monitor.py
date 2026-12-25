"""Watches the ticket printer and reports what is wrong with it to :mod:`app.services.device_alerts`.

A printer is asked only after it answered during a test ticket: an office
printer would print the question. While a ticket is being sent nothing is
asked. Runs on every computer with a Site Service: a lane PC (Edge Node) prints
on its own printer.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infrastructure.hardware import printer_turn
from app.infrastructure.hardware.printer_state import PrinterState, read_state
from app.infrastructure.hardware.ticket_sensor import PrinterLine, Signal
from app.models import ParkingSession, SiteSetting, utcnow
from app.services import device_alerts, ticket_watch
from app.services.node_scope import own_key

log = logging.getLogger("smartpark")

KEY = "ticket_printer_answers"
PRINTER, ENTRY = "ticket_printer", "entry"      # the two sources of alerts
LOOK_SECONDS = 3.0
OUT_LOOKS, LOW_LOOKS = 2, 3                     # so many answers in a row: a roll that is being moved flickers
OPEN_SECONDS = 30.0                             # changing the roll takes about this long
STOPPED_SECONDS = 20.0
DEFAULT_TICKET_LEFT_SECONDS = 20
WAITING_MINUTES = 15                            # then the car has gone, whatever the visit says


def remember_answers(db: Session, line: PrinterLine, answers: bool) -> None:
    """After a test ticket: whether this printer may be asked from now on."""
    row = db.get(SiteSetting, own_key(KEY))
    known = row is not None and isinstance(row.value, dict) and row.value.get("printer") == line.key
    if known == answers:
        return
    value = {"printer": line.key if answers else ""}
    if row is None:
        db.add(SiteSetting(key=own_key(KEY), value=value))
    else:
        row.value = value
    db.commit()


def answers(db: Session, line: PrinterLine) -> bool:
    row = db.get(SiteSetting, own_key(KEY))
    return row is not None and isinstance(row.value, dict) and row.value.get("printer") == line.key


@dataclass
class Rules:
    ticket_left_seconds: float = DEFAULT_TICKET_LEFT_SECONDS    # 0: off
    paper_low: bool = True


class PrinterMonitor:
    """Turns single answers into problems that last."""

    def __init__(self) -> None:
        self.forget()

    def forget(self) -> None:
        self.out = self.low = 0
        self.is_low = False
        self.open_since = self.quiet_since = self.here_since = None

    def look(self, line: PrinterLine, signal: Signal | None, rules: Rules, now: float) -> set[str]:
        if line.waiting_jobs():                                 # Windows is sending, or cannot
            self.quiet_since = self.quiet_since if self.quiet_since is not None else now
        else:
            state = read_state(line)
            if state.answered:
                self.quiet_since = None
                self._paper(state, now)
                if signal is not None:
                    self._ticket(signal.ticket_here(line.ask(signal.ask)), now)
            else:
                self.quiet_since = self.quiet_since if self.quiet_since is not None else now
        return self._problems(rules, now)

    def _paper(self, state: PrinterState, now: float) -> None:
        if state.paper_out is not None:
            self.out = self.out + 1 if state.paper_out else 0
        if state.open is not None:
            self.open_since = None if not state.open else self.open_since if self.open_since is not None else now
        if state.paper_low is not None:
            self.low = 0 if state.paper_low == self.is_low else self.low + 1
            if self.low >= LOW_LOOKS:
                self.is_low, self.low = state.paper_low, 0

    def _ticket(self, here: bool | None, now: float) -> None:
        if here is False:
            self.here_since = None
        elif here and self.here_since is None:
            self.here_since = now

    def _problems(self, rules: Rules, now: float) -> set[str]:
        if self.quiet_since is not None and now - self.quiet_since >= STOPPED_SECONDS:
            return {"PAPER_OUT"} if self.out >= OUT_LOOKS else {"PRINTER_STOPPED"}
        found = set()
        if self.open_since is not None:
            # Somebody is at the printer. Only an open cover that stays open is worth a noise.
            if now - self.open_since >= OPEN_SECONDS:
                found.add("PRINTER_OPEN")
        elif self.out >= OUT_LOOKS:
            found.add("PAPER_OUT")
        elif self.is_low and rules.paper_low:
            found.add("PAPER_LOW")
        if self.here_since is not None and rules.ticket_left_seconds > 0 \
                and now - max(self.here_since, printer_turn.last_print()) >= rules.ticket_left_seconds:
            found.add("TICKET_LEFT")
        return found


def drivers_waiting(db: Session) -> dict[str, str]:
    """Cars whose ticket did not work out and whom nobody has let in yet."""
    from app.domain.parking_engine import RECEIPT_PRESENTED, RECEIPT_PRINTING
    from app.domain.receipt_engine import JOB_ASSISTANCE

    since = utcnow() - timedelta(minutes=WAITING_MINUTES)
    plates = db.scalars(select(ParkingSession.plate).where(
        ParkingSession.entry_time >= since, ParkingSession.closed_at.is_(None),
        ParkingSession.print_job_status == JOB_ASSISTANCE, ParkingSession.simulated.is_(False),
        ParkingSession.lifecycle.in_((RECEIPT_PRINTING, RECEIPT_PRESENTED))).order_by(ParkingSession.id.desc()).limit(5)).all()
    return {"DRIVER_WAITING": ", ".join(plate for plate in plates if plate)} if plates else {}


def _number(cfg: dict[str, Any], key: str, default: float) -> float:
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return float(default)


_monitor = PrinterMonitor()
_watched = ""


def look_once(session_factory=None, *, now: float | None = None) -> None:
    """Blocking: run it in a thread."""
    global _watched
    from app.db import short_session
    from app.services.simulation import parking_settings

    with (session_factory or short_session)() as db:
        cfg = parking_settings(db)
        line = PrinterLine(str(cfg.get("printer_adapter") or ""), str(cfg.get("printer_name") or ""))
        may_ask, signal = answers(db, line), ticket_watch.proven_signal(db, line)
        waiting = drivers_waiting(db)
    device_alerts.report(ENTRY, waiting)
    if not may_ask or line.key != _watched:
        _monitor.forget()
        _watched = line.key
    if not may_ask:
        device_alerts.report(PRINTER, {})
        return
    if not ticket_watch.test_state().get("done", True):
        return                                                  # the test ticket has the printer for itself
    rules = Rules(_number(cfg, "ticket_left_alert_seconds", DEFAULT_TICKET_LEFT_SECONDS), bool(cfg.get("paper_low_alert", True)))
    device_alerts.report(PRINTER, _monitor.look(line, signal, rules, time.monotonic() if now is None else now))


async def monitor_loop(interval: float = LOOK_SECONDS) -> None:
    while True:
        try:
            await asyncio.to_thread(look_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("TICKET PRINTER watch failed: %s", type(exc).__name__)
        await asyncio.sleep(interval)
