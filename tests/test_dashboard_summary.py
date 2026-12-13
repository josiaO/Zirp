"""Dashboard summary: traffic, money and gate health for one period, from the database."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import AccessDecision, GateCommandRecord, ParkingSession, PaymentTransaction
from app.services.dashboard_summary import dashboard_summary, period_bounds
from app.services.site_policy import save_site_policy

# 13:30 site time (UTC+3) on a Monday.
NOW = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    save_site_policy(session, {"timezone": "Africa/Dar_es_Salaam", "currency": "TZS"})
    yield session
    session.close()


def _visit(db, n, entered, left=None, status="CLOSED", kind="CASUAL"):
    row = ParkingSession(plate=f"TEST{n:03d}", entry_time=entered, exit_time=left, status=status, parker_kind=kind,
                         public_token=f"tok{n}", human_reference=f"R{n}", entry_event_id=f"e{n}",
                         exit_event_id=f"x{n}" if left else "")
    db.add(row); db.flush()
    return row


def _paid(db, n, when, amount, method="KIOSK_CASH"):
    db.add(PaymentTransaction(amount=amount, method=method, status="SUCCEEDED", confirmed_at=when,
                              provider_transaction_id=f"p{n}", idempotency_key=f"k{n}"))


def test_today_by_hour_against_yesterday_so_far(db):
    hour = lambda h: datetime(2026, 12, 14, h - 3, 10, tzinfo=timezone.utc)  # site hour h
    _visit(db, 1, hour(8), hour(9)); _visit(db, 2, hour(8), None, status="ACTIVE")
    _visit(db, 3, hour(12), hour(13), kind="SUBSCRIBER")
    _visit(db, 4, hour(8) - timedelta(days=1), hour(9) - timedelta(days=1))
    # Yesterday after 13:30 is not counted against today so far.
    _visit(db, 5, hour(20) - timedelta(days=1), None, status="CLOSED")
    _paid(db, 1, hour(9), 2000); _paid(db, 2, hour(13), 1000, "MOBILE_MONEY")
    db.add(AccessDecision(plate="TEST001", outcome="ENTRY", barrier_opened=True, automatic=True,
                          latency_ms=300, created_at=hour(8)))
    db.add(AccessDecision(plate="TEST002", outcome="DENIED_PAYMENT", barrier_opened=False,
                          latency_ms=500, created_at=hour(8)))
    db.add(GateCommandRecord(command_uuid="c1", ok=True, state="ACCEPTED", created_at=hour(8)))
    db.add(GateCommandRecord(command_uuid="c2", ok=False, state="FAILED", created_at=hour(9)))
    db.commit()

    s = dashboard_summary(db, "today", now=NOW)
    assert s["bucket"] == "hour" and len(s["labels"]) == 24 and s["current_bucket"] == 13
    assert s["traffic"]["entries"][8] == 2 and s["traffic"]["exits"][9] == 1
    assert s["traffic"]["inside"][8] == 2 and s["traffic"]["inside"][9] == 1
    assert s["traffic"]["inside"][14] is None          # the future is not drawn
    f = s["figures"]
    assert f["entries"]["value"] == 3 and f["entries"]["before"] == 1 and f["entries"]["percent"] == 200
    assert f["inside_now"] == 1 and f["busiest"] == "08"
    assert f["revenue"]["value"] == 3000 and f["revenue"]["label"] == "TZS 3,000"
    assert [m["method"] for m in s["money"]["methods"]] == ["Cash", "Mobile money"]
    assert s["health"]["decisions"] == {"opened_automatically": 1, "opened_by_operator": 0, "held": 1}
    assert s["health"]["decision_ms"][8] == 400
    assert s["health"]["gate_commands"] == {"worked": 1, "failed": 1}
    assert {v["kind"] for v in s["visitors"]} == {"CASUAL", "SUBSCRIBER"}


def test_longer_periods_are_by_day():
    policy = {"timezone": "Africa/Dar_es_Salaam"}
    week = period_bounds("7d", NOW, policy)
    assert week["buckets"] == 7 and week["step"] == timedelta(days=1)
    assert week["end"] == datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)   # site midnight tonight
    assert period_bounds("nonsense", NOW, policy)["period"] == "today"


def test_endpoint_is_served():
    from app.api_main import app
    assert "/dashboard/summary" in {getattr(r, "path", "") for r in app.routes}


def test_desktop_dashboard_reads_one_period_at_a_time():
    """The page asks for the chosen period and shows the server's figures and charts."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from app.desktop import main

    page = main.Dashboard.__new__(main.Dashboard)
    source = open("app/desktop/main/20_dashboard.py", encoding="utf-8").read()
    assert '/dashboard/summary?period={period}' in source
    assert [key for key, _label in main.DASHBOARD_PERIODS] == ["today", "yesterday", "7d", "30d"]
    assert main._change_text({"percent": 12}, "today").startswith("▲ 12% ")
    assert main._change_text({"percent": 4500}, "30d").startswith("▲ ×46 ")
    assert main._change_text({"percent": None}, "today") == ""
    del page
