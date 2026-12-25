"""The "ticket taken" signal: proving it with a test ticket, and opening the entry gate on it.

*Print, wait until the driver takes it, then open* rests on what the printer
itself reports (:mod:`app.infrastructure.hardware.ticket_sensor`). Rules:

* only a signal that was seen to work on this very printer counts;
* the ticket has to be seen in the printer and then seen gone. Silence, a
  printer that is off, an open cover or empty paper are never "taken";
* one printer has one driver at a time: a newer ticket ends the older wait;
* whatever does not end in "taken" keeps the gate closed and calls staff.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infrastructure.hardware.ticket_sensor import FULL_STATUS, QUESTIONS, PrinterLine, Signal, TakenWatch, signals_that_changed, usable
from app.models import Camera, Gate, ParkingSession, SiteSetting, utcnow
from app.services.decision_loop import runs_on_decision_loop
from app.services.node_scope import own_key

log = logging.getLogger("smartpark")

KEY = "ticket_taken_signal"      # with own_key: another computer's printer proves nothing here, even with the same name
LEARNED_ROUNDS = 2              # a bit no maker describes must work with two tickets
POLL_SECONDS = 0.3
WAIT_SECONDS = 180.0            # then staff is called
SILENT_SECONDS = 10.0
LOST_AFTER_SECONDS = 240.0      # a wait that ended with a restart


# ---- the proven signal --------------------------------------------------------------

def stored(db: Session) -> dict[str, Any]:
    row = db.get(SiteSetting, own_key(KEY))
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _store(db: Session, value: dict[str, Any]) -> None:
    row = db.get(SiteSetting, own_key(KEY))
    if row is None:
        db.add(SiteSetting(key=own_key(KEY), value=value))
    else:
        row.value = value
    db.commit()


def proven_signal(db: Session, line: PrinterLine | None) -> Signal | None:
    found = stored(db)
    if line is None or not found or found.get("printer") != line.key:
        return None
    signal = Signal.from_dict(found.get("signal"))
    enough = signal is not None and int(found.get("rounds") or 0) >= (1 if signal.documented else LEARNED_ROUNDS)
    return signal if enough else None


def keep_result(db: Session, line: PrinterLine, signal: Signal | None) -> int:
    """After a test: how many tickets in a row proved this signal. None: the printer showed nothing, so forget it."""
    found = stored(db)
    if signal is None:
        if found.get("printer") == line.key:
            _store(db, {})
        return 0
    same = found.get("printer") == line.key and found.get("signal") == signal.as_dict()
    rounds = (int(found.get("rounds") or 0) if same else 0) + 1
    _store(db, {"printer": line.key, "signal": signal.as_dict(), "rounds": rounds, "proved_at": utcnow().isoformat()})
    return rounds


def describe(db: Session, line: PrinterLine) -> dict[str, Any]:
    """For the screen beside the printer."""
    from app.services.site_policy import format_when, site_policy

    signal = proven_signal(db, line)
    last = db.scalars(select(ParkingSession).where(ParkingSession.receipt_status == "TAKEN", ParkingSession.simulated.is_(False),
                                                   ParkingSession.receipt_taken_at.is_not(None))
                      .order_by(ParkingSession.receipt_taken_at.desc()).limit(1)).first() if signal else None
    return {"proven": signal is not None, "proved_at": stored(db).get("proved_at") if signal else None,
            "last_taken": format_when(last.receipt_taken_at, site_policy(db)) if last is not None else None}


# ---- a driver at the gate -------------------------------------------------------------

@dataclass
class Plan:
    line: PrinterLine
    signal: Signal
    already_here: bool


_waits: dict[str, asyncio.Task] = {}            # touched on the decision loop only


async def prepare(db: Session, printer) -> Plan | None:
    """Before a ticket prints: how its removal will be known. None: this printer cannot tell."""
    line = getattr(printer, "line", None)
    signal = proven_signal(db, line)
    if signal is None:
        return None
    older = _waits.pop(line.key, None)
    if older is not None and not older.done():
        older.cancel()
        await asyncio.gather(older, return_exceptions=True)
    return Plan(line, signal, bool(signal.ticket_here(await asyncio.to_thread(line.ask, signal.ask))))


def start(plan: Plan, row: ParkingSession, *, printer, opener, policy, camera: Camera | None) -> None:
    task = asyncio.get_running_loop().create_task(
        _wait_for_driver(plan, row.id, row.print_job_id or "", printer, opener, policy, camera.id if camera is not None else None),
        name=f"ticket-taken-{row.id}")
    _waits[plan.line.key] = task


def busy(line: PrinterLine) -> bool:
    task = _waits.get(line.key)
    return task is not None and not task.done()


async def watch(line: PrinterLine, signal: Signal, *, already_here: bool = False, seconds: float | None = None) -> str:
    """TAKEN, SILENT (no answers), NEVER_SEEN (no ticket came out) or NOT_TAKEN."""
    started = answered = time.monotonic()
    follow = TakenWatch(signal, already_here=already_here, started=started)
    while (now := time.monotonic()) - started < (WAIT_SECONDS if seconds is None else seconds):
        answer = await asyncio.to_thread(line.ask, signal.ask)
        if signal.ticket_here(answer) is not None:
            answered = now
        elif now - answered > SILENT_SECONDS:
            return "SILENT"
        if follow.feed(answer, now):
            return "TAKEN"
        await asyncio.sleep(POLL_SECONDS)
    return "NOT_TAKEN" if follow.seen_at is not None else "NEVER_SEEN"


WHY = {
    "SILENT": "the ticket printer stopped answering",
    "NEVER_SEEN": "no ticket was seen coming out of the printer",
    "NOT_TAKEN": "the ticket was not taken",
    "REPLACED": "another ticket was printed before this one was taken",
    "RESTARTED": "Zirp restarted while the ticket was waiting",
}


@runs_on_decision_loop
async def _wait_for_driver(plan: Plan, session_id: int, job: str, printer, opener, policy, camera_id: int | None) -> None:
    from app.application.entry_lane import EntryLaneController
    from app.db import short_session

    try:
        outcome = await watch(plan.line, plan.signal, already_here=plan.already_here)
    except asyncio.CancelledError:
        with short_session() as db:
            _call_staff(db, _waiting(db, session_id, job), "REPLACED")
        raise
    except Exception:
        log.exception("TICKET TAKEN watch failed session=%s", session_id)
        outcome = "SILENT"
    try:
        with short_session() as db:
            row = _waiting(db, session_id, job)
            if row is None:
                return                                          # staff let the car in, or it left
            if outcome != "TAKEN":
                _call_staff(db, row, outcome)
                return
            log.info("TICKET TAKEN session=%s", session_id)
            await EntryLaneController(printer=printer, opener=opener).confirm_receipt_taken(
                db, row, policy=policy, gate=db.get(Gate, row.gate_id) if row.gate_id else None,
                camera=db.get(Camera, camera_id) if camera_id else None, sensor_confirmed=True)
    except Exception:
        log.exception("TICKET TAKEN could not be completed session=%s", session_id)


def _waiting(db: Session, session_id: int, job: str) -> ParkingSession | None:
    from app.domain.parking_engine import RECEIPT_PRESENTED
    from app.domain.receipt_engine import JOB_PRESENTED

    row = db.get(ParkingSession, session_id)
    if row is None or row.closed_at is not None or (row.print_job_id or "") != job:
        return None
    return row if row.print_job_status == JOB_PRESENTED and row.lifecycle == RECEIPT_PRESENTED else None


def _call_staff(db: Session, row: ParkingSession | None, why: str) -> None:
    from app.services.decisions import record_access_decision
    from app.services.receipt_jobs import expire_if_not_taken

    if row is None:
        return
    expire_if_not_taken(db, row, timeout_seconds=0, reason=WHY[why])
    record_access_decision(
        db, session=row, plate=row.plate, gate=db.get(Gate, row.gate_id) if row.gate_id else None, lane_direction="ENTRY",
        outcome="ASSISTANCE_REQUIRED", reason=WHY[why], parker_kind=row.parker_kind or "CASUAL", barrier_opened=False)
    log.warning("TICKET NOT TAKEN session=%s: %s; the gate stays closed", row.id, WHY[why])


def call_staff_for_lost_waits(db: Session, now=None) -> int:
    """Waits that ended with the program: nobody watches their ticket any more."""
    from app.domain.parking_engine import RECEIPT_PRESENTED
    from app.domain.receipt_engine import JOB_PRESENTED

    rows = db.scalars(select(ParkingSession).where(
        ParkingSession.lifecycle == RECEIPT_PRESENTED, ParkingSession.print_job_status == JOB_PRESENTED,
        ParkingSession.closed_at.is_(None),
        ParkingSession.receipt_printed_at < (now or utcnow()) - timedelta(seconds=LOST_AFTER_SECONDS)).limit(200)).all()
    for row in rows:
        _call_staff(db, row, "RESTARTED")
    return len(rows)


# ---- the test ticket --------------------------------------------------------------------

_test_lock = threading.Lock()
_test: dict[str, Any] = {"stage": "NONE", "message": ""}
TAKE_SECONDS = 60.0
SETTLE_SECONDS = 2.0

SAYS = {
    "PRINTING": "Printing. Leave the ticket in the printer.",
    "TAKE": "Take the ticket now.",
    "PROVEN": "Ticket taken. The printer reported it, so the gate can wait for it.",
    "AGAIN": "Ticket taken, and the printer reported it. Print one more test ticket to make sure.",
    "NOT_TAKEN": "The ticket was not taken within a minute. Nothing was changed. Print another one to try again.",
    "NO_SIGNAL": "The ticket was sent, but this printer does not report when a ticket is taken. "
                 "With 'wait until the driver takes it', staff has to let every car in.",
    "NO_ANSWER": "The ticket was sent, but this printer does not answer questions about its state, so it cannot report when a ticket is taken. "
                 "With 'wait until the driver takes it', staff has to let every car in.",
}


def test_state() -> dict[str, Any]:
    with _test_lock:
        return dict(_test)


def _say(stage: str, **more: Any) -> None:
    with _test_lock:
        _test.clear()
        _test.update({"stage": stage, "message": SAYS.get(stage, ""), "done": stage not in ("PRINTING", "TAKE"), **more})


def ask_everything(line: PrinterLine) -> dict[str, bytes]:
    return {question: line.ask(question) for question in QUESTIONS}


def begin_test(line: PrinterLine) -> dict[str, bytes] | None:
    """The answers before the ticket prints, or None when this printer has no way back to Zirp."""
    if not line.can_ask():
        _say("NONE")
        return None
    _say("PRINTING")
    return ask_everything(line)


def test_failed() -> None:
    _say("NONE")


def follow_test(line: PrinterLine, before: dict[str, bytes], *, sleep=time.sleep, clock=time.monotonic) -> None:
    """Watch the test ticket come out and go. Blocking: run it in a thread."""
    from app.db import short_session

    def finish(stage: str, signal: Signal | None = None, *, forget: bool = False, **more: Any) -> None:
        if signal is not None or forget:
            with short_session() as db:
                rounds = keep_result(db, line, signal)
            if signal is not None:
                stage = "PROVEN" if signal.documented or rounds >= LEARNED_ROUNDS else "AGAIN"
        _say(stage, **more)

    try:
        sleep(SETTLE_SECONDS)
        candidates, end = [], clock() + 10.0
        after: dict[str, bytes] = {}
        while clock() < end and not candidates:
            first = ask_everything(line)
            sleep(POLL_SECONDS)
            after = ask_everything(line)
            again = {(s.ask, s.mask, s.here) for s in signals_that_changed(before, first)}
            candidates = [s for s in signals_that_changed(before, after) if (s.ask, s.mask, s.here) in again]
        from app.services.printer_monitor import remember_answers

        with short_session() as db:                             # from now on its paper is watched
            remember_answers(db, line, any(usable(question, reads.get(question)) for reads in (before, after) for question in ("100402", "100404")))
        if not candidates:
            answers = any(usable(question, reply) for reads in (before, after) for question, reply in reads.items())
            finish("NO_SIGNAL" if answers else "NO_ANSWER", forget=True)
            return
        _say("TAKE")
        shown = clock()
        watches = [TakenWatch(signal, started=shown) for signal in candidates]
        while clock() - shown < TAKE_SECONDS:
            answers = {signal.ask: line.ask(signal.ask) for signal in candidates}
            taken = [w.signal for w in watches if w.feed(answers[w.signal.ask], clock())]
            if taken:
                known = next((s for s in taken if s.documented), taken[0])
                finish("", known, seconds=round(clock() - shown, 1))
                return
            sleep(POLL_SECONDS)
        finish("NOT_TAKEN")
    except Exception:
        log.exception("ticket taken test failed")
        _say("NO_ANSWER")
