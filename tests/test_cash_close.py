"""The daily close: every payment is in one close, two people for one approval, and an approved close never changes."""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.db import Base, get_db
from app.models import CashClose, CashClosePayment, KioskDevice, PaymentTransaction, Role, Site, User, UserRole
from app.services import backup_check, cash_close, database_dump, figures, manager_view
from app.services.site_policy import save_site_policy

NOW = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)      # 13:30 at the site
HOUR = timedelta(hours=1)


def start(engine):
    """A site with a cashier, two supervisors, an administrator and a kiosk."""
    from app.api_main import ensure_roles

    with Session(engine) as db:
        ensure_roles(db)
        save_site_policy(db, {"timezone": "Africa/Dar_es_Salaam", "currency": "TZS"})
        if db.get(Site, 1) is None:
            db.add(Site(id=1, name="Site", currency="TZS"))
        for name, role in (("asha", "Operator"), ("juma", "Operator"), ("super", "Supervisor"), ("second", "Supervisor"), ("boss", "Admin"),
                           ("kiosk-account", "Kiosk Cash Device"), ("mgr", "Manager")):
            user = User(username=name, password_hash="x")
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role_id=db.scalar(select(Role.id).where(Role.name == role))))
        db.add(KioskDevice(device_id="K-1", site_id=1, name="Kiosk by the exit", user_id=db.scalar(select(User.id).where(User.username == "kiosk-account"))))
        db.commit()


def empty(engine):
    """Closes cannot be deleted, so a test that wants none starts from new tables."""
    with engine.begin() as db:
        db.execute(text("DROP TABLE cash_close_payments"))
        db.execute(text("DROP TABLE cash_closes"))
        db.execute(text("DELETE FROM payment_transactions"))
    if engine.dialect.name == "postgresql":
        with engine.begin() as db:
            db.execute(text("DROP FUNCTION IF EXISTS cash_close_locked()"))
    Base.metadata.create_all(engine, tables=[CashClose.__table__, CashClosePayment.__table__])


@pytest.fixture(scope="module")
def sqlite_engine(tmp_path_factory):
    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('close') / 'one.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    start(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def postgres_engine():
    if not all(database_dump.find_tool(name) for name in ("initdb", "pg_ctl")):
        pytest.skip("no PostgreSQL programs on this computer")
    from app.migrations.runner import upgrade_to_head
    with backup_check.scratch_server() as url:
        engine = create_engine(url, poolclass=NullPool)
        upgrade_to_head(engine)
        start(engine)
        yield engine
        engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request):
    engine = request.getfixturevalue("sqlite_engine" if request.param == "sqlite" else "postgres_engine")
    empty(engine)
    return engine


@pytest.fixture
def db(engine):
    with Session(engine, expire_on_commit=False) as session:
        yield session


def who(db, name):
    return db.scalar(select(User).where(User.username == name))


_number = iter(range(1, 100000))


def pay(db, name, amount, when, method="KIOSK_CASH", **more):
    n = next(_number)
    row = PaymentTransaction(amount=amount, method=method, status="SUCCEEDED", confirmed_at=when, provider_transaction_id=f"p{n}",
                             idempotency_key=f"k{n}", operator_id=who(db, name).id if name else None, **more)
    db.add(row)
    db.commit()
    return row


def note(db, value, when, change=0):
    return pay(db, "kiosk-account", value - change, when, provider_id="kiosk_cash", extra={"device_id": "K-1", "note_value": value, "change_due": change})


def refused(code, action):
    with pytest.raises(HTTPException) as caught:
        action()
    assert caught.value.detail["code"] == code
    return caught.value.status_code


def held(db, now=NOW):
    return {row.name: (row.amount, row.waiting) for row in figures.cash_held(db, now)}


def test_a_count_covers_the_cash_since_the_last_one_and_no_other_money(db):
    asha = who(db, "asha")
    pay(db, "asha", 1000, NOW - 3 * HOUR)
    pay(db, "asha", "500.50", NOW - 2 * HOUR, "DESK_CASH", provider_id="desk")
    pay(db, "asha", 9000, NOW - 2 * HOUR, "MOBILE_MONEY")
    pay(db, "asha", 7000, NOW - 2 * HOUR, is_test=True)
    pay(db, "juma", 3000, NOW - 2 * HOUR)
    pay(db, "asha", 100, NOW - timedelta(days=40))              # longer ago than anybody looks
    first = cash_close.count(db, asha, 1400, now=NOW)
    assert (first.payments_count, first.expected_amount, first.counted_amount, first.state) == (2, Decimal("1500.50"), 1400, "COUNTED")
    assert refused("nothing_to_count", lambda: cash_close.count(db, asha, 0, now=NOW + HOUR)) == 409
    pay(db, "asha", 2000, NOW + HOUR)
    second = cash_close.count(db, asha, 2000, now=NOW + 2 * HOUR)
    assert (second.payments_count, second.expected_amount, second.period_start) == (1, 2000, NOW)
    taken = db.scalars(select(CashClosePayment.transaction_id)).all()
    assert len(taken) == len(set(taken)) == 3


def test_a_payment_stored_while_the_count_ran_is_in_the_next_close(db):
    asha = who(db, "asha")
    pay(db, "asha", 1000, NOW - HOUR)
    cash_close.count(db, asha, 1000, now=NOW)
    pay(db, "asha", 700, NOW - timedelta(seconds=2))            # confirmed before the count, stored after it
    assert held(db)["asha"] == (Decimal(1700), Decimal(1000))
    assert cash_close.count(db, asha, 700, now=NOW + HOUR).expected_amount == 700


def test_the_kiosk_holds_whole_notes_and_the_change_stands_apart(db):
    note(db, 10000, NOW - HOUR, change=4000)
    note(db, 1000, NOW - HOUR)
    boss = who(db, "super")
    row = cash_close.count(db, boss, 10000, who=f"kiosk:{db.scalar(select(KioskDevice.id))}", now=NOW)
    assert (row.expected_amount, row.change_due, row.payments_count) == (11000, 4000, 2)
    assert refused("not_yours", lambda: cash_close.count(db, who(db, "asha"), 1, who="kiosk:1", now=NOW)) == 403
    assert refused("device_not_found", lambda: cash_close.count(db, boss, 1, who="kiosk:99", now=NOW)) == 404


def test_only_another_person_approves(db):
    pay(db, "super", 1000, NOW - HOUR)
    pay(db, "asha", 2000, NOW - HOUR)
    boss, second, asha = who(db, "super"), who(db, "second"), who(db, "asha")
    own = cash_close.count(db, boss, 1000, now=NOW)
    assert refused("same_person", lambda: cash_close.approve(db, boss, own.id)) == 403
    assert refused("same_person", lambda: cash_close.correct(db, boss, own.id, 900, "typing mistake")) == 403
    # Counted by a supervisor for a cashier who went home: neither of the two approves.
    assert refused("not_yours", lambda: cash_close.count(db, asha, 1, who=f"person:{boss.id}", now=NOW)) == 403
    assert refused("reason_required", lambda: cash_close.count(db, boss, 2000, who=f"person:{asha.id}", now=NOW)) == 400
    other = cash_close.count(db, boss, 2000, who=f"person:{asha.id}", note="went home ill", now=NOW)
    assert (other.user_id, other.counted_by) == (asha.id, boss.id)
    assert refused("same_person", lambda: cash_close.approve(db, boss, other.id)) == 403
    for row in (own, other):
        done = cash_close.approve(db, second, row.id, now=NOW)
        assert (done.state, done.approved_by) == ("APPROVED", second.id)
    assert refused("already_approved", lambda: cash_close.approve(db, second, own.id)) == 409
    assert refused("close_not_found", lambda: cash_close.approve(db, second, 999)) == 404


def test_cash_without_a_name_can_be_counted_too(db):
    pay(db, None, 300, NOW - HOUR)
    row = cash_close.count(db, who(db, "super"), 300, who="nobody", note="found in the drawer", now=NOW)
    assert (row.user_id, row.kiosk_device_id, row.expected_amount) == (None, None, 300)
    pay(db, None, 50, NOW + HOUR)
    assert held(db, NOW + 2 * HOUR) == {figures.NO_OPERATOR: (Decimal(350), Decimal(300))}
    assert refused("bad_who", lambda: cash_close.count(db, who(db, "super"), 1, who="person:x", now=NOW)) == 400


def test_the_database_refuses_to_change_a_close(db):
    pay(db, "asha", 1000, NOW - HOUR)
    row = cash_close.count(db, who(db, "asha"), 900, now=NOW)

    def tried(sql):
        with pytest.raises(DBAPIError, match="cannot be changed or removed"):
            db.execute(text(sql))
        db.rollback()

    tried("UPDATE cash_closes SET counted_amount = 1000")       # before the approval too
    tried("UPDATE cash_closes SET expected_amount = 900, state = 'APPROVED'")
    cash_close.approve(db, who(db, "super"), row.id)
    for sql in ("UPDATE cash_closes SET counted_amount = 1000", "UPDATE cash_closes SET state = 'COUNTED'", "UPDATE cash_closes SET approved_by = NULL",
                "UPDATE cash_closes SET note = 'x'", "DELETE FROM cash_closes", "DELETE FROM cash_close_payments",
                "UPDATE cash_close_payments SET close_id = close_id"):
        tried(sql)
    db.refresh(row)
    assert (row.counted_amount, row.state) == (900, "APPROVED")


def test_a_correction_is_a_new_row_and_counts_once_it_is_approved(db):
    pay(db, "asha", 1000, NOW - HOUR)
    asha, boss, second = who(db, "asha"), who(db, "super"), who(db, "second")
    old = cash_close.count(db, asha, 100, now=NOW)
    cash_close.approve(db, second, old.id, now=NOW)
    assert refused("reason_required", lambda: cash_close.correct(db, boss, old.id, 1000, "x")) == 400
    new = cash_close.correct(db, boss, old.id, 1000, "a zero was missing", now=NOW + HOUR)
    assert (new.corrects_id, new.root_id, new.expected_amount, new.closed_at) == (old.id, old.id, 1000, NOW)
    assert refused("corrected", lambda: cash_close.correct(db, boss, old.id, 1, "once more please")) == 409
    day = cash_close.report(db, second, now=NOW + HOUR)
    assert day["totals"]["counted"]["value"] == 100 and day["totals"]["to_approve"] == 1       # until it is approved
    assert [(row["id"], row["counts"], row["may_approve"]) for row in day["closes"]] == [(old.id, True, False), (new.id, False, True)]
    assert refused("same_person", lambda: cash_close.approve(db, boss, new.id)) == 403
    cash_close.approve(db, second, new.id)
    day = cash_close.report(db, second, now=NOW + HOUR)
    assert day["totals"]["counted"]["value"] == 1000 and day["totals"]["difference"]["value"] == 0 and day["totals"]["closes"] == 1
    # And a correction of the correction.
    last = cash_close.correct(db, boss, new.id, 990, "counted once more", now=NOW + HOUR)
    assert (last.corrects_id, last.root_id) == (new.id, old.id)


def test_a_count_that_was_corrected_cannot_be_approved(db):
    pay(db, "asha", 1000, NOW - HOUR)
    old = cash_close.count(db, who(db, "asha"), 100, now=NOW)
    new = cash_close.correct(db, who(db, "super"), old.id, 1000, "a zero was missing", now=NOW)
    assert refused("corrected", lambda: cash_close.approve(db, who(db, "second"), old.id)) == 409
    assert held(db) == {"asha": (Decimal(1000), Decimal(1000))}         # the same cash, once
    cash_close.approve(db, who(db, "second"), new.id)
    assert held(db) == {}


def test_cash_is_at_risk_until_its_close_is_approved(db):
    pay(db, "asha", 1000, NOW - HOUR)
    note(db, 5000, NOW - HOUR, change=1000)
    assert held(db) == {"Kiosk by the exit": (Decimal(5000), Decimal(0)), "asha": (Decimal(1000), Decimal(0))}
    row = cash_close.count(db, who(db, "asha"), 950, now=NOW)
    pay(db, "asha", 200, NOW + HOUR)
    assert held(db, NOW + 2 * HOUR)["asha"] == (Decimal(1200), Decimal(1000))
    assert manager_view.summary(db, now=NOW + 2 * HOUR)["money"]["last_close"] is None
    cash_close.approve(db, who(db, "super"), row.id)
    assert held(db, NOW + 2 * HOUR)["asha"] == (Decimal(200), Decimal(0))
    close = manager_view.summary(db, now=NOW + 2 * HOUR)["money"]["last_close"]
    assert close["name"] == "asha" and close["difference"]["value"] == -50


def test_the_day_report(db):
    pay(db, "asha", 1000, NOW - 25 * HOUR)
    old = cash_close.count(db, who(db, "asha"), 1000, now=NOW - 24 * HOUR)
    pay(db, "asha", 2000, NOW - HOUR)
    pay(db, "juma", 700, NOW - HOUR)
    pay(db, "super", 600, NOW - HOUR)
    note(db, 5000, NOW - HOUR)
    cash_close.count(db, who(db, "asha"), 1800, now=NOW)
    day = cash_close.report(db, who(db, "super"), now=NOW)
    assert day["day"] == "2026-12-14" and [row["id"] for row in day["waiting"]] == [old.id]
    assert {part: day["totals"][part]["value"] for part in ("expected", "counted", "difference")} == {"expected": 2000, "counted": 1800, "difference": -200}
    left = {row["name"]: row for row in day["uncounted"]}
    assert set(left) == {"juma", "super", "Kiosk by the exit"}
    assert left["juma"]["expected"]["value"] == 700 and left["super"]["who"] == "me" and left["super"]["expected"] is None
    before = cash_close.report(db, who(db, "super"), date(2026, 12, 13), now=NOW)
    assert before["totals"]["counted"]["value"] == 1000 and before["waiting"][0]["counted"]["value"] == 1800
    # A cashier sees their own closes and nobody's name but theirs.
    own = cash_close.report(db, who(db, "juma"), now=NOW)
    assert (own["all"], own["closes"], own["waiting"], len(own["uncounted"])) == (False, [], [], 1)
    assert own["uncounted"][0]["expected"] is None and "asha" not in str(own)
    mine = cash_close.report(db, who(db, "asha"), now=NOW)
    assert len(mine["closes"]) == 1 and not any(row["may_approve"] or row["may_correct"] for row in mine["closes"])


def test_two_sites_are_counted_apart(db):
    db.add(Site(id=2, name="Second"))
    db.flush()
    from app.models import ParkingSession
    visit = ParkingSession(plate="TEST001", status="PAID", public_token="cc1", human_reference="CC1", entry_event_id="cc1", site_id=2)
    db.add(visit)
    db.commit()
    try:
        pay(db, "asha", 1000, NOW - HOUR)
        pay(db, "asha", 300, NOW - HOUR, session_id=visit.id)
        rows = cash_close.report(db, who(db, "asha"), now=NOW)["uncounted"]
        assert [(row["site"], row["payments"]) for row in rows] == [("Site", 1), ("Second", 1)]
        assert cash_close.count(db, who(db, "asha"), 300, site=2, now=NOW).expected_amount == 300
        assert cash_close.count(db, who(db, "asha"), 1000, site=1, now=NOW).expected_amount == 1000
        assert held(db) == {"asha": (Decimal(1300), Decimal(1300))}
        assert cash_close.report(db, who(db, "super"), site=2, now=NOW)["totals"]["counted"]["value"] == 300
        assert refused("site_not_found", lambda: cash_close.count(db, who(db, "asha"), 1, site=9, now=NOW)) == 404
    finally:
        db.rollback()
        db.get(Site, 2).enabled = False
        db.commit()


def test_two_counts_at_once_take_a_payment_once(postgres_engine):
    empty(postgres_engine)
    with Session(postgres_engine) as db:
        for _ in range(20):
            pay(db, "asha", 100, NOW - HOUR)
    gate, answers = threading.Barrier(4), []

    def run():
        with Session(postgres_engine, expire_on_commit=False) as db:
            asha = who(db, "asha")
            gate.wait(20)
            try:
                answers.append(cash_close.count(db, asha, 2000, now=NOW).payments_count)
            except HTTPException as exc:
                answers.append(exc.detail["code"])

    threads = [threading.Thread(target=run) for _ in range(4)]
    [thread.start() for thread in threads]
    [thread.join(60) for thread in threads]
    assert answers.count(20) == 1 and set(answers) <= {20, "counted_meanwhile", "nothing_to_count"} and len(answers) == 4
    with Session(postgres_engine) as db:
        assert db.scalar(select(func.count(CashClose.id))) == 1 and db.scalar(select(func.count(CashClosePayment.transaction_id))) == 20


def test_routes():
    from app.api_main import app
    from app.security import create_session

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    start(engine)
    Local = sessionmaker(bind=engine, expire_on_commit=False)
    with Local() as db:
        tokens = {name: {"Authorization": f"Bearer {create_session(db, who(db, name))}"} for name in ("asha", "super", "second", "mgr", "kiosk-account")}
        pay(db, "asha", 1000, datetime.now(timezone.utc) - timedelta(seconds=5))

    def override():
        with Local() as db:
            yield db

    before = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = override
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("app.security.short_session", Local)
            http = TestClient(app)
            for name in ("mgr", "kiosk-account"):
                assert http.get("/cash-closes", headers=tokens[name]).status_code == 403
                assert http.post("/cash-closes", headers=tokens[name], json={"counted_amount": 1}).status_code == 403
            for wrong in (-1, "x", "NaN", 1.234, None, 10**12):
                assert http.post("/cash-closes", headers=tokens["asha"], json={"counted_amount": wrong}).status_code == 422, wrong
            row = http.post("/cash-closes", headers=tokens["asha"], json={"counted_amount": 900}).json()
            assert (row["difference"]["value"], row["difference"]["label"], row["state"], row["name"]) == (-100, "TZS -100", "COUNTED", "asha")
            assert http.post(f"/cash-closes/{row['id']}/approve", headers=tokens["asha"]).status_code == 403
            fixed = http.post(f"/cash-closes/{row['id']}/correct", headers=tokens["super"], json={"counted_amount": 1000, "reason": "one note was stuck"})
            assert fixed.status_code == 200, fixed.text
            assert http.post(f"/cash-closes/{fixed.json()['id']}/approve", headers=tokens["second"]).json()["state"] == "APPROVED"
            assert http.get("/cash-closes?day=2026-12-01", headers=tokens["super"]).json()["closes"] == []
            assert http.get("/cash-closes?day=nonsense", headers=tokens["super"]).status_code == 422
            assert http.get("/cash-closes?day=0001-01-01", headers=tokens["super"]).status_code == 400
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(before)
        engine.dispose()


@pytest.mark.parametrize("kind", ["sqlite", "postgresql"])
def test_the_migration_keeps_the_kiosk_counts_of_before(tmp_path, kind):
    from contextlib import nullcontext

    from alembic import command

    from app.migrations.runner import _run, upgrade_to_head

    if kind == "postgresql" and not all(database_dump.find_tool(name) for name in ("initdb", "pg_ctl")):
        pytest.skip("no PostgreSQL programs on this computer")
    with nullcontext(f"sqlite:///{tmp_path / 'm.db'}") if kind == "sqlite" else backup_check.scratch_server() as url:
        engine = create_engine(url, poolclass=NullPool)
        upgrade_to_head(engine)
        _run(engine, command.downgrade, "0030_manager_view")
        assert not {"cash_closes", "cash_close_payments"} & set(inspect(engine).get_table_names())
        at = datetime.now(timezone.utc).replace(microsecond=0) - 5 * HOUR
        with Session(engine, expire_on_commit=False) as db:
            if db.get(Site, 1) is None:
                db.add(Site(id=1, name="Site"))
            for name in ("asha", "super", "kiosk-account"):
                db.add(User(username=name, password_hash="x"))
            db.flush()
            kiosk = KioskDevice(device_id="K-1", site_id=1, name="Kiosk", user_id=who(db, "kiosk-account").id)
            db.add(kiosk)
            db.flush()
            from app.models import CashBoxCollection
            for when, value in ((at, 1000), (at + 2 * HOUR, 2000), (at + 4 * HOUR, 5000)):
                note(db, value, when).created_at = when
            db.add(CashBoxCollection(kiosk_device_id=kiosk.id, counted_at=at + HOUR, counted_amount=900, ledger_amount=1000, notes_count=1, counted_by=who(db, "super").id))
            db.add(CashBoxCollection(kiosk_device_id=kiosk.id, period_start=at + HOUR, counted_at=at + 3 * HOUR, counted_amount=2000, ledger_amount=2000, notes_count=1))
            db.commit()
            kiosk_id = kiosk.id
        upgrade_to_head(engine)
        with Session(engine) as db:
            rows = db.scalars(select(CashClose).order_by(CashClose.id)).all()
            assert [(row.state, row.counted_amount, row.expected_amount, row.approved_by) for row in rows] == [("APPROVED", 900, 1000, None), ("APPROVED", 2000, 2000, None)]
            assert db.scalar(select(func.count(CashClosePayment.transaction_id))) == 2
            assert figures.uncounted(db, datetime.now(timezone.utc), kiosk=kiosk_id).amount == 5000         # only the note after the last count
            with pytest.raises(DBAPIError, match="cannot be changed"):
                db.execute(text("UPDATE cash_closes SET note = 'x'"))
        engine.dispose()
