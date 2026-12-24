"""The database goes away in the middle of a lane decision.

Every statement and every commit of a paid exit (and of an entry) is made to
fail once, in turn: as a short blip, and as an outage that lasts until the car
is read again. Whatever the moment:

* the barrier is only told to open when the decision is already saved, checked
  over a second connection that sees nothing but committed data;
* one authorization moves the barrier once;
* the payment stays, and a paid car whose barrier did not open gets out on a
  later read, without paying again.

The lane code is the real one; only the relay is a stand-in.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.application import exit_lane
from app.application.exit_lane import ExitLaneController
from app.db import Base
from app.domain.parking_engine import CLOSED, LanePolicy
from app.infrastructure.payments.ledger import record_succeeded_payment
from app.models import Camera, Gate, Lane, Site, Tariff
from app.services import lane_stay, parking_sessions
from app.services.gates import GateCommandResult
from app.services.parking_sessions import complete_casual_entry, start_entry

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
PLATE = "T000TEST"
RULES = {"currency": "TZS", "day_start": "00:00:00", "day_end": "23:59:59", "free_day_seconds": 600, "free_night_seconds": 600,
         "day_block_seconds": 2700, "night_block_seconds": 2700, "day_block_fee": 1000, "night_block_fee": 1000,
         "daily_wrap_fee": 34000, "over_1000_subtract": 1000}


class Link:
    """The connection to the database: counts what is sent, and breaks when told to."""

    def __init__(self, engine):
        self.sent, self.fail_at, self.lasting, self.down = 0, None, False, False
        event.listen(engine, "before_cursor_execute", lambda *_a: self._send())
        event.listen(engine, "commit", lambda _c: self._send())

    def _send(self):
        self.sent += 1
        if self.down or self.sent == self.fail_at:
            self.down = self.lasting
            raise OperationalError("", {}, sqlite3.OperationalError("server closed the connection unexpectedly"))

    def restore(self):
        self.fail_at, self.down = None, False


class Relay:
    def __init__(self, file, answers=()):
        self.file, self.answers, self.moved, self.asked = file, list(answers), 0, []

    async def open(self, gate, _cameras, _reason, **kwargs):
        side = kwargs["side"]
        column = "exit_open_command_uuid" if side == "EXIT" else "open_command_uuid"
        with sqlite3.connect(self.file) as other:       # sees only what is committed
            commands = other.execute("SELECT command_uuid FROM gate_commands WHERE state = 'REQUESTED' AND side = ?", (side,)).fetchall()
            claimed = other.execute(f"SELECT {column} FROM parking_sessions WHERE plate = ?", (PLATE,)).fetchone()[0]
            decided = other.execute("SELECT count(*) FROM access_decisions WHERE outcome = ?", (f"{side}_AUTHORIZED",)).fetchone()[0]
        self.asked.append(bool(claimed) and (claimed,) in commands and decided >= 1)
        ok = self.answers.pop(0) if self.answers else True
        self.moved += ok
        return GateCommandResult(ok=ok, simulated=False, message="OPEN" if ok else "relay offline", timestamp="t")


def _site(file):
    """A small site with one car inside that has paid. Made once and copied: each step starts from the same file."""
    engine = create_engine(f"sqlite:///{file.as_posix()}")
    event.listen(engine, "connect", lambda raw, _r: raw.execute("PRAGMA synchronous=OFF"))
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as db:
        db.add(Site(id=1, name="Site", currency="TZS"))
        db.add_all([Gate(id=1, name="In", site_id=1, mode="PRODUCTION"), Gate(id=2, name="Out", site_id=1, mode="PRODUCTION")])
        db.flush()
        db.add_all([Lane(id=10, gate_id=1, name="In", direction="ENTRY"), Lane(id=20, gate_id=2, name="Out", direction="EXIT"),
                    Camera(id=100, name="In", ip_address="192.0.2.1", site_id=1, gate_id=1, lane_id=10, lane_direction="ENTRY"),
                    Camera(id=200, name="Out", ip_address="192.0.2.2", site_id=1, gate_id=2, lane_id=20, lane_direction="EXIT"),
                    Tariff(site_id=1, name="Car1", car_type="Car1", currency="TZS", rules=RULES, active=True)])
        db.commit()
        engine.dispose()
        shutil.copyfile(file, file.with_name("empty.db"))
        row, _ = start_entry(db, plate=PLATE, event_id="in", site_id=1, gate_id=1, lane_id=10, camera_id=100, policy=LanePolicy())
        row.entry_time = NOW - timedelta(minutes=60)
        db.commit()
        row = complete_casual_entry(db, row, policy=LanePolicy())
        row.amount_due = 2000
        db.commit()
        record_succeeded_payment(db, row, amount=2000, method="KIOSK_CASH", provider_id="kiosk_manual", idempotency_key="cash")
    engine.dispose()


@pytest.fixture(scope="module")
def sites(tmp_path_factory):
    folder = tmp_path_factory.mktemp("sites")
    _site(folder / "paid.db")
    return folder


@pytest.fixture()
def lane(sites, tmp_path, monkeypatch):
    from app.services import simulation

    made = []
    monkeypatch.setattr(parking_sessions, "EXIT_ABANDONED_AFTER_SECONDS", 0)      # the next read comes later than in a test

    def new(kind="paid", answers=()):
        if made:
            made[-1].engine.dispose()
        lane_stay.reset()
        exit_lane.NOT_OPENED.clear()
        file = tmp_path / f"{len(made)}.db"
        shutil.copyfile(sites / f"{kind}.db", file)
        made.append(OneLane(file, answers))
        monkeypatch.setitem(simulation._pulse_gate.__globals__, "controller", lambda: made[-1].relay)
        return made[-1]

    yield new
    made[-1].engine.dispose()


class OneLane:
    def __init__(self, file, answers=()):
        self.file = file
        self.engine = create_engine(f"sqlite:///{file.as_posix()}", connect_args={"check_same_thread": False})
        event.listen(self.engine, "connect", lambda raw, _r: raw.execute("PRAGMA synchronous=OFF"))
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        self.relay = Relay(file, answers)
        self.link = Link(self.engine)

    def read(self, event_id, minutes=1):
        async def go():
            with self.Session() as db:
                return await ExitLaneController().submit_plate(
                    db, plate=PLATE, event_id=event_id, site_id=1, gate=db.get(Gate, 2), camera=db.get(Camera, 200), lane_id=20,
                    at=NOW + timedelta(minutes=minutes))

        try:
            return asyncio.run(go())
        except OperationalError:
            return {"reason": "database away", "barrier_opened": False}

    def visit(self):
        with sqlite3.connect(self.file) as db:
            lifecycle, claim = db.execute("SELECT lifecycle, exit_open_command_uuid FROM parking_sessions").fetchone()
            paid = db.execute("SELECT sum(amount) FROM payment_transactions WHERE status = 'SUCCEEDED'").fetchone()[0]
        return lifecycle, claim, float(paid or 0)


@pytest.mark.parametrize("lasting", [False, True], ids=["blip", "outage"])
def test_a_paid_exit_survives_a_break_at_any_moment(lane, lasting):
    whole = lane()
    assert whole.read("plain")["barrier_opened"] and whole.visit()[0] == CLOSED
    steps, unrecorded = whole.link.sent, 0
    assert steps > 15
    for step in range(1, steps + 1):
        this = lane()
        this.link.fail_at, this.link.lasting = step, lasting
        this.read("first")
        this.link.restore()
        for again in range(3):
            this.read(f"again-{again}", minutes=2)
        lifecycle, claim, paid = this.visit()
        assert this.relay.asked == [True], f"step {step}: {this.relay.asked}"      # saved first, and moved once
        assert paid == 2000, f"step {step}"
        if lifecycle != CLOSED:
            # The barrier opened but that could not be written down: the claim stays, so nothing opens it again,
            # and the sweeper shows the unanswered command to an operator.
            assert claim, f"step {step}"
            unrecorded += 1
    assert unrecorded < steps / 2


@pytest.mark.parametrize("lasting", [False, True], ids=["blip", "outage"])
def test_a_paid_car_whose_barrier_did_not_answer_still_gets_out(lane, lasting):
    """The relay is offline and the database goes away: the next read must be able to open."""
    whole = lane(answers=[False])
    assert whole.read("first")["reason"] == "gate_unavailable"
    for step in range(1, whole.link.sent + 1):
        this = lane(answers=[False])
        this.link.fail_at, this.link.lasting = step, lasting
        this.read("first")
        this.link.restore()
        for again in range(3):
            this.read(f"again-{again}", minutes=2)
        lifecycle, _claim, paid = this.visit()
        assert all(this.relay.asked) and this.relay.moved == 1, f"step {step}: moved {this.relay.moved}"
        assert (lifecycle, paid) == (CLOSED, 2000), f"step {step}"


def test_an_attempt_that_is_still_running_is_left_alone(lane, monkeypatch):
    """Two lanes read the same car: the second does not take over a decision made this very moment."""
    monkeypatch.setattr(parking_sessions, "EXIT_ABANDONED_AFTER_SECONDS", 5.0)
    this = lane()
    with sqlite3.connect(this.file) as db:
        db.execute("UPDATE parking_sessions SET lifecycle = 'SESSION_RESOLVED', exit_event_id = 'other lane', updated_at = ?",
                   (datetime.now(timezone.utc).replace(tzinfo=None).isoformat(" "),))
    assert not this.read("mine")["barrier_opened"] and this.relay.asked == []
    with sqlite3.connect(this.file) as db:
        db.execute("UPDATE parking_sessions SET updated_at = '2026-10-01 11:00:00.000000'")
    assert this.read("later")["barrier_opened"] and this.relay.asked == [True]


def test_an_entry_never_opens_on_an_unsaved_decision(lane):
    from app.application.entry_lane import EntryLaneController
    from app.domain.recognition import CONF_HIGH, NormalizedRecognitionEvent

    def read(this, event_id):
        seen = NormalizedRecognitionEvent(
            event_id=event_id, site_id=1, camera_id=100, lane_id=10, occurred_at=NOW.isoformat(), provider="TEST", plate_raw=PLATE,
            plate_normalized=PLATE, confidence=0.99, bbox=None, vehicle_detected=True, image_ref=None, plate_crop_ref=None,
            confidence_class=CONF_HIGH, accepted=True, mode="TEST", presence=True)

        async def go():
            with this.Session() as db:
                return await EntryLaneController().submit(
                    db, seen, gate=db.get(Gate, 1), camera=db.get(Camera, 100), policy=LanePolicy(receipt_required_before_open=False),
                    occupied=True, simulated=False, source="camera")
        try:
            return asyncio.run(go())
        except OperationalError:
            return {}

    whole = lane("empty")
    read(whole, "one")
    assert whole.relay.asked == [True]
    for step in range(1, whole.link.sent + 1):
        this = lane("empty")
        this.link.fail_at, this.link.lasting = step, True
        read(this, "one")
        this.link.restore()
        for again in range(2):
            read(this, f"again-{again}")
        assert this.relay.asked in ([], [True]), f"step {step}: {this.relay.asked}"
        with sqlite3.connect(this.file) as db:
            assert db.execute("SELECT count(*) FROM parking_sessions").fetchone()[0] <= 1, f"step {step}"


def test_a_button_press_is_written_down_before_the_barrier_moves(lane):
    from app.services.simulation import _pulse_gate

    this = lane()

    async def press():
        with this.Session() as db:
            gate, camera = db.get(Gate, 2), db.get(Camera, 200)
            this.link.down = True
            await _pulse_gate(db, gate, [camera], reason="operator", side="EXIT", led_text="", automatic=False)

    with pytest.raises(OperationalError):
        asyncio.run(press())
    assert this.relay.asked == []
