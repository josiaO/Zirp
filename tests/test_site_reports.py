"""The daily-close and monthly reports: every table adds up to the same total, to the cent, on both databases and in every form."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.db import Base
from app.models import Gate, KioskDevice, ManualOpenEvent, ParkingSession, PaymentTransaction, Role, Site, User, UserRole
from app.services import backup_check, cash_close, database_dump, figures, manager_view, report_pdf, reports_desk, site_reports
from app.services.site_policy import save_site_policy
from tests.test_figures import paid, visit

NOW = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)      # Monday, 13:30 at the site
TODAY = datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
NASTY = '=HYPERLINK("http://x") <b>&</b> <img src="http://10.0.0.1/x">'


def fill(db):
    from app.api_main import ensure_roles

    ensure_roles(db)
    save_site_policy(db, {"timezone": "Africa/Dar_es_Salaam", "currency": "TZS"})
    if db.get(Site, 1) is None:
        db.add(Site(id=1, name="Site", currency="TZS"))
        db.flush()
    db.add_all([Gate(id=1, name="North", site_id=1), Gate(id=2, name=NASTY, site_id=1)])
    people = {}
    for name, role in (("asha", "Operator"), (NASTY, "Operator"), ("super", "Supervisor"), ("boss", "Admin"), ("kiosk-account", "Kiosk Cash Device")):
        user = people[name] = User(username=name, password_hash="x")
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=db.scalar(select(Role.id).where(Role.name == role))))
    db.add(KioskDevice(device_id="K-1", site_id=1, name="Kiosk by the exit", user_id=people["kiosk-account"].id))
    db.flush()
    n = 0
    for day in range(0, 45):                    # back into October
        for hour in (0, 9, 23.99):
            when = TODAY - DAY * day + HOUR * hour
            if when > NOW:
                continue
            n += 1
            gate = 1 + n % 2
            row = visit(db, n, when - 2 * HOUR, when, entry_gate_id=gate, exit_gate_id=3 - gate, amount_due=1000 if n % 5 else 0, amount_paid=1000 if n % 5 else 0,
                        parker_kind="CASUAL" if n % 4 else "SUBSCRIBER")
            how = ({"method": "OPERATOR_CASH", "operator_id": people["asha"].id}, {"method": "DESK_CASH", "provider_id": "desk", "operator_id": people[NASTY].id},
                   {"method": "KIOSK_CASH", "provider_id": "kiosk_cash", "operator_id": people["kiosk-account"].id, "extra": {"device_id": "K-1", "note_value": 2000}},
                   {"method": "MOBILE_MONEY", "provider_id": "clickpesa"}, {"method": "SOMETHING_NEW"})[n % 5]
            paid(db, n, when, f"{1000 + n}.{n % 100:02d}", session_id=row.id, **how)
    paid(db, 900, TODAY + 3 * HOUR, 50000, "DESK_BANK", provider_id="desk", operator_id=people["asha"].id, extra={"kind": "SUBSCRIPTION"})
    paid(db, 901, TODAY + 3 * HOUR, 7777, "MOBILE_SIMULATED", provider_id="simulated", is_test=True)
    visit(db, 950, TODAY + 2 * HOUR, status="ACTIVE", entry_gate_id=1)
    db.add(ManualOpenEvent(source="OPERATOR_GATE", gate_id=1, site_id=1, operator_name="asha", reason="TEST001 typed", plate="TEST001", created_at=TODAY + HOUR))
    db.commit()
    # Counted: asha's cash approved, then corrected and waiting; the other one's waits; the kiosk's is not counted.
    first = cash_close.count(db, people["asha"], 100, now=TODAY + 10 * HOUR)
    cash_close.approve(db, people["super"], first.id, now=TODAY + 11 * HOUR)
    cash_close.correct(db, people["super"], first.id, 90, "ten were missing", now=TODAY + 12 * HOUR)
    cash_close.count(db, people[NASTY], 5, now=TODAY + 10 * HOUR)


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


def part(report, title):
    return next(section for section in report.sections if section.title == title)


def by_hand(db, start, end):
    """The truth, added up here one payment and one visit at a time."""
    aware = lambda when: when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)  # noqa: E731
    money = [row for row in db.scalars(select(PaymentTransaction)) if not row.is_test and start <= aware(row.confirmed_at) < end]
    visits = list(db.scalars(select(ParkingSession)))
    return (sum((Decimal(str(row.amount)) for row in money), Decimal(0)), len(money), sum(start <= aware(row.entry_time) < end for row in visits),
            sum(row.exit_time is not None and start <= aware(row.exit_time) < end for row in visits),
            sum((Decimal(str(row.amount)) for row in money if figures.method_name(row.method) == figures.CASH), Decimal(0)))


MONEY = ("Money by method", "Money by who took it", "Money by entry gate")


@pytest.mark.parametrize("kind,chosen,start,end", [
    ("day", None, TODAY, TODAY + DAY), ("day", date(2026, 12, 10), TODAY - 4 * DAY, TODAY - 3 * DAY),
    ("month", None, datetime(2026, 11, 30, 21, tzinfo=timezone.utc), datetime(2026, 12, 31, 21, tzinfo=timezone.utc)),
    ("month", "2026-11", datetime(2026, 10, 31, 21, tzinfo=timezone.utc), datetime(2026, 11, 30, 21, tzinfo=timezone.utc))])
def test_every_table_adds_up_to_the_same_total(db, kind, chosen, start, end):
    amount, payments, entries, exits, cash = by_hand(db, start, end)
    assert amount and payments
    report = (site_reports.daily_close if kind == "day" else site_reports.monthly)(db, chosen, now=NOW)
    glance = {row[0]: row[1] for row in part(report, "At a glance").rows}
    assert (glance["Money collected"], glance["Payments"], glance["Cars entered"], glance["Cars exited"]) == (amount, payments, entries, exits)
    for title in MONEY:
        section = part(report, title)
        assert section.total == ["Total", payments, amount], title
        assert sum(row[2] for row in section.rows) == amount
    assert part(report, "Entries and exits by gate").total == ["Total", entries, exits]
    assert part(report, "Who parked").total == ["Total", entries]
    taken = part(report, "Cash taken, and where it stands now")
    assert taken.total[1] == cash == next(row[2] for row in part(report, "Money by method").rows if row[0] == "Cash")
    assert all(row[1] == row[2] + row[3] + row[4] for row in (*taken.rows, taken.total))
    if kind == "month":
        days = part(report, "Day by day")
        assert days.total == ["Total", entries, exits, None, payments, amount]
        assert len(days.rows) == (14 if chosen is None else 30)         # no empty days still to come
        assert part(report, "Subscriptions").rows[0][1:] == ([1, Decimal(50000)] if chosen is None else [0, Decimal(0)])
    # The dashboard and the Manager view read the same numbers.
    if kind == "day" and chosen is None:
        seen = manager_view.summary(db, "today", now=NOW)
        assert seen["money"]["period"]["value"] == float(amount) and seen["traffic"]["entries"]["value"] == entries
        assert [row["name"] for row in seen["traffic"]["gates"]] == [row[0] for row in part(report, "Entries and exits by gate").rows]
    # And the file says what the screen says.
    rows = list(csv.reader(io.StringIO(site_reports.as_csv(report).decode("utf-8-sig"))))
    for title in MONEY:
        at = rows.index([title])
        total = next(row for row in rows[at:] if row and row[0] == "Total")
        assert Decimal(total[2]) == amount
    shown = next(section for section in site_reports.as_screen(report)["sections"] if section["title"] == MONEY[0])
    assert shown["total"][2] == site_reports.text_of(amount)


def test_what_became_of_the_cash(db):
    report = site_reports.daily_close(db, now=NOW)
    rows = {row[0]: row[1:] for row in part(report, "Cash taken, and where it stands now").rows}
    for who, place in (("asha", 1), (NASTY, 2), ("Kiosk by the exit", 3)):
        if who in rows:
            assert rows[who][place] == rows[who][0] and sum(rows[who][1:]) == rows[who][0]
    counts = part(report, "Counts made on this day")
    status = {(row[0], row[3]): row[5] for row in counts.rows}
    assert status == {("asha", Decimal(100)): "Approved", ("asha", Decimal(90)): "Correction, waiting for approval", (NASTY, Decimal(5)): "Waiting for approval"}
    assert counts.total[3] == Decimal(105)              # the approved count until its correction is approved
    assert counts.total[4] == counts.total[3] - counts.total[2]
    month = part(site_reports.monthly(db, now=NOW), "Daily closes of the month")
    assert month.total == ["Total", 2, counts.total[2], counts.total[3], counts.total[4], 1]


def test_a_running_period_is_compared_up_to_the_same_time(sqlite_db):
    glance = part(site_reports.daily_close(sqlite_db, now=NOW), "At a glance")
    week_ago = by_hand(sqlite_db, TODAY - 7 * DAY, NOW - 7 * DAY)
    assert glance.rows[0][2] == week_ago[0] and "still running" in glance.note
    whole = part(site_reports.daily_close(sqlite_db, date(2026, 12, 10), now=NOW), "At a glance")
    assert whole.rows[0][2] == by_hand(sqlite_db, TODAY - 11 * DAY, TODAY - 10 * DAY)[0] and not whole.note
    # All of November against the October we have.
    november = part(site_reports.monthly(sqlite_db, "2026-11", now=NOW), "At a glance")
    assert november.rows[0][2] == by_hand(sqlite_db, datetime(2026, 9, 30, 21, tzinfo=timezone.utc), datetime(2026, 10, 31, 21, tzinfo=timezone.utc))[0]


@pytest.mark.parametrize("make,value", [("daily_close", date(2026, 12, 15)), ("daily_close", date.min), ("daily_close", date.max), ("monthly", "2027-01"),
                                        ("monthly", "2026-13"), ("monthly", "x"), ("monthly", "0001-01"), ("monthly", "9999-12")])
def test_a_period_that_does_not_exist(sqlite_db, make, value):
    with pytest.raises(site_reports.BadPeriod):
        getattr(site_reports, make)(sqlite_db, value, now=NOW)


def test_no_plate_and_nothing_typed_is_in_a_report(sqlite_db):
    for report in (site_reports.daily_close(sqlite_db, now=NOW), site_reports.monthly(sqlite_db, now=NOW)):
        text = site_reports.as_csv(report).decode() + str(site_reports.as_screen(report))
        assert "TEST" not in text and "ten were missing" not in text and "typed" not in text


def test_a_name_never_becomes_a_formula(sqlite_db):
    for line in csv.reader(io.StringIO(site_reports.as_csv(site_reports.daily_close(sqlite_db, now=NOW)).decode("utf-8-sig"))):
        assert not any(cell[:1] in ("=", "+", "@") for cell in line)
    sheet = reports_desk.report_by_id(reports_desk.report_summary(sqlite_db, TODAY - 9 * DAY, NOW), "operators")
    assert "'=HYPERLINK" in reports_desk.table_csv(sheet)
    assert site_reports.safe_cell(-5) == -5 and site_reports.safe_cell("") == ""


# -------------------------------------------------------------------- PDF

def words(pdf: bytes) -> str:
    """What the pages say."""
    return re.sub(r"\\([()\\])", r"\1", " ".join(re.findall(r"\(((?:[^()\\]|\\.)*)\) Tj", pdf.decode("latin-1"))))


@pytest.fixture
def readable(monkeypatch, tmp_path):
    """The PDF's own font and nothing packed, so that the words can be read back from the file."""
    monkeypatch.setenv("WINDIR", str(tmp_path))
    monkeypatch.setattr("reportlab.rl_config.pageCompression", 0)
    report_pdf._fonts.cache_clear()
    yield
    report_pdf._fonts.cache_clear()


@pytest.mark.parametrize("make", ["daily_close", "monthly"])
def test_the_pdf_has_the_totals_and_runs_nothing(sqlite_db, readable, make):
    report = getattr(site_reports, make)(sqlite_db, now=NOW)
    pdf = report_pdf.as_pdf(report)
    text = words(pdf)
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    assert site_reports.text_of(part(report, MONEY[0]).total[2]) in text and "Page 1 of" in text and "Page 2 of" in text
    assert "<imgsrc=" in text.replace(" ", "") and "HYPERLINK" in text      # a name is only letters
    assert b"/URI" not in pdf and b"/JavaScript" not in pdf and b"/Subtype /Image" not in pdf


def test_a_long_list_is_cut_in_the_pdf_and_says_so(readable):
    section = site_reports.Section("Payments", ["When", "Amount"], [["x", Decimal(1)]] * (report_pdf.ROWS + 5))
    pdf = report_pdf.as_pdf(site_reports.Report("payments", "Payments", "Site", "now", "x", "now", "TZS", [section]))
    assert "Only the first 1,000 of 1,005 rows" in words(pdf)


def test_every_letter_can_be_printed():
    names = "Žofia Đặng Мария Νίκος ağa \u202e\x00\ud800"
    section = site_reports.Section(names, ["Who"], [[names]])
    assert report_pdf.as_pdf(site_reports.Report("x", names, names, names, "x", names, "TZS", [section])).startswith(b"%PDF-")


# ---------------------------------------------------------------- filters

def test_the_filters_split_the_whole(db):
    span = (TODAY - 40 * DAY, NOW)
    whole = reports_desk.report_summary(db, *span)
    assert whole["filters"] == "" and whole["collected"] and whole["exits"]
    keys = [row["key"] for row in reports_desk.options(db, site_reports=True)["people"]]
    assert len(keys) == 6                               # four people, one kiosk without its account, nobody
    for name, choices in (("method", reports_desk.METHODS), ("taker", keys)):
        parts = [reports_desk.report_summary(db, *span, **{name: choice}) for choice in choices]
        assert sum(Decimal(str(one["collected"])) for one in parts) == Decimal(str(whole["collected"]))
        assert sum(one["payments_total"] for one in parts) == whole["payments_total"]
        assert all(one["entries"] == whole["entries"] for one in parts)             # money only
    gates = [reports_desk.report_summary(db, *span, gate=gate) for gate in (1, 2)]
    for name in ("entries", "exits", "still_inside"):
        assert sum(one[name] for one in gates) == whole[name]
    assert sum(Decimal(str(one["collected"])) for one in gates) == Decimal(str(whole["collected"])) - 50000        # sold without a visit
    both = reports_desk.report_summary(db, *span, gate=1, method="Cash", taker="kiosk:1")
    truth = [row for row in db.scalars(select(PaymentTransaction).where(PaymentTransaction.provider_id == "kiosk_cash"))
             if db.get(ParkingSession, row.session_id).entry_gate_id == 1
             and span[0] <= (row.confirmed_at if row.confirmed_at.tzinfo else row.confirmed_at.replace(tzinfo=timezone.utc)) < span[1]]
    assert Decimal(str(both["collected"])) == sum(Decimal(str(row.amount)) for row in truth) and truth
    assert both["filters"] == "Gate: North · Taken by: Kiosk by the exit · Method: Cash"
    for sheet in ("payments", "daily", "operators"):
        rows = reports_desk.report_by_id(both, sheet)["rows"]
        assert sum(Decimal(str(row["amount"])) for row in rows) == Decimal(str(both["collected"])), sheet
        assert both["filters"] in reports_desk.table_csv(reports_desk.report_by_id(both, sheet))
    assert "do not apply" in reports_desk.report_by_id(both, "seasons")["note"]


@pytest.mark.parametrize("more", [{"site": 9}, {"gate": 9}, {"taker": "person:999"}, {"taker": "person:x"}, {"taker": "x"}, {"method": "Shells"}])
def test_a_filter_that_does_not_exist(sqlite_db, more):
    if "site" in more:
        sqlite_db.add(Site(id=2, name="Second", currency="TZS"))
        sqlite_db.flush()
    try:
        with pytest.raises(reports_desk.UnknownChoice):
            reports_desk.report_summary(sqlite_db, TODAY, NOW, **more)
    finally:
        sqlite_db.rollback()


@pytest.mark.parametrize("kind", ["overview", "payments", "outstanding", "daily", "operators", "accuracy", "exceptions", "seasons"])
def test_every_list_can_be_a_pdf(sqlite_db, kind):
    found = reports_desk.report_summary(sqlite_db, TODAY, NOW)
    assert report_pdf.as_pdf(reports_desk.as_report(sqlite_db, found, reports_desk.report_by_id(found, kind))).startswith(b"%PDF-")


# ----------------------------------------------------------------- routes

def test_who_reads_what(sqlite_db):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from app.api_main import app
    from app.db import get_db
    from app.security import current_user
    held = {"now": ""}
    app.dependency_overrides[get_db] = lambda: sqlite_db
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(
        id=1, username="x", must_change_password=False, roles=[SimpleNamespace(role=SimpleNamespace(permissions=lambda: set(held["now"].split())))])
    client = TestClient(app)
    try:
        for may, site_report, lists in (("reports.view", 200, 200), ("cash.approve payments.view", 200, 200), ("*", 200, 200),
                                        ("payments.view payments.create", 403, 200), ("sessions.view", 403, 403)):
            held["now"] = may
            for path in ("/reports/daily-close?day=2026-12-10", "/reports/monthly?month=2026-11"):
                assert client.get(path).status_code == site_report, (may, path)
            for path in ("/reports/options", "/reports/summary", "/reports/export.csv", "/reports/export.pdf"):
                assert client.get(path).status_code == lists, (may, path)
            if lists == 200:
                assert client.get("/reports/options").json()["site_reports"] is (site_report == 200)
        held["now"] = "reports.view"
        pdf, table = (client.get(f"/reports/monthly?month=2026-11&format={form}") for form in ("pdf", "csv"))
        assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF-")
        assert pdf.headers["content-disposition"] == 'attachment; filename="zirp-monthly-2026-11.pdf"'
        assert table.headers["content-type"].startswith("text/csv") and "Day by day" in table.text
        for path, status in (("/reports/monthly?month=2026-13", 400), ("/reports/daily-close?day=2099-01-01", 400), ("/reports/daily-close?day=x", 422),
                             ("/reports/monthly?format=exe", 422), ("/reports/summary?gate=99", 404), ("/reports/export.pdf?kind=x", 404)):
            assert client.get(path).status_code == status, path
    finally:
        app.dependency_overrides.clear()
