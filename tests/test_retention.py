"""Old lane records go, with their photos; whatever somebody may still have to look into stays."""

from __future__ import annotations

import os
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    AccessDecision, ExitConfirmation, GateCommandRecord, ManualOpenEvent, ParkingSession, PaymentIntent, PaymentTransaction,
    Receipt, Site, VehicleCapture,
)
from app.services import retention
from app.services.captures import prune_unreferenced_media

NOW = datetime.now(timezone.utc)
OLD = NOW - timedelta(days=200)


@pytest.fixture()
def make():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    factory.engine = engine
    with factory() as db:
        db.add(Site(id=1, name="Test"))
        db.commit()
    yield factory
    engine.dispose()


def visit(db: Session, plate: str, *, when=OLD, status="CLOSED", due=1000, paid=1000) -> ParkingSession:
    """A visit with everything a lane writes for it."""
    ended = when + timedelta(hours=2) if status == "CLOSED" else None
    row = ParkingSession(plate=plate, status=status, entry_time=when, exit_time=ended, closed_at=ended, amount_due=due, amount_paid=paid,
                         visit_id=f"v-{plate}")
    db.add(row)
    db.flush()
    db.add_all([
        VehicleCapture(camera_id=1, plate=plate, visit_id=f"v-{plate}", event_id=f"e-{plate}", snapshot_path=f"snapshots/{plate}.jpg", created_at=when),
        AccessDecision(session_id=row.id, plate=plate, outcome="ALLOW", created_at=when),
        GateCommandRecord(session_id=row.id, command_uuid=f"c-{plate}", state="ACCEPTED", automatic=True, created_at=when),
        Receipt(session_id=row.id, plate=plate, created_at=when),
        PaymentTransaction(session_id=row.id, amount=paid, status="SUCCEEDED", idempotency_key=plate, provider_transaction_id=plate, created_at=when),
    ])
    db.flush()
    return row


def left(make, model):
    with make() as db:
        return set(db.scalars(select(model.plate)))


def prune(make, **more):
    return retention.prune_records(make, now=NOW, pause=0, **{"days": 180, **more})


def test_old_records_go_and_money_stays(make):
    with make() as db:
        visit(db, "T001OLD")
        visit(db, "T002NEW", when=NOW - timedelta(days=170))
        db.commit()
    assert prune(make) == {"days": 180, "access_decisions": 1, "gate_commands": 1, "vehicle_captures": 1}
    assert left(make, VehicleCapture) == left(make, AccessDecision) == {"T002NEW"}
    assert left(make, ParkingSession) == left(make, Receipt) == {"T001OLD", "T002NEW"}
    with make() as db:
        assert db.scalar(select(func.count(PaymentTransaction.id))) == 2


def test_what_may_still_be_asked_about_is_kept(make):
    with make() as db:
        visit(db, "T010GONE")
        visit(db, "T011OPEN", status="ACTIVE", due=0, paid=0)
        visit(db, "T012OWES", paid=400)
        for number, state in enumerate(("PENDING", "MISMATCH", "BLOCKED", "RECOVERY_REQUIRED")):
            row = visit(db, f"T02{number}PAY")
            db.add(PaymentIntent(session_id=row.id, amount=1, status=state, idempotency_key=state))
        settled = visit(db, "T030DONE")
        db.add(PaymentIntent(session_id=settled.id, amount=1, status="SUCCEEDED", idempotency_key="done"))
        by_hand = visit(db, "T040HAND")
        db.add(ManualOpenEvent(source="OPERATOR_GATE", session_id=by_hand.id, plate="T040HAND", created_at=OLD))
        doubt = visit(db, "T050EXIT")
        db.add(ExitConfirmation(session_id=doubt.id, action="MANUAL_EXIT_UNCERTAIN", created_at=OLD))
        db.commit()
    prune(make)
    kept = {"T011OPEN", "T012OWES", "T020PAY", "T021PAY", "T022PAY", "T023PAY", "T040HAND", "T050EXIT"}
    assert left(make, VehicleCapture) == kept
    assert left(make, AccessDecision) == kept
    with make() as db:
        assert db.scalar(select(func.count(GateCommandRecord.id))) == len(kept)


def test_reads_around_a_manual_opening_or_an_unpaid_visit(make):
    def read(name, when, **more):
        return VehicleCapture(camera_id=2, plate="T100SAME", event_id=name, created_at=when, **more)

    with make() as db:
        row = visit(db, "T100SAME", paid=0)
        photo = read("other-car", OLD - timedelta(days=9))
        db.add_all([read("before", OLD - timedelta(days=5)), read("exit", OLD + timedelta(hours=2)), read("after", OLD + timedelta(days=5)), photo,
                    VehicleCapture(camera_id=2, plate="", event_id="unread", created_at=OLD),
                    VehicleCapture(camera_id=2, plate="", event_id="unread-by-hand", created_at=OLD)])
        db.flush()
        unread = db.scalar(select(VehicleCapture.id).where(VehicleCapture.event_id == "unread-by-hand"))
        db.add(ManualOpenEvent(source="UNCOMMANDED", capture_id=unread, created_at=OLD))
        assert row.id
        db.commit()
    prune(make)
    with make() as db:
        assert set(db.scalars(select(VehicleCapture.event_id))) == {"e-T100SAME", "exit", "unread-by-hand"}


def test_manual_and_unanswered_commands_stay(make):
    with make() as db:
        db.add_all([GateCommandRecord(command_uuid="hand", automatic=False, state="ACCEPTED", created_at=OLD),
                    GateCommandRecord(command_uuid="waiting", automatic=True, state="REQUESTED", created_at=OLD),
                    GateCommandRecord(command_uuid="gone", automatic=True, state="FAILED", created_at=OLD)])
        db.commit()
    prune(make)
    with make() as db:
        assert set(db.scalars(select(GateCommandRecord.command_uuid))) == {"hand", "waiting"}


def test_small_batches_that_get_past_what_is_kept(make, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 3)
    with make() as db:
        for number in range(7):
            visit(db, f"T2{number:02d}KEEP", paid=0)
        for number in range(8):
            visit(db, f"T3{number:02d}GONE")
        visit(db, "T400NEW", when=NOW)
        db.commit()
    asked = []
    event.listen(make.engine, "before_cursor_execute", lambda _c, _cur, sql, *_a: asked.append(sql))
    assert prune(make, max_rows=3)["vehicle_captures"] <= 5        # bounded; the next run goes on
    assert sum(sql.startswith("DELETE") for sql in asked) <= 6
    prune(make)
    assert len(left(make, VehicleCapture)) == 8


def test_never_less_than_thirty_days(make):
    with make() as db:
        visit(db, "T001OLD", when=NOW - timedelta(days=20))
        db.commit()
    assert prune(make, days=1)["vehicle_captures"] == 0


def test_photos_are_looked_up_by_file_not_by_table(make, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.Settings.media_dir", property(lambda _self: tmp_path))
    old = time.time() - 40 * 86400
    for folder, name, age in (("snapshots", "used.jpg", old), ("snapshots", "loose.jpg", old), ("snapshots", "fresh.jpg", None),
                              ("snapshots", "live-1.jpg", old), ("crops", "used.jpg", old), ("crops", "loose.jpg", old), ("manual", "hand.jpg", old)):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / name).write_bytes(b"x")
        if age:
            os.utime(tmp_path / folder / name, (age, age))
    with make() as db:
        db.add(VehicleCapture(camera_id=1, plate="T001", snapshot_path="snapshots\\used.jpg", crop_path="crops/used.jpg"))
        db.commit()
        asked = []
        event.listen(make.engine, "before_cursor_execute", lambda _c, _cur, sql, *_a: asked.append(sql))
        assert prune_unreferenced_media(db, retention_days=14, batch=2)["removed"] == 2
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.jpg")) == [
        "crops/used.jpg", "manual/hand.jpg", "snapshots/fresh.jpg", "snapshots/live-1.jpg", "snapshots/used.jpg"]
    assert asked and all(" IN (" in sql for sql in asked)
    with make() as db:
        plan = " ".join(str(row) for row in db.connection().exec_driver_sql(
            "EXPLAIN QUERY PLAN SELECT snapshot_path FROM vehicle_captures WHERE snapshot_path IN ('a', 'b')"))
    assert "ix_vehicle_captures_snapshot_path" in plan


@pytest.mark.parametrize("free, level", [(50, "ok"), (20, "ok"), (19, "low"), (10, "low"), (9, "critical")])
def test_disk_alarm(tmp_path, monkeypatch, free, level):
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda _p: Usage(1000 * 1024**3, 0, free * 10 * 1024**3))
    state = retention.disk_state([tmp_path / "not" / "there yet"])
    assert state["level"] == level and state["percent"] == free
    assert bool(state["text"]) is (level != "ok")
    monkeypatch.setattr("shutil.disk_usage", lambda _p: Usage(3 * 1024**3, 0, 1024**3))
    assert retention.disk_state([tmp_path])["level"] == "critical"      # a third free, but only 1 GB


def test_the_fullest_disk_is_the_one_shown(tmp_path, monkeypatch):
    Usage = namedtuple("Usage", "total used free")
    places = {"C:": 60, "D:": 8, "E:": 30}

    class Place:
        def __init__(self, drive):
            self.drive = drive

        exists = staticmethod(lambda: True)

        def absolute(self):
            return self

    monkeypatch.setattr("shutil.disk_usage", lambda p: Usage(1000 * 1024**3, 0, places[p.drive] * 10 * 1024**3))
    assert retention.disk_state([Place(d) for d in places])["drive"] == "D:"
