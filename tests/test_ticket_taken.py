"""The gate opens on a taken ticket only when the printer really reported it: seen in the printer, then gone."""

from __future__ import annotations

import asyncio
import socket
import threading

import pytest

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.domain.receipt_engine import JOB_ASSISTANCE, JOB_TAKEN
from app.infrastructure.hardware import ticket_sensor
from app.infrastructure.hardware.printers import PrintResult
from app.infrastructure.hardware.receipt_printers import HardwareReceiptPrinter
from app.infrastructure.hardware.ticket_sensor import FULL_STATUS, TICKET_AT_OUTPUT, PrinterLine, Signal, TakenWatch, signals_that_changed
from app.models import AccessDecision, Gate, ParkingSession, SiteSetting
from app.services import ticket_watch
from app.services.node_scope import own_key

HERE = b"\x10\x0f\x20\x00\x00\x00"
GONE = b"\x10\x0f\x00\x00\x00\x00"
IDLE = b"\x12"


class FakeLine:
    """A printer with paper: ``present`` says whether a ticket hangs out of it."""

    key = "system:Test printer"

    def __init__(self, full=True, single=None):
        self.present, self.full, self.single, self.silent = False, full, single, False
        self.script: list[bytes] = []

    def can_ask(self):
        return True

    def ask(self, question):
        if self.silent:
            return b""
        if self.script and question == FULL_STATUS:
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if question == FULL_STATUS:
            return (HERE if self.present else GONE) if self.full else b""
        if question == "100405" and self.single is not None:
            return bytes([0x12 | (self.single if self.present else 0)])
        return IDLE if question == "100401" else b""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    Base.metadata.create_all(engine)
    monkeypatch.setattr(ticket_watch, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(ticket_watch, "SILENT_SECONDS", 0.15)
    monkeypatch.setattr(ticket_watch, "WAIT_SECONDS", 0.6)
    with SessionLocal() as db:
        db.query(SiteSetting).filter(SiteSetting.key == own_key(ticket_watch.KEY)).delete()
        db.commit()
    yield
    ticket_watch._waits.clear()


def _feed(answers, **kw):
    follow = TakenWatch(TICKET_AT_OUTPUT, **kw)
    return [follow.feed(answer, float(second)) for second, answer in enumerate(answers)]


def test_taken_means_seen_and_then_gone_twice():
    assert _feed([HERE, HERE, GONE, GONE]) == [False, False, False, True]
    assert not any(_feed([GONE] * 9))                               # nothing ever came out
    assert not any(_feed([HERE, GONE, HERE, GONE, HERE]))           # a ticket that flutters
    assert not any(_feed([HERE, b"", b"", b"", b""]))               # switched off or unplugged
    assert not any(_feed([HERE, GONE, b"", GONE]))                  # silence starts the count again
    assert not any(_feed([HERE, b"\x00", b"noise", b"\x12", b""]))


def test_an_older_ticket_in_the_printer_does_not_count_as_the_new_one():
    assert not any(_feed([HERE, GONE, GONE, GONE], already_here=True))
    assert _feed([HERE, GONE, GONE, GONE, HERE, GONE, GONE], already_here=True)[-1]


def test_a_cover_or_empty_paper_is_never_learned_as_the_signal():
    for question, ordinary in (("100401", 0x08), ("100401", 0x40)):
        assert not signals_that_changed({question: IDLE}, {question: bytes([0x12 | ordinary])})
    found = signals_that_changed({"100405": IDLE}, {"100405": bytes([0x16])})
    assert found == [Signal("100405", 0, 0x04, 0x04)] and Signal.from_dict(found[0].as_dict()) == found[0]
    assert Signal.from_dict({"ask": "1b40", "byte": 0, "mask": 1, "here": 1}) is None       # only status questions


def _test_ticket(line, *, take=True):
    before = ticket_watch.begin_test(line)
    line.present = True
    stages = []

    def sleep(_seconds):
        stage = ticket_watch.test_state()["stage"]
        stages.append(stage)
        if stage == "TAKE" and take:
            line.present = False

    ticks = iter(range(100_000))
    ticket_watch.follow_test(line, before, sleep=sleep, clock=lambda: float(next(ticks)))
    return ticket_watch.test_state(), stages


def test_the_test_ticket_proves_the_signal():
    line = FakeLine()
    state, stages = _test_ticket(line)
    assert state["stage"] == "PROVEN" and state["done"] and "TAKE" in stages
    with SessionLocal() as db:
        assert ticket_watch.proven_signal(db, line) == TICKET_AT_OUTPUT
        other = FakeLine()
        other.key = "system:Another printer"
        assert ticket_watch.proven_signal(db, other) is None        # proof belongs to one printer


def test_an_undocumented_signal_has_to_work_twice():
    line = FakeLine(full=False, single=0x04)
    assert _test_ticket(line)[0]["stage"] == "AGAIN"
    with SessionLocal() as db:
        assert ticket_watch.proven_signal(db, line) is None
    assert _test_ticket(line)[0]["stage"] == "PROVEN"
    with SessionLocal() as db:
        assert ticket_watch.proven_signal(db, line).mask == 0x04


class CashinoLine(FakeLine):
    """Only answers 10 04 01. ``away``: its answer without a ticket; the other one is given with a ticket."""

    away = b"\x92"

    def ask(self, question):
        there = b"\x12" if self.away == b"\x92" else b"\x92"
        return (there if self.present else self.away) if question == "100401" else b""


@pytest.mark.parametrize("away, here", [(b"\x92", 0), (b"\x12", 0x80)])          # a real printer, and the maker's manual
def test_a_cashino_printer_shows_by_itself_which_way_its_signal_goes(away, here):
    line = CashinoLine(full=False)
    line.away = away
    assert _test_ticket(line)[0]["stage"] == "AGAIN"
    assert _test_ticket(line)[0]["stage"] == "PROVEN"
    with SessionLocal() as db:
        signal = ticket_watch.proven_signal(db, line)
    assert signal == Signal("100401", 0, 0x80, here)
    assert signal.ticket_here(away) is False
    assert signal.ticket_here(b"") is None and signal.ticket_here(b"\xff") is None


def _cashino(answers):
    follow = TakenWatch(Signal("100401", 0, 0x80, 0))
    return [follow.feed(bytes([answer]), float(second)) for second, answer in enumerate(answers)]


def test_an_opened_printer_never_looks_like_a_taken_ticket():
    """Answers recorded from a real printer: cover opened and paper out (32), the ticket moved (b2), closed again (12), taken (92)."""
    assert _cashino([0x92, 0x12, 0x12, 0x92, 0x92]) == [False, False, False, False, True]
    assert _cashino([0x12, 0x32, 0xB2, 0xB2, 0xB2, 0x32, 0x12, 0x92, 0x92]) == [False] * 8 + [True]
    assert not any(_cashino([0x12, 0x32, 0xB2, 0xB2, 0x92, 0x92, 0x92]))      # gone while it was open: staff decides
    assert signals_that_changed({"100401": b"\x12"}, {"100401": b"\xb2"}) == []


def test_a_printer_that_cannot_tell_loses_its_proof():
    line = FakeLine()
    _test_ticket(line)
    line.full = False
    assert _test_ticket(line)[0]["stage"] == "NO_SIGNAL"
    with SessionLocal() as db:
        assert ticket_watch.proven_signal(db, line) is None
    line.silent = True
    assert _test_ticket(line)[0]["stage"] == "NO_ANSWER"


def test_a_ticket_left_in_the_printer_proves_nothing():
    assert _test_ticket(FakeLine(), take=False)[0]["stage"] == "NOT_TAKEN"


# ---- at the gate ----------------------------------------------------------------------

def _enter(monkeypatch, line, plate, drive, *, proven=True):
    from app.application.entry_lane import EntryLaneController
    from app.domain.parking_engine import LanePolicy

    printer = HardwareReceiptPrinter("system", "Test printer")
    printer.line = line
    opened = []

    async def print_receipt(_document):
        line.present = True
        return PrintResult(ok=True, adapter_id="system", status="PRINTED", message="", simulated=False)

    async def health():
        return {"ok": True}

    async def opener(_db, gate, _cameras, **kw):
        opened.append(kw["command_uuid"])

        class Done:
            ok, status, message, adapter_id = True, "OPENED", "", "test"

        return Done()

    monkeypatch.setattr(printer._inner, "print_receipt", print_receipt)
    monkeypatch.setattr(printer._inner, "health", health)

    async def go():
        with SessionLocal() as db:
            if proven:
                ticket_watch.keep_result(db, line, TICKET_AT_OUTPUT)
            gate = db.query(Gate).first()
            if gate is None:
                gate = Gate(name="Entry 1")
                db.add(gate)
                db.commit()
            answer = await EntryLaneController(printer=printer, opener=opener).submit(
                db, {"event_id": f"taken-{plate}", "plate_raw": plate, "plate_normalized": plate, "confidence": 0.99,
                     "confidence_class": "HIGH", "accepted": True, "vehicle_detected": True, "presence": True,
                     "provider": "TEST", "camera_id": 0, "site_id": 1},
                gate=gate, policy=LanePolicy(receipt_required_before_open=True))
            session_id = answer["session"]["id"]
            before = list(opened)
            await drive(line)
        for _ in range(300):
            await asyncio.sleep(0.01)
            if not ticket_watch.busy(line):
                break
        with SessionLocal() as db:
            row = db.get(ParkingSession, session_id)
            reasons = [r.reason for r in db.query(AccessDecision).filter(AccessDecision.session_id == session_id)]
            return answer, before, opened, row, reasons

    return asyncio.run(go())


async def _take(line):
    await asyncio.sleep(0.1)
    line.present = False


async def _leave(_line):
    return None


async def _unplug(line):
    await asyncio.sleep(0.1)
    line.silent = True


def test_the_gate_opens_when_the_driver_takes_the_ticket(monkeypatch):
    answer, before, opened, row, _ = _enter(monkeypatch, FakeLine(), "T301TKN", _take)
    assert answer["reason"] == "waiting_receipt" and not answer["assistance_required"] and before == []
    assert len(opened) == 1 and row.print_job_status == JOB_TAKEN and row.receipt_status == "TAKEN" and row.receipt_taken_at


@pytest.mark.parametrize("plate, drive, why", [("T718BCD", _leave, "not taken"), ("T946FGH", _unplug, "stopped answering")])
def test_the_gate_stays_closed_and_staff_is_called(monkeypatch, plate, drive, why):
    _, _, opened, row, reasons = _enter(monkeypatch, FakeLine(), plate, drive)
    assert opened == [] and row.print_job_status == JOB_ASSISTANCE and any(why in reason for reason in reasons)


def test_an_unproven_printer_never_opens_by_itself(monkeypatch):
    answer, _, opened, row, _ = _enter(monkeypatch, FakeLine(), "T573KLM", _take, proven=False)
    assert answer["assistance_required"] and opened == [] and row.receipt_taken_at is None


def test_a_wait_lost_in_a_restart_calls_staff(monkeypatch):
    from datetime import timedelta

    from app.models import utcnow

    _, _, _, row, _ = _enter(monkeypatch, FakeLine(), "T829NPQ", _leave, proven=False)
    with SessionLocal() as db:
        assert ticket_watch.call_staff_for_lost_waits(db) == 0
        assert ticket_watch.call_staff_for_lost_waits(db, utcnow() + timedelta(seconds=300)) >= 1
        assert db.get(ParkingSession, row.id).print_job_status == JOB_ASSISTANCE


def test_a_ticket_the_printer_refused_is_not_called_printed(monkeypatch):
    printer = HardwareReceiptPrinter("system", "Test printer")

    async def refused(_document):
        return PrintResult(ok=True, adapter_id="system", status="ARCHIVED", message="kept as a file", simulated=True)

    monkeypatch.setattr(printer._inner, "print_receipt", refused)
    monkeypatch.setattr(printer._inner, "health", lambda: asyncio.sleep(0, {"ok": True}))
    assert asyncio.run(printer.print_entry_receipt(None, job_id="1")).status == "FAILED"


def test_a_network_printer_is_asked_over_its_own_address(monkeypatch):
    server = socket.create_server(("127.0.0.1", 0))
    asked = []

    def answer():
        line, _ = server.accept()
        with line:
            asked.append(line.recv(16))
            line.sendall(HERE)

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(settings, "printer_escpos_host", "127.0.0.1")
    monkeypatch.setattr(settings, "printer_escpos_port", server.getsockname()[1])
    line = PrinterLine("escpos")
    assert line.can_ask() and TICKET_AT_OUTPUT.ticket_here(line.ask(FULL_STATUS)) is True and asked == [b"\x10\x04\x14"]
    server.close()
    assert line.ask(FULL_STATUS) == b"" and ticket_sensor.TICKET_AT_OUTPUT.ticket_here(b"") is None


# ---- Print test ticket, against a printer on the network ---------------------------------

class NetworkPrinter(threading.Thread):
    """Takes print jobs and answers status questions like a kiosk ticket printer. ``answers``: whether it knows its ticket."""

    def __init__(self, answers=True):
        super().__init__(daemon=True)
        self.server, self.answers, self.present, self.jobs = socket.create_server(("127.0.0.1", 0)), answers, False, 0
        self.port = self.server.getsockname()[1]

    def run(self):
        while True:
            try:
                line, _ = self.server.accept()
            except OSError:
                return
            with line:
                line.settimeout(2)
                try:
                    data = line.recv(65536)
                    if data == b"\x10\x04\x14":
                        if self.answers:
                            line.sendall(HERE if self.present else GONE)
                    elif len(data) > 16:
                        while line.recv(65536):
                            pass
                        self.jobs, self.present = self.jobs + 1, True
                except OSError:
                    pass


@pytest.mark.parametrize("answers, stage", [(True, "PROVEN"), (False, "NO_ANSWER")])
def test_print_test_ticket_end_to_end(monkeypatch, answers, stage):
    import time

    from fastapi.testclient import TestClient

    from app.api_main import app, ensure_roles
    from app.security import current_user
    from app.models import User

    printer = NetworkPrinter(answers)
    printer.start()
    monkeypatch.setattr(settings, "printer_escpos_host", "127.0.0.1")
    monkeypatch.setattr(settings, "printer_escpos_port", printer.port)
    monkeypatch.setattr(ticket_watch, "SETTLE_SECONDS", 0.1)
    monkeypatch.setattr(ticket_sensor, "ANSWER_SECONDS", 0.05)
    with SessionLocal() as db:
        ensure_roles(db)
        user = db.query(User).first() or User(username="printer-test", password_hash="x")
        db.add(user)
        db.commit()
        db.refresh(user)
        db.expunge(user)
    monkeypatch.setattr("app.security.user_permissions", lambda _user: {"hardware.view"})
    app.dependency_overrides[current_user] = lambda: user
    try:
        client = TestClient(app)
        sent = client.post("/printers/test", json={"printer_adapter": "escpos", "printer_name": ""})
        assert sent.status_code == 200, sent.text
        assert sent.json()["printed"] and sent.json()["watching"] and printer.jobs == 1
        end = time.monotonic() + 30
        while not (state := client.get("/printers/test/ticket").json())["done"] and time.monotonic() < end:
            if state["stage"] == "TAKE":
                printer.present = False
            time.sleep(0.05)
        assert state["stage"] == stage, state
        with SessionLocal() as db:
            assert ticket_watch.describe(db, PrinterLine("escpos"))["proven"] is answers
    finally:
        app.dependency_overrides.pop(current_user, None)
        printer.server.close()


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows device calls")
@pytest.mark.parametrize("answer", [HERE, b""])
def test_the_usb_question_and_answer(answer):
    """A named pipe is opened, written and read with the same Windows calls as a USB printer port."""
    import _winapi
    import time

    from app.infrastructure.hardware import windows_printing

    path = rf"\\.\pipe\zirp-printer-test-{time.monotonic_ns()}"
    pipe = _winapi.CreateNamedPipe(path, _winapi.PIPE_ACCESS_DUPLEX, _winapi.PIPE_WAIT, 1, 512, 512, 0, 0)
    asked = []

    def device():
        try:
            _winapi.ConnectNamedPipe(pipe)
        except OSError:
            pass                                                # already connected
        asked.append(_winapi.ReadFile(pipe, 16)[0])
        if answer:
            _winapi.WriteFile(pipe, answer)

    thread = threading.Thread(target=device, daemon=True)
    thread.start()
    started = time.monotonic()
    got = windows_printing.ask_device(path, bytes.fromhex(FULL_STATUS), 0.4)
    assert got == answer and time.monotonic() - started < 2     # a silent printer holds nobody up
    thread.join(2)
    assert asked == [b"\x10\x04\x14"]
    _winapi.CloseHandle(pipe)


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows device calls")
@pytest.mark.parametrize("loses", [True, False])
def test_answers_get_through_when_windows_loses_one_after_a_read_that_was_given_up(monkeypatch, loses):
    """Measured on Windows 11 build 22000 with a USB ticket printer: each cancelled read swallowed the next answer."""
    import time

    from app.infrastructure.hardware import windows_printing

    port = {"queue": b"", "lost": 0, "asked": 0}
    replies = {b"\x10\x04\x01": b"\x92", b"\x10\x04\x02": b"\x12", b"\x10\x04\x04": b"\x1e", b"\x10\x04\x14": b"\x10\x0f\x00\x20\x00\x00"}

    class Transfer:
        def __init__(self, _handle, function, data, size):
            self.data, self.sent = data, None
            if function is windows_printing._write_file:
                self.sent, port["asked"] = size, port["asked"] + 1
                if port["lost"]:
                    port["lost"] -= 1
                else:
                    port["queue"] += replies.get(data, b"")

        def wait(self, seconds):
            if self.sent is None and not port["queue"]:
                time.sleep(max(0, seconds))
            return self.sent is not None or bool(port["queue"])

        def end(self, seconds):
            if self.sent is not None:
                return self.sent
            if not self.wait(seconds):
                port["lost"] = int(loses)                       # given up: the next answer goes nowhere
                return 0
            got, port["queue"] = port["queue"][:64], b""
            self.data[:len(got)] = got
            return len(got)

    monkeypatch.setattr(windows_printing, "_Transfer", Transfer)
    monkeypatch.setattr(windows_printing, "_create_file", lambda *_args: 1)
    monkeypatch.setattr(windows_printing, "_close_handle", lambda _handle: True)
    port["queue"] = b"\x1e"                                     # left over from another question: never this answer
    for _round in range(3):
        for question, reply in replies.items():
            assert windows_printing.ask_device("usb", question, 0.1) == reply
        assert windows_printing.ask_device("usb", b"\x10\x04\x05", 0.1) == b""      # a question it does not know
    assert port["asked"] == (29 if loses else 18)               # twice only where an answer was lost; the first had an old one to read
