"""One definition of every number: the Dashboard, the reports and their CSV agree, and test data never counts."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.db import Base
from app.models import (AccessDecision, GateCommandRecord, KioskDevice, ManualOpenEvent, ParkingSession, PaymentIntent, PaymentTransaction, Site,
                        User)
from app.services import backup_check, database_dump, figures
from app.services.dashboard_summary import dashboard_summary, period_bounds
from app.services.reports_desk import report_by_id, report_summary, table_csv
from app.services.site_policy import save_site_policy, site_policy

ZONE = "Africa/Dar_es_Salaam"
NOW = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)      # 13:30 at the site
MIDNIGHT = datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc)


def at(hour: float) -> datetime:
    return MIDNIGHT + timedelta(hours=hour)


def visit(db, n, entered, left=None, status="CLOSED", **more):
    row = ParkingSession(plate=f"TEST{n:03d}", entry_time=entered, exit_time=left, status=status, public_token=f"tok{n}",
                         human_reference=f"R{n}", entry_event_id=f"e{n}", exit_event_id=f"x{n}" if left else "", **more)
    db.add(row)
    db.flush()
    return row


def paid(db, n, when, amount, method="KIOSK_CASH", **more):
    db.add(PaymentTransaction(amount=amount, method=method, status="SUCCEEDED", confirmed_at=when,
                              provider_transaction_id=f"p{n}", idempotency_key=f"k{n}", **more))


def fill(db):
    save_site_policy(db, {"timezone": ZONE, "currency": "TZS"})
    if db.get(Site, 1) is None:
        db.add(Site(id=1, name="Site", currency="TZS"))
    asha = User(username="asha", password_hash="x")
    kiosk_user = User(username="kiosk-account", password_hash="x")
    db.add_all([asha, kiosk_user])
    db.flush()
    db.add(KioskDevice(device_id="K-1", site_id=1, name="Kiosk by the exit", user_id=kiosk_user.id))

    visit(db, 1, at(-2), at(8), amount_due=2000, amount_paid=2000)                     # came yesterday, left at 8
    visit(db, 2, at(8), at(9), amount_due=0, amount_paid=0)                            # free
    visit(db, 3, at(8), at(10), amount_due=1000, amount_paid=400)                      # left owing 600
    visit(db, 4, at(9), at(12), amount_due=3000, amount_paid=0, closed_by_supervisor=True)
    visit(db, 5, at(9), at(10), parker_kind="SUBSCRIBER")
    visit(db, 6, at(11), status="ACTIVE")                                              # inside, no fee yet
    visit(db, 7, at(11), status="PAID", amount_due=1000, amount_paid=1000)             # inside and paid
    visit(db, 8, at(12), status="PAID", amount_due=2000, amount_paid=1000)             # inside, stayed on after paying
    visit(db, 9, at(12), status="ACTIVE", parker_kind="SUBSCRIBER")
    visit(db, 10, at(10), status="CLOSED")                                             # closed, exit never recorded
    visit(db, 11, at(10), status="CLOSED", lifecycle="ENTRY_CANCELLED")                # turned away
    visit(db, 12, at(10), at(11), simulated=True)
    visit(db, 13, at(10), status="ACTIVE", simulated=True)

    paid(db, 1, at(8), 2000, operator_id=asha.id)
    paid(db, 2, at(9), "400.50", "MOBILE_MONEY", provider_id="clickpesa", reversed_at=at(11))
    paid(db, 3, at(9.2), 1000, provider_id="kiosk_cash", operator_id=kiosk_user.id, extra={"device_id": "K-1", "note_value": 2000})
    paid(db, 4, at(9.4), 50000, "DESK_BANK", provider_id="desk", operator_id=asha.id, extra={"kind": "SUBSCRIPTION"})
    paid(db, 5, at(10), 700, "MOBILE_SIMULATED", provider_id="simulated", is_test=True)
    paid(db, 6, at(24), 9999)                                                          # tomorrow
    paid(db, 7, MIDNIGHT, 100, "SOMETHING_NEW")                                        # the first moment counts
    for n, (status, provider) in enumerate((("FAILED", "clickpesa"), ("EXPIRED", "clickpesa"), ("MISMATCH", "clickpesa"),
                                            ("PENDING", "clickpesa"), ("FAILED", "kiosk_cash"), ("FAILED", "simulated"))):
        db.add(PaymentIntent(status=status, provider_id=provider, idempotency_key=f"i{n}", created_at=at(9)))
    db.add(ManualOpenEvent(source="desk", created_at=at(9)))
    db.add(AccessDecision(plate="TEST001", outcome="EXIT", barrier_opened=True, automatic=True, latency_ms=200, created_at=at(8)))
    db.add(GateCommandRecord(command_uuid="c1", ok=True, state="ACCEPTED", created_at=at(8)))
    db.commit()


@pytest.fixture(scope="module")
def sqlite_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        fill(session)
        yield session


@pytest.fixture(scope="module")
def postgres_db():
    if not all(database_dump.find_tool(name) for name in ("initdb", "pg_ctl")):
        pytest.skip("no PostgreSQL programs on this computer")
    from app.migrations.runner import upgrade_to_head
    with backup_check.scratch_server() as url:
        engine = create_engine(url, poolclass=NullPool)
        upgrade_to_head(engine)
        with Session(engine, expire_on_commit=False) as session:
            fill(session)
            yield session
        engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def db(request):
    return request.getfixturevalue(f"{'sqlite' if request.param == 'sqlite' else 'postgres'}_db")


DAY = (MIDNIGHT, MIDNIGHT + timedelta(days=1))


def test_money_counts_once_and_every_split_adds_up(db):
    takings = figures.takings(db, *DAY)
    assert (takings.total.count, takings.total.amount) == (5, Decimal("53500.50"))
    assert figures.collected(db, *DAY) == takings.total
    assert {name: part.amount for name, part in takings.by_method().items()} == {
        "Bank": Decimal("50000.00"), "Cash": Decimal("3000.00"), "Mobile money": Decimal("400.50"), "Other": Decimal("100.00")}
    assert {name: part.amount for name, part in takings.by_taker().items()} == {
        "asha": Decimal("52000.00"), "Kiosk by the exit": Decimal("1000.00"), figures.NO_OPERATOR: Decimal("500.50")}
    assert takings.by_kind()["SUBSCRIPTION"].amount == Decimal("50000.00")
    for split in (takings.by_method(), takings.by_taker(), takings.by_kind(), takings.by(lambda row: row.slot)):
        assert sum(part.amount for part in split.values()) == takings.total.amount
    assert figures.reversed_payments(db, *DAY).amount == Decimal("400.50")
    assert figures.failed_payments(db, *DAY) == 3


def test_visits(db):
    assert figures.entries(db, *DAY) == 9                      # not the one turned away, nor the test visits
    left = figures.exits(db, *DAY)
    assert (left.count, left.by_supervisor, left.free, left.unpaid) == (5, 1, 1, 2)
    assert left.unpaid_amount == Decimal("3600.00")
    assert left.average_stay == (10 + 1 + 2 + 1) * 3600 // 4   # without the one a supervisor closed
    inside = figures.inside_now(db)
    assert (inside.count, inside.casual, inside.unpaid) == (4, 3, 2)
    assert figures.manual_opens(db, *DAY) == 1


def test_traffic_by_hour(db):
    hours = figures.traffic(db, figures.edges(MIDNIGHT, timedelta(hours=1), 24))
    assert hours.entries[8:13] == [2, 2, 1, 2, 2] and sum(hours.entries) == 9
    assert hours.exits[8:13] == [1, 1, 2, 0, 1] and sum(hours.exits) == 5
    assert hours.inside[7:13] == [1, 2, 3, 1, 3, 4]
    assert hours.kinds == {"CASUAL": 7, "SUBSCRIBER": 2}


def test_the_dashboard_and_the_reports_say_the_same(db):
    dashboard = dashboard_summary(db, "today", now=NOW)
    report = report_summary(db, MIDNIGHT, MIDNIGHT + timedelta(days=1) - timedelta(microseconds=1))
    shown = dashboard["figures"]
    assert shown["revenue"]["value"] == report["collected"] == 53500.5
    assert shown["revenue"]["label"] == report["collected_label"]
    assert shown["entries"]["value"] == report["entries"] and shown["exits"]["value"] == report["exits"]
    assert shown["inside_now"] == report["still_inside"] and shown["unpaid_inside"] == report["unpaid_casual"]
    assert shown["average_stay"]["value"] == report["average_stay_seconds"]
    assert [(m["method"], m["amount"]) for m in dashboard["money"]["methods"]] == [(m["method"], m["amount"]) for m in report["by_method"]]
    assert dashboard["money"]["failed"] == 3 and sum(dashboard["money"]["revenue"]) == report["collected"]
    assert dashboard["health"]["decision_ms"][8] == 200 and dashboard["health"]["gate_commands"]["worked"] == 1

    rows = list(csv.DictReader(io.StringIO(table_csv(report_by_id(report, "payments")))))
    assert sum(Decimal(row["Amount"]) for row in rows) == Decimal("53500.5") and len(rows) == report["payments_total"]
    for sheet in ("daily", "operators"):
        rows = csv.DictReader(io.StringIO(table_csv(report_by_id(report, sheet))))
        assert sum(Decimal(row["Amount"]) for row in rows) == Decimal("53500.5")


def test_a_shortened_list_says_so_and_keeps_the_whole_total(sqlite_db):
    report = report_summary(sqlite_db, MIDNIGHT, MIDNIGHT + timedelta(hours=23), payments_limit=2)
    sheet = report_by_id(report, "payments")
    assert len(sheet["rows"]) == 2 and report["collected"] == 53500.5
    assert "newest 2 of 5" in sheet["note"] and "newest 2 of 5" in table_csv(sheet)


def test_the_overview_route_uses_the_same_figures(sqlite_db, monkeypatch):
    from app import api_main
    from app.services.cache import dashboard_cache

    now = datetime.now(timezone.utc)
    bounds = period_bounds("today", now, site_policy(sqlite_db))
    paid(sqlite_db, 90, now, 1234)
    visit(sqlite_db, 90, now, status="ACTIVE")
    sqlite_db.flush()
    dashboard_cache.clear()
    try:
        body = api_main.dashboard_stats(sqlite_db, None)
        assert body["revenue_today"] == float(figures.collected(sqlite_db, bounds["start"], bounds["end"]).amount) == 1234
        assert body["entries_today"] == 1 and body["vehicles_inside"] == 5
        assert body["unpaid_active"] == 3 and body["subscribers_inside"] == 1
        shown = dashboard_summary(sqlite_db, "today")["figures"]
        assert shown["revenue"]["value"] == 1234 and shown["unpaid_inside"] == body["unpaid_active"]
    finally:
        sqlite_db.rollback()
        dashboard_cache.clear()


def test_a_day_with_a_clock_change_keeps_its_own_days():
    """Paris, 25 October 2026: 25 hours long. Its last hour belongs to it, and not to the 26th."""
    from zoneinfo import ZoneInfo

    marks = figures.edges(datetime(2026, 10, 24, tzinfo=ZoneInfo("Europe/Paris")), timedelta(days=1), 3)
    find = figures.bucket_of(marks)
    slot = lambda *when: int(datetime(*when, tzinfo=timezone.utc).timestamp()) // figures.SLOT_SECONDS
    assert find(slot(2026, 10, 24, 22)) == 1 and find(slot(2026, 10, 25, 22, 45)) == 1
    assert find(slot(2026, 10, 25, 23)) == 2 and find(slot(2026, 10, 26, 23)) is None
    assert find(slot(2026, 10, 23, 21, 45)) is None


def test_test_payments_are_marked_when_they_are_written(sqlite_db):
    from app.infrastructure.payments.ledger import record_succeeded_payment

    real = visit(sqlite_db, 70, at(-90), status="ACTIVE", amount_due=100)
    trial = visit(sqlite_db, 71, at(-90), status="ACTIVE", amount_due=100, simulated=True)
    marks = [record_succeeded_payment(sqlite_db, row, amount=100, **more)["transaction"].is_test for row, more in (
        (real, {}), (real, {"provider_id": "simulated"}), (real, {"provider_id": "clickpesa", "test": True}), (trial, {}))]
    assert marks == [False, True, True, True]
    for row in (real, trial):
        assert row.status == "PAID"                      # a test payment still opens the gate
        row.status, row.lifecycle, row.exit_time = "CLOSED", "ENTRY_CANCELLED", None
    sqlite_db.commit()


def test_the_migration_marks_what_is_already_there(tmp_path):
    from alembic import command

    from app.migrations.runner import alembic_config, upgrade_to_head

    engine = create_engine(f"sqlite:///{tmp_path / 'site.db'}", poolclass=NullPool)
    upgrade_to_head(engine)
    names = lambda: {index["name"] for table in ("parking_sessions", "payment_transactions", "access_decisions") for index in inspect(engine).get_indexes(table)}
    new = {"ix_payment_transactions_confirmed_at", "ix_payment_transactions_reversed_at",
           "ix_parking_sessions_entry_time", "ix_parking_sessions_exit_time", "ix_access_decisions_created_at"}
    assert new <= names()
    with Session(engine) as db:
        closed, trial, normal = (visit(db, n, at(1), at(2), simulated=n == 2) for n in (1, 2, 3))
        db.add(AccessDecision(session_id=closed.id, plate="TEST001", outcome="SUPERVISED_CLOSE"))
        back = PaymentIntent(status="SUCCEEDED", provider_id="clickpesa", idempotency_key="i",
                             extra={"reversal_reported_at": "2026-12-14T05:00:00+00:00"})
        db.add(back)
        db.flush()
        paid(db, 1, at(2), 1, provider_id="simulated")
        paid(db, 2, at(2), 1, session_id=trial.id)
        paid(db, 3, at(2), 1, session_id=normal.id, provider_id="clickpesa", intent_id=back.id)
        db.commit()
    config = alembic_config(engine)
    command.downgrade(config, "0028_capture_photo_lookup")
    assert not new & names()
    assert "is_test" not in {column["name"] for column in inspect(engine).get_columns("payment_transactions")}
    upgrade_to_head(engine)
    assert new <= names()
    with Session(engine) as db:
        rows = {row.idempotency_key: row for row in db.query(PaymentTransaction)}
        assert [rows[key].is_test for key in ("k1", "k2", "k3")] == [True, True, False]
        assert rows["k3"].reversed_at == datetime(2026, 12, 14, 5, tzinfo=timezone.utc) and rows["k1"].reversed_at is None
        assert {row.plate: row.closed_by_supervisor for row in db.query(ParkingSession)} == {
            "TEST001": True, "TEST002": False, "TEST003": False}
    engine.dispose()
