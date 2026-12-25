"""Paper low, paper out, a ticket nobody takes: read from the printer, held as alerts, sounded on the PC."""

from __future__ import annotations

import socket
import threading
import wave
from datetime import timedelta

import pytest

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.desktop.device_alerts import BUZZER, Buzzer, banner, rows
from app.domain.parking_engine import RECEIPT_PRESENTED
from app.domain.receipt_engine import JOB_ASSISTANCE
from app.infrastructure.hardware import printer_state, printer_turn, printers
from app.infrastructure.hardware.printer_state import PrinterState, from_escpos
from app.infrastructure.hardware.ticket_sensor import PrinterLine, Signal
from app.models import ParkingSession, SiteSetting, utcnow
from app.services import device_alerts, printer_monitor, ticket_watch
from app.services.printer_monitor import PrinterMonitor, Rules

TAKEN = Signal("100401", 0, 0x80, 0)


class Printer:
    """Answers as recorded from a real 80 mm kiosk printer."""

    adapter, name, key = "system", "Test printer", "system:Test printer"

    def __init__(self):
        self.answers = {"100401": 0x92, "100402": 0x12, "100404": 0x12}
        self.jobs, self.asked = 0, []

    def waiting_jobs(self):
        return self.jobs

    def ask(self, question):
        self.asked.append(question)
        answer = self.answers.get(question)
        return b"" if answer is None else bytes([answer])

    def set(self, **answers):
        self.answers.update({key[1:]: value for key, value in answers.items()})


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    Base.metadata.create_all(engine)
    monkeypatch.setattr(printer_turn, "_last_print", 0.0)

    def wipe():
        device_alerts._active.clear()
        with SessionLocal() as db:
            db.query(SiteSetting).filter(SiteSetting.key.in_((printer_monitor.KEY, ticket_watch.KEY))).delete()
            db.commit()
    wipe()
    yield
    wipe()


def _look(monitor, printer, start, seconds, rules=None):
    """Every 3 seconds; what is wrong at the end."""
    found = set()
    for second in range(0, seconds + 1, 3):
        found = monitor.look(printer, TAKEN, rules or Rules(), float(start + second))
    return found


def test_the_recorded_answers_mean_what_was_seen():
    assert from_escpos(b"\x12", b"\x12") == PrinterState(False, False, False)
    assert from_escpos(b"\x12", b"\x1e") == PrinterState(True, False, False)            # the roll was lifted
    assert from_escpos(b"\x36", b"\x72") == PrinterState(False, True, True)             # cover open, paper out
    assert not from_escpos(b"", b"").answered and not from_escpos(b"\xff", b"noise").answered


def test_low_paper_and_no_paper():
    monitor, printer = PrinterMonitor(), Printer()
    assert _look(monitor, printer, 0, 9) == set()
    printer.set(_100404=0x1E)
    assert _look(monitor, printer, 12, 3) == set()                  # two answers are not enough
    assert _look(monitor, printer, 18, 3) == {"PAPER_LOW"}
    assert monitor.look(printer, TAKEN, Rules(paper_low=False), 22.0) == set()
    printer.set(_100402=0x32, _100404=0x7E)
    assert _look(monitor, printer, 24, 3) == {"PAPER_OUT"}          # out says it all; low is not named too
    printer.set(_100402=0x12, _100404=0x12)
    assert _look(monitor, printer, 30, 9) == set()


def test_a_roll_that_is_moved_is_not_low():
    monitor, printer = PrinterMonitor(), Printer()
    for second, answer in enumerate([0x1E, 0x12, 0x1E, 0x12, 0x1E, 0x1E, 0x12]):
        printer.set(_100404=answer)
        assert monitor.look(printer, None, Rules(), second * 3.0) == set()


def test_changing_the_roll_makes_no_noise_but_a_cover_left_open_does():
    monitor, printer = PrinterMonitor(), Printer()
    printer.set(_100401=0x32, _100402=0x36, _100404=0x72)
    assert _look(monitor, printer, 0, 27) == set()
    assert _look(monitor, printer, 30, 0) == {"PRINTER_OPEN"}


def test_a_ticket_nobody_takes():
    monitor, printer = PrinterMonitor(), Printer()
    printer.set(_100401=0x12)
    assert _look(monitor, printer, 100, 18) == set()
    assert _look(monitor, printer, 121, 0) == {"TICKET_LEFT"}
    assert monitor.look(printer, TAKEN, Rules(ticket_left_seconds=0), 124.0) == set()   # switched off
    printer.set(_100401=0x92)
    assert _look(monitor, printer, 127, 0) == set()


def test_each_new_ticket_starts_the_time_again(monkeypatch):
    monitor, printer = PrinterMonitor(), Printer()
    printer.set(_100401=0x12)
    _look(monitor, printer, 100, 15)
    monkeypatch.setattr(printer_turn, "_last_print", 116.0)         # the next car; the change between two looks went unseen
    assert _look(monitor, printer, 118, 15) == set()
    assert _look(monitor, printer, 136, 0) == {"TICKET_LEFT"}


def test_nothing_is_asked_while_windows_sends_a_ticket_and_a_stuck_one_is_an_alert():
    monitor, printer = PrinterMonitor(), Printer()
    printer.jobs = 1
    assert _look(monitor, printer, 0, 18) == set()
    assert _look(monitor, printer, 21, 0) == {"PRINTER_STOPPED"}
    assert printer.asked == []
    printer.jobs = 0
    assert _look(monitor, printer, 24, 0) == set()


def test_an_unplugged_printer_is_an_alert_after_a_while():
    monitor, printer = PrinterMonitor(), Printer()
    printer.answers = {}
    assert _look(monitor, printer, 0, 18) == set()
    assert _look(monitor, printer, 21, 0) == {"PRINTER_STOPPED"}


def test_another_make_of_printer_needs_only_its_own_reader(monkeypatch):
    monkeypatch.setitem(printer_state.READERS, "esp32", lambda line: PrinterState(paper_low=False, paper_out=True, open=False))
    printer = Printer()
    printer.adapter = "esp32"
    assert _look(PrinterMonitor(), printer, 0, 3) == {"PAPER_OUT"}


def test_no_question_lands_inside_a_ticket(monkeypatch):
    """A question waits for its turn, and is dropped when the ticket takes longer."""
    asked = []
    line = PrinterLine("network", "")
    monkeypatch.setattr(settings, "printer_escpos_host", "127.0.0.1")
    monkeypatch.setattr(line, "_ask_network", lambda question: asked.append(question) or b"\x12")
    started, finish = threading.Event(), threading.Event()

    def ticket():
        with printer_turn.printing():
            started.set()
            finish.wait(5)
    work = threading.Thread(target=ticket)
    work.start()
    started.wait(5)
    assert line.ask("100404") == b"" and asked == []
    finish.set()
    work.join(5)
    assert line.ask("100404") == b"\x12" and len(asked) == 1
    monkeypatch.setattr(line, "waiting_jobs", lambda: 1)
    assert line.ask("100404") == b"" and len(asked) == 1


def test_sending_a_ticket_takes_the_turn():
    with socket.create_server(("127.0.0.1", 0)) as server:
        printers._send_tcp("127.0.0.1", server.getsockname()[1], b"ticket")
    assert printer_turn.last_print() > 0


def test_an_alert_lasts_until_its_source_drops_it_and_every_output_hears():
    heard = []

    def broken(_alerts):
        raise OSError("the lamp is unplugged")

    def lamp(alerts):
        heard.append(device_alerts.lamp(alerts))
    device_alerts.add_output(broken)
    device_alerts.add_output(lamp)
    try:
        device_alerts.report("ticket_printer", {"PAPER_LOW"})
        first = device_alerts.active()[0]
        device_alerts.report("ticket_printer", {"PAPER_LOW"})       # the same again: nobody is told twice
        assert device_alerts.active() == [first]
        device_alerts.report("booth_esp32", {"DRIVER_WAITING": "T000TST"})
        assert [alert.code for alert in device_alerts.active()] == ["DRIVER_WAITING", "PAPER_LOW"]
        assert device_alerts.describe()["buzzer"] is True
        device_alerts.report("booth_esp32", {})
        device_alerts.report("ticket_printer", {})
    finally:
        device_alerts.remove_output(broken)
        device_alerts.remove_output(lamp)
    assert heard == ["amber", "red", "amber", "green"]
    assert device_alerts.describe() == {"lamp": "green", "buzzer": False, "alerts": []}


def _run(monkeypatch, printer, **cfg):
    monkeypatch.setattr(printer_monitor, "PrinterLine", lambda *_a: printer)
    monkeypatch.setattr(printer_monitor, "_monitor", PrinterMonitor())
    monkeypatch.setattr("app.services.simulation.parking_settings", lambda _db: cfg)
    for second in range(0, 13, 3):
        printer_monitor.look_once(now=float(second))
    return [alert.code for alert in device_alerts.active() if alert.source == printer_monitor.PRINTER]


def test_a_printer_is_asked_only_after_it_answered_a_test_ticket(monkeypatch):
    printer = Printer()
    printer.set(_100402=0x32, _100404=0x72)
    assert _run(monkeypatch, printer) == [] and printer.asked == []     # an office printer would print the question
    with SessionLocal() as db:
        printer_monitor.remember_answers(db, printer, True)
    assert _run(monkeypatch, printer) == ["PAPER_OUT"]
    with SessionLocal() as db:
        printer_monitor.remember_answers(db, printer, False)
    assert _run(monkeypatch, printer) == []


def test_a_car_whose_ticket_failed_is_named_until_staff_lets_it_in():
    def car(plate, **more):
        return ParkingSession(**{"plate": plate, "status": "WAITING_RECEIPT", "lifecycle": RECEIPT_PRESENTED, "print_job_status": JOB_ASSISTANCE,
                                 "entry_time": utcnow(), "simulated": False, "public_token": f"alert-{plate}", **more})
    with SessionLocal() as db:
        waiting = car("T001ALR")
        others = [car("T002ALR", entry_time=utcnow() - timedelta(minutes=40)), car("T003ALR", closed_at=utcnow(), status="CLOSED"),
                  car("T004ALR", simulated=True)]
        db.add_all([waiting, *others])
        db.commit()
        try:
            assert "T001ALR" in printer_monitor.drivers_waiting(db)["DRIVER_WAITING"]
            assert not any(f"T00{n}ALR" in printer_monitor.drivers_waiting(db)["DRIVER_WAITING"] for n in (2, 3, 4))
            waiting.lifecycle = "ACTIVE"
            db.commit()
            assert "T001ALR" not in printer_monitor.drivers_waiting(db).get("DRIVER_WAITING", "")
        finally:
            for row in [waiting, *others]:
                db.delete(row)
            db.commit()


def _row(key, level="urgent", **more):
    return {"id": key, "level": level, "text": "The ticket printer is out of paper. Put in a new roll.", **more}


def test_the_buzzer_repeats_and_silence_holds_until_something_new():
    buzzer = Buzzer()
    out, low = _row("a"), _row("b", "notice")
    assert [buzzer.due([out], now) for now in (0, 3, 9, 10, 12)] == [True, False, False, True, False]
    buzzer.silence([out])
    assert not buzzer.due([out], 100)
    assert buzzer.due([out, _row("c")], 103)                        # something new
    assert not buzzer.due([], 104)
    assert buzzer.due([out], 105)                                   # it was over and came back
    assert [Buzzer().due([], 0), buzzer.due([low], 200), buzzer.due([low], 260), buzzer.due([low], 1100)] == [False, True, False, True]


def test_the_banner_and_the_sound_file():
    assert banner([]) == ("", "") and rows(None) == [] and rows({"alerts": [{"id": 1}]}) == []
    text, colour = banner([_row("a", detail="T000TST"), _row("b", "notice")])
    assert "T000TST" in text and colour == "#B42318" and banner([_row("b", "notice")])[1] == "#B54708"
    with wave.open(str(BUZZER)) as sound:
        assert 0.5 < sound.getnframes() / sound.getframerate() < 2
