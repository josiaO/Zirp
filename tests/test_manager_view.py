"""The Manager view: its numbers, its lists, and what may never be in them."""

from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.db import Base, get_db
from app.models import (AuditLog, Camera, CashClose, Gate, KioskDevice, ManualOpenEvent, Node, NodeGateAssignment, ParkingSession,
                        PaymentIntent, PaymentTransaction, Receipt, Role, Site, Subscription, SubscriptionApplication, SubscriptionPlan, User,
                        UserRole, VehicleCapture, VehicleGroup)
from app.services import backup_check, database_dump, figures, manager_items, manager_view, site_health
from app.services.dashboard_summary import MANAGER_PERIODS, dashboard_summary, period_bounds
from app.services.site_policy import save_site_policy, site_policy
from tests.test_figures import MIDNIGHT, NOW, at, fill, paid, visit

# Planted where a careless answer would pick them up.
SECRETS = ("10.11.12.13", "LANE-PC-7", "sdk error 0x1f", "paper jam at", "note text", "Applicant Name", "255700000001", "secret-token",
           "AP-SECRET", "TEST777", "tok1", "called about")


@pytest.fixture(autouse=True)
def _calm_server(monkeypatch):
    """The computer the tests run on is not the site: its disk, printer and backup are left out."""
    monkeypatch.setattr(site_health, "SERVER", ())


def more(db):
    """Beside the day of tests/test_figures: gates, a month of days, openings, plate reads and subscriptions."""
    gates = [Gate(id=1, name="North", site_id=1), Gate(id=2, name="South", site_id=1)]
    db.add_all(gates)
    db.flush()
    for row in db.scalars(select(ParkingSession)):
        row.entry_gate_id, row.exit_gate_id = 1, 2
    asha = db.scalar(select(User).where(User.username == "asha"))
    for camera, gate, side, status in ((1, 1, "ENTRY", "SDK_CONNECTED"), (2, 2, "EXIT", "SDK_CONNECTED"), (3, 2, "EXIT", "OFFLINE")):
        db.add(Camera(id=camera, name=f"C{camera}", site_id=1, gate_id=gate, lane_direction=side, status=status, ip_address="10.11.12.13",
                      last_error="sdk error 0x1f", last_seen_at=at(12)))
    db.flush()
    # Mondays before: 100, 200, 300, 400 by 13:30, and more later in the day.
    for week, amount in enumerate((100, 200, 300, 400), start=1):
        paid(db, 100 + week, at(10) - timedelta(days=7 * week), amount, operator_id=asha.id)
        paid(db, 110 + week, at(20) - timedelta(days=7 * week), 1000)
    # Twenty fees in the last month: ten of 1,000, ten of 3,000.
    for n in range(20):
        visit(db, 200 + n, at(-100 + n), at(-90 + n), amount_due=1000 if n < 10 else 3000, amount_paid=1000 if n < 10 else 3000,
              entry_gate_id=1, exit_gate_id=2)
    visit(db, 230, at(-60), at(5), amount_due=0, amount_paid=0, entry_gate_id=1, exit_gate_id=2)       # free although it stayed for days
    visit(db, 231, at(-30), status="ACTIVE", entry_gate_id=1)                                          # still inside after 43 hours
    for n, hour in enumerate((6, 7, 9.5)):
        db.add(ManualOpenEvent(source="OPERATOR_GATE", gate_id=1, operator_id=asha.id, operator_name="asha", reason="Manual open", plate="TEST777",
                               created_at=at(hour), command_message="note text"))
    first = db.scalar(select(ParkingSession).where(ParkingSession.plate == "TEST003"))
    db.add(ManualOpenEvent(source="UNCOMMANDED", gate_id=2, reason="called about TEST777", session_id=first.id, amount_owed=600, plate="TEST003",
                           created_at=at(10)))
    boxes = [{"operator_plate": "TEST777"}, {"fusion": {"native_plate": "a1", "local_plate": "A1 "}}, None, [], {"needs_review": True},
             {"native_plate": "B1", "local_plate": "C1", "pending_confirmation": False}, {"fusion": {"disagreed": True, "native_plate": ""}}]
    for n, box in enumerate(boxes):
        db.add(VehicleCapture(camera_id=1, gate_id=1, plate="TEST777", bbox=box, created_at=at(8), event_id=f"c{n}"))
    db.add(AuditLog(action="exit.qr_scan", target_type="parking_session", target_id=str(first.id), detail="gate=2 result=waiting_passage opened=yes",
                    created_at=at(9), user_id=asha.id))
    db.add(AuditLog(action="exit.qr_scan", target_id="", detail="gate=2 result=invalid_qr opened=no", created_at=at(9)))
    db.add(CashClose(kiosk_device_id=db.scalar(select(KioskDevice.id)), period_start=at(0), closed_at=at(9.1), counted_amount=900, expected_amount=1000,
                     state="APPROVED"))
    # Kiosk cash to check, a prompt that nobody answered for an hour, and one that is only a minute old.
    db.add(PaymentIntent(provider_id="kiosk_cash", status="RECOVERY_REQUIRED", idempotency_key="case", created_at=at(9),
                         extra={"kind": "seq_gap", "detail": "note text", "device_id": "K-1"}))
    db.add(PaymentIntent(provider_id="clickpesa", status="PENDING", idempotency_key="young", created_at=NOW - timedelta(minutes=1)))
    plan = SubscriptionPlan(id=1, name="VIP", price_per_unit=100)
    db.add(plan)
    for number in range(1, 6):
        db.add(VehicleGroup(id=number, name=f"Applicant Name {number}"))
    db.flush()
    day = timedelta(days=1)
    for group, start, end, state, bought in (
            (1, -40, -10, "ACTIVE", -40), (1, -10, 20, "ACTIVE", -12),       # renewed
            (2, -20, 10, "ACTIVE", -20),                                    # ends in ten days
            (3, -35, -5, "ACTIVE", -35),                                    # ended, not renewed
            (4, 0, 30, "ACTIVE", 0),                                        # new today
            (5, -80, -50, "ACTIVE", -80), (5, 0, 30, "PENDING", None)):     # gone for long; chose again and never paid
        db.add(Subscription(group_id=group, plan_id=1, plan_name="VIP", unit="MONTH", units=1, cars=1, amount=100, state=state,
                            starts_at=NOW + day * start, ends_at=NOW + day * end, activated_at=None if bought is None else NOW + day * bought))
    db.add(SubscriptionApplication(reference="AP-SECRET", status_token="secret-token", applicant_name="Applicant Name", phone="255700000001",
                                   requested_plan_id=1, plates=["TEST777"], created_at=at(-50)))
    db.add(SubscriptionApplication(reference="AP-2", status_token="t2", applicant_name="x", phone="x", status="APPROVED"))
    db.commit()


@pytest.fixture(scope="module")
def sqlite_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        fill(session)
        more(session)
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
            more(session)
            yield session
        engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def db(request):
    return request.getfixturevalue(f"{'sqlite' if request.param == 'sqlite' else 'postgres'}_db")


def test_money_today_against_yesterday_and_the_usual_monday(db):
    body = manager_view.summary(db, now=NOW)
    today = body["money"]["today"]
    assert today["value"] == dashboard_summary(db, "today", now=NOW)["figures"]["revenue"]["value"] == 53500.5
    assert today["yesterday"]["before"] == 0 and today["yesterday"]["percent"] is None
    assert today["usual"]["before"] == 250                      # up to 13:30 only
    assert body["money"]["week"]["value"] == 53500.5 + 9999     # the 14th is a Monday, and there is a payment dated the 15th
    assert body["money"]["week"]["before"]["before"] == 100     # last Monday up to the same time
    assert body["money"]["month"]["value"] == 53500.5 + 9999 + 1100     # and those of the 7th
    period = body["money"]["period"]
    for split in ("methods", "taken_by", "gates"):
        assert sum(Decimal(str(part["value"])) for part in period[split]) == Decimal("53500.5"), split
    assert period["subscriptions"]["value"] == 50000 and period["failed"] == 3 and period["reversed"]["value"] == 400.5


def test_the_usual_weekday_needs_four_weeks(db):
    assert figures.usual([100, 200, 0, 400]) is None and figures.usual([100, 200, 300]) is None and figures.usual([1, 2, 3, 6]) == 3
    line = manager_view.summary(db, now=NOW)["line"]
    assert len(line["days"]) == len(line["amounts"]) == len(line["unusual"]) == 30 and line["days"][-1] == "2026-12-14"
    assert line["amounts"][-1] == 53500.5 and line["unusual"][-1] is False      # today is not finished


def test_unusual_days():
    normal = [100] * 28
    assert figures.unusual_days([*normal, 131, 130, 70, 69, 0, 500], finished=33)[28:] == [True, False, False, True, True, False]


def test_cash_at_risk_begins_after_the_last_count(db):
    held = {row.name: row for row in figures.cash_held(db, NOW)}
    kiosk = held["Kiosk by the exit"]
    assert (kiosk.amount, kiosk.count, kiosk.counted) == (Decimal("2000.00"), 1, True)         # the whole note
    assert held["asha"].counted is False
    assert held["asha"].amount == 2000 + 100 + 200 + 300 + 400                                 # not the bank payment
    close = manager_view.summary(db, now=NOW)["money"]["last_close"]
    assert close["name"] == "Kiosk by the exit" and close["difference"]["value"] == -100


def test_leaks(db):
    leaks = manager_view.summary(db, now=NOW)["leaks"]
    assert leaks["typical_fee"]["value"] == 1000
    assert leaks["free"]["count"] == 2 and leaks["free"]["without_amount"] == 2 and leaks["free"]["estimate"]["value"] == 2000
    assert leaks["manual"]["count"] == 5 and leaks["manual"]["owed"]["value"] == 600 and leaks["manual"]["without_amount"] == 4
    assert leaks["unpaid"] == {"count": 2, "owed": {"value": 3600.0, "label": "TZS 3,600"}}
    assert "estimate" in leaks["estimate_note"].lower()
    assert {"name": "South", "free": 2, "manual": 1, "unpaid": 2} in leaks["by_gate"]
    for way in ("free", "manual", "unpaid"):
        assert sum(row[way] for row in leaks["by_gate"]) == sum(leaks["by_hour"][way]) == leaks[way]["count"]
    assert leaks["by_hour"]["manual"][9] == 2 and leaks["by_person"][0] == {"name": "asha", "count": 3}
    assert leaks["by_reason"] == [{"name": "Manual open", "count": 3}, {"name": manager_view.OTHER_REASON, "count": 2}]
    assert leaks["plate_reading"] == [{"name": "North", "reads": 7, "corrected": 1, "percent": 14.3}]
    assert leaks["ticket_exits"] == [{"name": "South", "count": 1}]


@pytest.mark.parametrize("period", MANAGER_PERIODS)
def test_entries_and_exits_of_every_gate_add_up(db, period):
    traffic = manager_view.summary(db, period, now=NOW)["traffic"]
    for part in ("entries", "exits"):
        assert sum(row[part] for row in traffic["gates"]) == traffic[part]["value"]
    gates = {row["name"]: row for row in traffic["gates"]}
    assert gates["South"]["entries"] == 0 and gates["South"]["exits"] == traffic["exits"]["value"] > 0       # in by North, out by South
    assert sum(row["count"] for row in traffic["visitors"]) == traffic["entries"]["value"]


def test_a_gate_nobody_used_is_listed_and_a_visit_without_a_gate_is_not_lost():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as db:
        fill(db)
        db.add(Site(id=2, name="Second"))
        db.flush()
        db.add_all([Gate(id=1, name="Main", site_id=1), Gate(id=2, name="Main", site_id=2), Gate(id=3, name="Closed", site_id=1, enabled=False)])
        visit(db, 60, at(1), at(2), gate_id=1)              # only the one gate column of older visits
        db.commit()
        rows = manager_view.summary(db, now=NOW)["traffic"]["gates"]
        assert rows == [{"name": "Main, Second", "entries": 0, "exits": 0}, {"name": "Main, Site", "entries": 1, "exits": 1},
                        {"name": "No gate recorded", "entries": 9, "exits": 5}]
        assert [row["name"] for row in manager_view.summary(db, site=2, now=NOW)["traffic"]["gates"]] == ["Main, Second"]
    engine.dispose()


def test_the_desk_shows_the_same_splits(db):
    whole, desk = manager_view.summary(db, "7d", now=NOW), manager_view.breakdown(db, "7d", people=True, now=NOW)
    assert desk["gates"] == whole["traffic"]["gates"] and desk["leaks"] == whole["leaks"]
    assert desk["money"] == {split: whole["money"]["period"][split] for split in ("methods", "taken_by", "gates")}
    assert whole["traffic"]["decisions"] == {**dashboard_summary(db, "7d", now=NOW)["health"]["decisions"], "commands_failed": 0}
    some = manager_view.breakdown(db, "7d", people=False, now=NOW)
    assert "taken_by" not in some["money"] and "by_person" not in some["leaks"] and "asha" not in json.dumps(some)
    assert not any(secret in json.dumps(desk) for secret in SECRETS) and not re.search(r"TEST\d", json.dumps(desk))


def test_no_typical_fee_without_twenty_fees(db):
    assert figures.typical_fee(db, NOW - timedelta(days=20)) is None
    assert figures.typical_fee(db, NOW) == 1000


def test_a_typed_reason_that_may_name_a_car_is_not_shown():
    assert manager_view._reason("lost ticket", 3) == "lost ticket"
    for text, times in (("lost ticket", 2), ("t123 abc again", 9), ("", 9), ("x" * 61, 9)):
        assert manager_view._reason(text, times) == manager_view.OTHER_REASON


def test_subscriptions(db):
    assert manager_view.summary(db, now=NOW)["subscriptions"] == {"active": 3, "new": 1, "ending": 1, "ended": 1}


def test_what_needs_attention(db):
    lines = {line["kind"]: line for line in manager_view.summary(db, now=NOW)["attention"]}
    assert lines["waiting"]["count"] == 3                       # the old prompt, the wrong amount and the kiosk; not the new prompt
    assert lines["often_by_hand"]["count"] == 1 and lines["no_exit"]["count"] == 1 and lines["applications"]["count"] == 1
    assert lines["no_exit"]["age"] == "43 h" and lines["applications"]["age"] == "2 days"
    assert lines["site"]["text"] == "South exit camera offline since 12:00"
    assert all(line["who"] in ("Admin", "Supervisor") and line["link"]["page"] for line in lines.values())


@pytest.mark.parametrize("period", MANAGER_PERIODS)
def test_each_list_has_as_many_rows_as_its_number(db, period):
    body = manager_view.summary(db, period, now=NOW)
    waiting = {line["kind"]: line["count"] for line in body["attention"]}
    numbers = {
        "payments": body["money"]["period"]["count"], "reversed": body["money"]["period"]["reversed"]["count"],
        "failed": body["money"]["period"]["failed"], "entries": body["traffic"]["entries"]["value"], "exits": body["traffic"]["exits"]["value"],
        "inside": body["sites"][0]["inside"], "unpaid_inside": body["sites"][0]["unpaid_inside"],
        **{way: body["leaks"][way]["count"] for way in ("free", "manual", "unpaid")},
        **{kind: waiting[kind] for kind in ("waiting", "no_exit", "often_by_hand", "applications")},
        "corrections": sum(row["corrected"] for row in body["leaks"]["plate_reading"]),
        "ticket_exits": sum(row["count"] for row in body["leaks"]["ticket_exits"]),
        **{f"subscriptions_{kind}": count for kind, count in body["subscriptions"].items()},
    }
    assert set(numbers) == set(manager_items.KINDS)
    for kind, number in numbers.items():
        found = manager_items.items(db, kind, period, now=NOW)
        assert found["total"] == number and len(found["rows"]) == min(number, 50), kind


def test_no_answer_holds_a_plate_an_address_an_error_or_a_name(db):
    answers = [manager_view.summary(db, period, now=NOW) for period in MANAGER_PERIODS]
    answers += [manager_view.trends(db, days, now=NOW) for days in (30, 90)]
    answers += [manager_items.items(db, kind, "month", now=NOW) for kind in manager_items.KINDS]
    for answer in answers:
        text = json.dumps(answer)
        assert not re.search(r"TEST\d{3}|\b\d{1,3}(\.\d{1,3}){3}\b", text)
        assert not [secret for secret in SECRETS if secret in text]


def test_one_item_holds_the_plate(db):
    for kind, plate in (("free", "TEST002"), ("manual", None), ("often_by_hand", "TEST777"), ("corrections", "TEST777"),
                        ("applications", "TEST777"), ("ticket_exits", "TEST003"), ("payments", None)):
        row = manager_items.items(db, kind, "today", now=NOW)["rows"][0]
        one = manager_items.item(db, kind, row["id"], now=NOW)
        assert one["id"] == row["id"] and "photo" in one
        assert plate is None or one["plate"] == plate, kind
    assert len(one := manager_items.item(db, "often_by_hand", manager_items.items(db, "often_by_hand", now=NOW)["rows"][0]["id"], now=NOW)["openings"]) == 3
    assert one[0]["reason"] == "Manual open"
    trial = db.scalar(select(ParkingSession.id).where(ParkingSession.simulated.is_(True)))
    assert manager_items.item(db, "entries", trial, now=NOW) is None and manager_items.item(db, "entries", 999999, now=NOW) is None
    paid_visit = db.scalar(select(ParkingSession.id).where(ParkingSession.plate == "TEST001"))
    assert manager_items.item(db, "free", paid_visit, now=NOW) is None          # not on that list


def test_trends_add_up_to_the_same_money(db):
    body = manager_view.trends(db, 30, now=NOW)
    summary = manager_view.summary(db, "30d", now=NOW)
    assert sum(body["money"]) == summary["money"]["period"]["value"] and body["money"] == summary["line"]["amounts"]
    assert body["unusual"] == summary["line"]["unusual"]
    assert sum(body["entries"]) == summary["traffic"]["entries"]["value"] == sum(row["count"] for row in body["visitors"])
    assert body["subscriptions"]["income"]["value"] == 50000
    assert body["money_per_entry"][-1] == 500.07                # 3,500.50 without the subscription, 7 casual entries
    assert body["average_stay"][-1] == figures.exits(db, *_today()).average_stay
    assert all(len(body[name]) == 30 for name in ("labels", "money", "unusual", "entries", "average_stay", "money_per_entry"))
    assert body["week"]["money"]["value"] == 100 + 1000 and body["busy"]["usually_full_hours"] is None
    assert len(manager_view.trends(db, 90, now=NOW)["money"]) == 90


def _today():
    return MIDNIGHT, MIDNIGHT + timedelta(days=1)


def test_accuracy_counts_as_the_old_loop_did(db):
    """Every shape of notes a read can have, against the plain Python that counted them one by one."""
    draw = random.Random(4)
    pick = lambda *values: draw.choice(values)  # noqa: E731
    boxes = []
    for _ in range(300):
        box = {name: pick(None, "", " ab1 ", "AB1", "CD2") for name in ("native_plate", "local_plate", "operator_plate") if draw.random() < .6}
        box |= {name: pick(True, False, None) for name in ("needs_review", "pending_confirmation") if draw.random() < .4}
        if draw.random() < .7:
            box["fusion"] = pick(None, {}, {"native_plate": pick("AB1", "", None), "local_plate": pick("ab1", "CD2", ""), "disagreed": pick(True, False)})
        boxes.append(pick(box, box, box, None, []))
    start = at(-24 * 200)
    for n, box in enumerate(boxes):
        db.add(VehicleCapture(plate="TEST001", bbox=box, created_at=start, event_id=f"r{n}"))
    db.flush()
    want = dict.fromkeys(("reads", "paired", "agreed", "disagreed", "corrected", "held"), 0)
    for box in boxes:
        box = box if isinstance(box, dict) else {}
        fusion = box.get("fusion") if isinstance(box.get("fusion"), dict) else {}
        native = str(fusion.get("native_plate") or box.get("native_plate") or "").strip().upper()
        local = str(fusion.get("local_plate") or box.get("local_plate") or "").strip().upper()
        want["reads"] += 1
        want["corrected"] += bool((box.get("operator_plate") or "").strip())
        want["held"] += bool(box.get("needs_review") or box.get("pending_confirmation"))
        if native and local:
            want["paired"] += 1
            want["agreed" if native == local else "disagreed"] += 1
        elif fusion.get("disagreed"):
            want["disagreed"] += 1
    try:
        assert vars(figures.accuracy(db, start, start + timedelta(seconds=1))) == want
        assert all(want.values())
    finally:
        db.rollback()


def test_two_sites_add_up_and_a_wrong_one_is_refused():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as db:
        fill(db)
        db.add(Site(id=2, name="Second", currency="TZS"))
        save_site_policy(db, {"capacity": 8})
        db.flush()
        other = visit(db, 50, at(1), at(3), amount_due=700, amount_paid=700, site_id=2)
        visit(db, 51, at(1), status="ACTIVE", site_id=2)
        paid(db, 50, at(3), 700, session_id=other.id)
        group = VehicleGroup(name="g", site_id=2)
        db.add_all([group, SubscriptionPlan(id=1, name="VIP", price_per_unit=1, site_id=2)])
        paid(db, 51, at(3), 300, extra={"kind": "SUBSCRIPTION"})
        db.flush()
        txn = db.scalar(select(PaymentTransaction).where(PaymentTransaction.idempotency_key == "k51"))
        db.add(Subscription(site_id=2, group_id=group.id, plan_id=1, unit="MONTH", units=1, cars=1, amount=300, state="ACTIVE", transaction_id=txn.id,
                            starts_at=at(3), ends_at=at(900), activated_at=at(3)))
        db.commit()
        both, first, second = (manager_view.summary(db, site=site, now=NOW) for site in (None, 1, 2))
        assert (first["money"]["today"]["value"], second["money"]["today"]["value"], both["money"]["today"]["value"]) == (53500.5, 1000, 54500.5)
        for part in ("entries", "exits"):
            assert first["traffic"][part]["value"] + second["traffic"][part]["value"] == both["traffic"][part]["value"]
        assert [row["id"] for row in second["all_sites"]] == [1, 2]
        assert second["traffic"]["entries"]["value"] == 2 and len(both["sites"]) == 2 and [card["id"] for card in second["sites"]] == [2]
        assert [(card["inside"], card["capacity"], card["full_percent"]) for card in both["sites"]] == [(4, 8, 50), (1, None, None)]
        assert manager_items.items(db, "payments", site=2, now=NOW)["total"] == 2
        assert manager_view.trends(db, 30, 2, now=NOW)["money"][-1] == 1000
        with pytest.raises(LookupError):
            manager_view.summary(db, site=3, now=NOW)
    engine.dispose()


# ------------------------------------------------------------- site health

@pytest.fixture
def lanes():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as db:
        save_site_policy(db, {"timezone": "UTC", "currency": "TZS", "name": "Main"})
        db.add(Site(id=1, name="Site"))
        for gate, side in ((1, "ENTRY"), (2, "EXIT")):
            db.add(Gate(id=gate, name=f"Gate {gate}", site_id=1))
            db.add(Camera(id=gate, name=f"10.11.12.13 {gate}", site_id=1, gate_id=gate, lane_direction=side, status="SDK_CONNECTED",
                          ip_address="10.11.12.13", last_seen_at=NOW - timedelta(minutes=30)))
        node = Node(id=1, node_id="LANE-PC-7", name="LANE-PC-7", site_id=1, last_seen_at=NOW - timedelta(minutes=1))
        db.add(node)
        db.flush()
        db.add(NodeGateAssignment(node_id=1, gate_id=1))
        db.commit()
        yield db
    engine.dispose()


def _status(db):
    body = manager_view.summary(db, now=NOW)
    assert not [secret for secret in SECRETS if secret in json.dumps(body)]
    return body["status"], body["sites"][0], body


def test_all_good(lanes):
    status, card, body = _status(lanes)
    assert status == {"level": "good", "text": "All good at 10:30"} and card["status"] == "good" and body["attention"] == [] and body["stale"] == []


def test_a_silent_lane_pc_is_down_and_its_numbers_are_old(lanes):
    lanes.get(Node, 1).last_seen_at = NOW - timedelta(minutes=6)
    lanes.get(Camera, 1).status = "OFFLINE"                    # the last thing that PC said: not a second line
    status, card, body = _status(lanes)
    assert status["text"] == "Main is down. No contact with the lane PC of Gate 1 since 10:24" and card["status"] == "down"
    assert body["stale"] == ["Gate 1: nothing new since 10:24"] and len(body["attention"]) == 1


def test_no_exit_camera_is_down_and_one_of_two_is_not(lanes):
    lanes.get(Camera, 2).status = "OFFLINE"
    status, card, _ = _status(lanes)
    assert status["level"] == "down" and card["reason"] == "No exit camera is working since 10:00"
    lanes.add(Camera(id=3, name="x", site_id=1, gate_id=2, lane_direction="EXIT", status="VIDEO_CONNECTED", ip_address="10.11.12.13"))
    status, card, _ = _status(lanes)
    assert status == {"level": "attention", "text": "1 thing needs you"} and card["reason"] == "Gate 2 exit camera offline since 10:00"


def test_problems_of_the_server_in_plain_words(lanes, monkeypatch):
    from app.api import payment_settings
    from app.services import backup, retention

    monkeypatch.setattr(site_health, "SERVER", (("backup", site_health._backup), ("disk", site_health._disk), ("mobile payments", site_health._payments)))
    good = (NOW - timedelta(days=3)).isoformat()
    monkeypatch.setattr(backup, "public_backup_status", lambda db, now=None: {"warnings": [r"\\10.11.12.13\share: sdk error 0x1f"], "last_good_at": good})
    monkeypatch.setattr(retention, "disk_state", lambda: {"level": "low", "percent": 12})
    monkeypatch.setattr(payment_settings, "payment_settings_view", lambda db: {"badge": {"id": "test"}})
    _state, card, body = _status(lanes)
    assert card["status"] == "attention" and card["reasons"] == [
        "Last backup 3 days ago", "The disk of the Site Server is filling up: 12% free", "Mobile payments are in TEST mode: no real money comes in"]
    assert len(body["attention"]) == 3

    def broken(*_args, **_more):
        raise OSError("sdk error 0x1f at 10.11.12.13")
    monkeypatch.setattr(retention, "disk_state", broken)
    assert "The disk could not be checked" in _status(lanes)[1]["reasons"]


def test_the_printer(lanes, monkeypatch):
    from types import SimpleNamespace

    from app.infrastructure.hardware import printers

    async def health():
        return state
    state = {"ok": True}
    monkeypatch.setattr(printers, "printer_adapter", lambda *_a, **_k: SimpleNamespace(id="windows", health=health))
    policy = site_policy(lanes)
    assert site_health._printer(lanes, NOW, policy) is None
    lanes.add(Receipt(plate="TEST777", printer_error="paper jam at 10.11.12.13", created_at=NOW - timedelta(hours=1)))
    lanes.flush()
    assert site_health._printer(lanes, NOW, policy).text == "The last ticket did not print. Check the paper"
    state["ok"] = False
    assert site_health._printer(lanes, NOW, policy).text == "The ticket printer is not ready"


# ---------------------------------------------------------------- periods

def test_week_and_month_are_compared_up_to_the_same_moment():
    policy = {"timezone": "UTC"}
    moment = datetime(2026, 12, 16, 9, tzinfo=timezone.utc)             # a Wednesday
    utc = lambda *when: datetime(*when, tzinfo=timezone.utc)  # noqa: E731
    week = period_bounds("week", moment, policy)
    assert (week["start"], week["end"], week["previous_start"], week["previous_until"]) == (
        utc(2026, 12, 14), utc(2026, 12, 21), utc(2026, 12, 7), utc(2026, 12, 9, 9))
    month = period_bounds("month", moment, policy)
    assert (month["start"], month["end"], month["previous_start"], month["previous_until"]) == (
        utc(2026, 12, 1), utc(2027, 1, 1), utc(2026, 11, 1), utc(2026, 11, 16, 9))
    long = period_bounds("month", utc(2027, 3, 31, 9), policy)          # February has no 31st
    assert long["previous_start"] == utc(2027, 2, 1) and long["previous_until"] == utc(2027, 3, 1)


# ----------------------------------------------------------------- routes

@pytest.fixture
def client(sqlite_db):
    from app.api import manager
    from app.api_main import app, ensure_roles
    from app.security import create_session

    ensure_roles(sqlite_db)
    tokens = {}
    for name in ("Manager", "Owner", "Operator"):
        user = sqlite_db.scalar(select(User).where(User.username == f"the-{name}"))
        if user is None:
            user = User(username=f"the-{name}", password_hash="x")
            sqlite_db.add(user)
            sqlite_db.flush()
            sqlite_db.add(UserRole(user_id=user.id, role_id=sqlite_db.scalar(select(Role.id).where(Role.name == name))))
        tokens[name] = {"Authorization": f"Bearer {create_session(sqlite_db, user)}"}
    sqlite_db.commit()
    manager.cache.clear()
    before = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: sqlite_db
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.security.short_session", sessionmaker(bind=sqlite_db.get_bind(), expire_on_commit=False))
        yield TestClient(app), tokens
    app.dependency_overrides.clear()
    app.dependency_overrides.update(before)
    manager.cache.clear()


def test_which_lists_follow_the_period(db):
    """The page shows the period filter only where it changes something."""
    from app.services.manager_items import _ask

    def asked(name, period):
        return [str(part.compile(compile_kwargs={"literal_binds": False}).params) + str(part) for part in
                manager_items.KINDS[name].where(_ask(db, period, None, NOW)[0])]
    for name in manager_items.KINDS:
        follows = asked(name, "today") != asked(name, "month")
        assert follows is manager_items.items(db, name, now=NOW)["by_period"] is (name not in manager_items.AS_OF_NOW), name


def test_the_filter_knows_every_site(db):
    everything = manager_view.summary(db, now=NOW)["all_sites"]
    assert [row["id"] for row in everything] == [1] and everything == manager_view.trends(db, now=NOW)["all_sites"]


def test_routes(client):
    http, tokens = client
    get = lambda path, role="Manager": http.get(path, headers=tokens[role])  # noqa: E731
    for role in ("Manager", "Owner"):
        for path in ("/manager/summary", "/manager/summary?period=month&site=1", "/manager/trends?days=90", "/manager/items?kind=no_exit"):
            answer = get(path, role)
            assert answer.status_code == 200, (path, answer.text)
    assert get("/manager/summary", "Operator").status_code == 403
    for path, status in (("/manager/summary?period=yesterday", 422), ("/manager/summary?site=9", 404), ("/manager/trends?days=31", 422),
                         ("/manager/trends?site=9", 404), ("/manager/items?kind=users", 422), ("/manager/items?kind=free&site=9", 404),
                         ("/manager/items?kind=free&page=0", 422), ("/manager/items/free/999999", 404), ("/manager/items/users/1", 422)):
        assert get(path).status_code == status, path


def test_every_look_at_a_plate_is_written_down(client, sqlite_db):
    http, tokens = client
    number = http.get("/manager/items?kind=no_exit", headers=tokens["Manager"]).json()["rows"][0]["id"]
    looks = lambda: list(sqlite_db.scalars(select(AuditLog).where(AuditLog.action == "manager.item_view")))  # noqa: E731
    before = len(looks())
    assert http.get(f"/manager/items/no_exit/{number}", headers=tokens["Owner"]).status_code == 403
    assert len(looks()) == before
    answer = http.get(f"/manager/items/no_exit/{number}", headers=tokens["Manager"])
    assert answer.status_code == 200 and answer.json()["plate"].startswith("TEST") and answer.headers["cache-control"] == "no-store"
    row = looks()[-1]
    assert len(looks()) == before + 1 and (row.actor, row.target_type, row.target_id) == ("the-Manager", "no_exit", str(number))
    assert "TEST" not in row.detail


def test_a_ticket_exit_is_written_the_way_it_is_counted(client, sqlite_db, monkeypatch):
    from app.application.exit_lane import ExitLaneController

    http, tokens = client
    opened = True

    async def submit(self, db, **_more):
        return {"ok": True, "reason": "waiting_passage", "barrier_opened": opened, "session": {"id": 1}}
    monkeypatch.setattr(ExitLaneController, "submit_qr", submit)
    now = datetime.now(timezone.utc)
    counted = lambda: figures.count(sqlite_db, AuditLog, figures.ticket_exits(now, now + timedelta(minutes=5), [2]))  # noqa: E731
    for opened, total in ((True, 1), (False, 1), (True, 2)):
        answer = http.post("/exit/qr-scan", headers=tokens["Operator"], json={"gate_id": 2, "raw_scan": "ticket-code"})
        assert answer.status_code == 200, answer.text
        assert counted() == total
    assert figures.count(sqlite_db, AuditLog, figures.ticket_exits(now, now + timedelta(minutes=5), [1])) == 0


def test_the_photo_comes_with_the_item(sqlite_db, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "shared_media_dir", tmp_path)
    folder = settings.media_dir / "manual"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "one.jpg").write_bytes(b"\xff\xd8photo")
    row = ManualOpenEvent(source="OPERATOR_GATE", plate="TEST001", photo_ref="manual/one.jpg", created_at=at(-400))
    sqlite_db.add(row)
    sqlite_db.flush()
    try:
        assert manager_items.item(sqlite_db, "manual", row.id, now=NOW)["photo"] == "data:image/jpeg;base64,/9hwaG90bw=="
        row.photo_ref = "../secrets/key.jpg"
        assert manager_items.item(sqlite_db, "manual", row.id, now=NOW)["photo"] is None
    finally:
        sqlite_db.rollback()


def test_the_settings_are_checked():
    from pydantic import ValidationError

    from app.schemas import SitePolicyUpdate

    assert SitePolicyUpdate(capacity=0, long_stay_hours=48).capacity == 0
    for wrong in ({"capacity": -1}, {"long_stay_hours": 0}):
        with pytest.raises(ValidationError):
            SitePolicyUpdate(**wrong)


def test_the_migration_adds_both_indexes_and_takes_them_away(tmp_path):
    from alembic import command
    from sqlalchemy import inspect

    from app.migrations.runner import alembic_config, upgrade_to_head

    engine = create_engine(f"sqlite:///{tmp_path / 'site.db'}", poolclass=NullPool)
    new = {"ix_vehicle_captures_created_at", "ix_payment_intents_created_at"}
    names = lambda: {index["name"] for table in ("vehicle_captures", "payment_intents") for index in inspect(engine).get_indexes(table)}  # noqa: E731
    upgrade_to_head(engine)
    assert new <= names()
    command.downgrade(alembic_config(engine), "0029_figures")
    assert not new & names()
    upgrade_to_head(engine)
    assert new <= names()
    engine.dispose()
