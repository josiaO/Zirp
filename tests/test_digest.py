"""The owner digest: the numbers of the reports, at the chosen time, once, and nothing in it that does not belong in an e-mail."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import NotificationDelivery, PaymentTransaction, SiteSetting, StaffNotification
from app.services import alerts, digest, email_sender, modules, site_health, site_reports, staff_notifications
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)
from tests.test_site_reports import NASTY, NOW, TODAY, postgres_db, sqlite_db  # noqa: F401  (fixtures)

OWNER = {"to": "owner@example.com", "name": "Owner", "enabled": True}
MONDAY = date(2026, 12, 14)
DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def _calm(monkeypatch):
    monkeypatch.setattr(site_health, "SERVER", ())
    monkeypatch.setattr(digest, "_not_before", 0.0)


@pytest.fixture(params=["sqlite_db", "postgres_db"])
def db(request):
    session = request.getfixturevalue(request.param)
    yield session
    session.rollback()
    for model in (NotificationDelivery, StaffNotification):
        session.query(model).delete()
    session.query(SiteSetting).filter(SiteSetting.key == digest.KEY).delete()
    session.commit()


def at(hour, minute=0, day=0):
    """A moment of Monday 14 December, by the site's clock."""
    return TODAY + timedelta(days=day, hours=hour, minutes=minute)


def on(db, **changes):
    digest.save(db, {"daily": True, "recipients": [OWNER], **changes}, now=at(0, day=-30))
    db.commit()


def row(made, name):
    return next(cells for table in made["tables"] for cells in table["rows"] if cells[0] == name)


# ----------------------------------------------------------------- the numbers

def test_the_daily_one_says_what_the_daily_close_report_says(db):
    made = digest.content(db, digest.DAILY, MONDAY, NOW)
    report = site_reports.daily_close(db, MONDAY - DAY, now=NOW)
    glance = {cells[0]: cells[1:] for cells in report.sections[0].rows}
    for name in ("Money collected", *digest.GLANCE):
        assert row(made, name)[1:] == [f"TZS {site_reports.text_of(value)}" if isinstance(value, Decimal) else site_reports.text_of(value)
                                       for value in glance[name]], name
    gates = next(part for part in report.sections if part.title == "Entries and exits by gate")
    assert next(table for table in made["tables"] if table["title"] == "Cars by gate")["rows"] == [[site_reports.text_of(value) for value in cells] for cells in gates.rows]
    taken = next(part for part in report.sections if part.title.startswith("Cash taken")).total
    assert [row(made, name)[1] for name in ("Cash taken", "Approved", "Waiting for approval", "Not counted yet")] == [f"TZS {site_reports.text_of(value)}" for value in taken[1:5]]
    assert "Sunday 2026-12-13" in made["title"]


def test_the_weekly_one_is_seven_finished_days(db):
    made = digest.content(db, digest.WEEKLY, MONDAY, NOW)
    by_day = [site_reports.daily_close(db, MONDAY - DAY * back, now=NOW).sections[0].rows[0][1] for back in range(1, 15)]
    assert row(made, "Money collected") == ["Money collected", *(f"TZS {site_reports.text_of(sum(part))}" for part in (by_day[:7], by_day[7:]))]
    assert "Monday 2026-12-07 to Sunday 2026-12-13" in made["title"] and row(made, "Busiest day")


def test_the_difference_is_that_of_the_counts_that_count(db):
    # Counted on Monday: 100 and 5. The correction to 90 waits, so the approved count still stands.
    made = digest.content(db, digest.DAILY, MONDAY + DAY, NOW + DAY)
    total = next(part for part in site_reports.daily_close(db, MONDAY, now=NOW + DAY).sections if part.title.startswith("Counts made")).total
    assert row(made, "Difference in the counts made")[1] == f"TZS {site_reports.text_of(total[4])}" and total[4] < 0
    assert row(digest.content(db, digest.DAILY, MONDAY, NOW), "Difference in the counts made")[1] == "No count was made"


@pytest.mark.parametrize("value, before, said", [(120, 100, "20% more than Monday."), (50, 100, "50% less than Monday."), (100, 100, "About the same as Monday."),
                                                 (5, 0, "Nothing was collected Monday.")])
def test_the_headline(value, before, said):
    assert digest._compared(Decimal(value), Decimal(before), "Monday") == said


def test_no_plate_no_name_nothing_typed_and_no_markup(db):
    for kind in (digest.DAILY, digest.WEEKLY):
        made = digest.content(db, kind, MONDAY + DAY, NOW + DAY)
        text, html = digest.as_text(made), digest.as_html(made)
        for secret in ("TEST001", "typed", "asha", "super", "ten were missing", "Kiosk by the exit"):
            assert secret not in text and secret not in html, secret
        # A gate's name is somebody's words too: shown, but never as markup.
        assert NASTY in text and "<img" not in html and "http://x" not in re.findall(r'href="([^"]*)"', html)
        assert re.findall(r'(?:src|href)="([^"]*)"', html) == [made["link"]] and "<script" not in html


# ---------------------------------------------------------------- the schedule

def test_once_at_the_chosen_time(db):
    on(db, time="07:30")
    assert digest.queue_due(db, at(7, 29)) == 0
    assert digest.queue_due(db, at(7, 30)) == 1
    for later in (at(7, 30), at(12), at(23, 59)):
        assert digest.queue_due(db, later) == 0
    assert digest.queue_due(db, at(7, 30, day=1)) == 1
    assert db.scalar(select(func.count(NotificationDelivery.id))) == 2


def test_the_server_was_off_at_the_time(db):
    on(db, weekly=True, weekday=0)
    assert digest.queue_due(db, at(18, day=1)) == 2                  # Tuesday evening: today's daily one, and Monday's weekly one
    assert set(db.scalars(select(StaffNotification.dedupe_key))) == {"digest:daily:2026-12-15", "digest:weekly:2026-12-14"}
    assert digest.queue_due(db, at(3, day=2)) == 0                   # Wednesday's is not due yet, and Tuesday's went out


def test_a_day_is_not_made_up_for_on_the_next(db):
    on(db)
    assert digest.queue_due(db, at(6, 59, day=1)) == 0


def test_switched_on_in_the_afternoon_begins_the_next_day(db):
    digest.save(db, {"daily": True, "weekly": True, "recipients": [OWNER]}, now=at(15))
    db.commit()
    assert digest.queue_due(db, at(15, 1)) == 0
    assert digest.view(db, at(15, 1))["next"]["daily"].startswith("Tuesday") and digest.view(db, at(15, 1))["next"]["weekly"].startswith("Monday")
    assert digest.queue_due(db, at(7, day=1)) == 1


def test_another_time_on_the_same_day_sends_no_second_one(db):
    on(db)
    assert digest.queue_due(db, at(7)) == 1
    digest.save(db, {"time": "20:00"}, now=at(9))
    db.commit()
    assert digest.queue_due(db, at(20)) == 0


def test_two_servers_send_one(db, monkeypatch):
    on(db)
    real = digest.content

    def slow(session, kind, day, now=None):
        made = real(session, kind, day, now)
        session.add(StaffNotification(kind=staff_notifications.OWNER_DIGEST, title="the other server's", dedupe_key=f"digest:{kind}:{day}"))
        session.commit()
        return made

    monkeypatch.setattr(digest, "content", slow)
    assert digest.queue_due(db, at(7)) == 0
    assert db.scalar(select(func.count(StaffNotification.id))) == 1 and db.scalar(select(func.count(NotificationDelivery.id))) == 0


def test_the_key_stands_once_and_other_notifications_have_none(db):
    db.add_all([StaffNotification(kind="X", title="a"), StaffNotification(kind="X", title="b")])
    db.commit()
    db.add_all([StaffNotification(kind="X", title="a", dedupe_key="k"), StaffNotification(kind="X", title="b", dedupe_key="k")])
    with pytest.raises(IntegrityError):
        db.commit()


@pytest.mark.parametrize("why", ["off", "nobody", "paused", "module"])
def test_nothing_is_sent(db, monkeypatch, why):
    on(db)
    if why == "module":
        monkeypatch.setattr(modules, "is_enabled", lambda *_a: False)
    else:
        digest.save(db, {"off": {"daily": False}, "nobody": {"recipients": []}, "paused": {"recipients": [{**OWNER, "enabled": False}]}}[why], now=at(1))
        db.commit()
    assert digest.queue_due(db, at(8)) == 0 and db.scalar(select(func.count(StaffNotification.id))) == 0


def test_a_failure_waits_minutes_not_seconds(monkeypatch):
    calls = []
    monkeypatch.setattr(digest, "queue_due", lambda _db: calls.append(1) or 1 / 0)
    with pytest.raises(ZeroDivisionError):
        digest.queue_due_once()
    assert digest.queue_due_once() == 0 and len(calls) == 1


# ------------------------------------------------------------------- the queue

def test_it_goes_out_as_text_and_tables_and_staff_do_not_see_it(db, monkeypatch):
    sent = []
    monkeypatch.setattr(email_sender, "send", lambda *a, **k: sent.append((a, k)) or "sent")
    on(db)
    digest.queue_due(db, at(7))
    assert staff_notifications.deliver_due(db, now=at(7)) == {"sent": 1, "retry": 0, "dead": 0}
    (to, subject, text, _photo), more = sent[0]
    assert to == OWNER["to"] and subject.startswith("Zirp daily summary") and "collected" in text and "<table" in more["html"] and more["reference"]
    assert staff_notifications.list_notifications(db) == []
    assert "sent to 1 of 1" in digest.view(db, at(8))["last"]


def test_an_internet_link_that_is_down_all_morning_costs_nothing(db):
    on(db)
    digest.queue_due(db, at(7))

    def down(*_a):
        raise alerts.AlertSendError("no internet")

    now = at(7)
    while now < at(12):
        staff_notifications.deliver_due(db, now=now, sender=down)
        now += timedelta(minutes=5)
    waiting = db.scalar(select(NotificationDelivery))
    assert waiting.status == staff_notifications.RETRY and waiting.attempts >= int(settings.alerts_max_attempts)
    assert "still trying" in digest.view(db, at(12))["last"] and "no internet" in digest.view(db, at(12))["last"]
    assert staff_notifications.deliver_due(db, now=at(13), sender=lambda *_a: "sent")["sent"] == 1
    # A day later it is not worth sending any more.
    waiting.status = staff_notifications.RETRY
    db.commit()
    assert staff_notifications.deliver_due(db, now=at(9, day=1), sender=down)["dead"] == 1


def test_both_ways_of_sending_carry_the_tables(monkeypatch):
    messages, bodies = [], []

    class Server:
        def __init__(self, *_a, **_k): pass
        def __enter__(self): return self
        def __exit__(self, *_a): return None
        def send_message(self, message): messages.append(message)

    class Answer:
        status_code = 200
        def json(self): return {"id": "1"}

    monkeypatch.setattr(email_sender.smtplib, "SMTP", Server)
    monkeypatch.setattr("httpx.post", lambda _url, json, **_k: bodies.append(json) or Answer())
    for name, value in {"alerts_smtp_host": "mail.example.com", "alerts_smtp_security": "none", "alerts_smtp_username": "", "alerts_smtp_from": "p@example.com",
                        "alerts_resend_api_key": "re_test"}.items():
        monkeypatch.setattr(settings, name, value)
    for provider in ("smtp", "resend"):
        monkeypatch.setattr(settings, "alerts_email_provider", provider)
        email_sender.send("o@example.com", "s", "words", html="<table></table>")
        email_sender.send("o@example.com", "s", "words")
    assert [part.get_content_type() for part in messages[0].iter_parts()] == ["text/plain", "text/html"] and not messages[1].is_multipart()
    assert bodies[0]["html"] == "<table></table>" and bodies[0]["text"] == "words" and "html" not in bodies[1]


# ---------------------------------------------------------------- the settings

@pytest.mark.parametrize("wrong", ["nobody", "a@example.com,b@example.com", "a@example.com\nBcc: b@example.com", "<a@example.com>"])
def test_one_address_a_line(sqlite_db, wrong):  # noqa: F811
    with pytest.raises(ValueError, match="Recipient 1"):
        digest.save(sqlite_db, {"recipients": [{"to": wrong}]})
    sqlite_db.rollback()


@pytest.mark.parametrize("typed, kept", [("http://parking:3000/admin", "http://parking:3000"), (" https://office.example.com/ ", "https://office.example.com"), ("", "")])
def test_the_link(sqlite_db, typed, kept):  # noqa: F811
    digest.save(sqlite_db, {"link": typed})
    cfg = digest.read(sqlite_db)
    assert cfg["link"] == kept and digest.link(cfg).endswith("/admin") and digest.link(cfg).startswith(kept or "http://")
    sqlite_db.rollback()


@pytest.mark.parametrize("wrong", ["javascript:alert(1)", "http://user:pw@host", 'http://x"><b>', "parking"])
def test_a_link_that_is_none(sqlite_db, wrong):  # noqa: F811
    with pytest.raises(ValueError, match="back office"):
        digest.save(sqlite_db, {"link": wrong})
    sqlite_db.rollback()


def test_the_routes(site, monkeypatch):  # noqa: F811
    client, headers = site
    sent = []
    monkeypatch.setattr(alerts, "send_email", lambda to, subject, text, **more: sent.append((to, subject, text, more)))
    assert client.get("/settings/digest").status_code == 401
    assert client.get("/settings/digest", headers=headers).json()["daily"] is False
    confirmed(client, headers)
    assert client.post("/settings/digest/sample", headers=headers, json={}).status_code == 400
    for wrong in ({"time": "25:00"}, {"weekday": 7}, {"recipients": [{"to": "x"}]}, {"daily_since": "2020-01-01"}):
        assert client.patch("/settings/digest", headers=headers, json=wrong).status_code == 422, wrong
    saved = client.patch("/settings/digest", headers=headers, json={"daily": True, "time": "06:15", "recipients": [OWNER]}).json()
    assert saved["time"] == "06:15" and saved["recipients"][0]["to"] == OWNER["to"] and "06:15" in saved["next"]["daily"]
    # Only to somebody on the saved list: the sample holds real money.
    assert client.post("/settings/digest/sample", headers=headers, json={"to": "other@example.com"}).status_code == 400 and not sent
    assert client.post("/settings/digest/sample", headers=headers, json={"to": OWNER["to"]}).json()["ok"] is True
    to, subject, text, more = sent[0]
    assert to == OWNER["to"] and subject.startswith("Sample: Zirp daily summary") and "Manager view" in text and "<table" in more["html"]


def test_a_refused_sample_is_said(site, monkeypatch):  # noqa: F811
    client, headers = site
    confirmed(client, headers)
    client.patch("/settings/digest", headers=headers, json={"weekly": True, "recipients": [OWNER]})

    def refuse(*_a, **_k):
        raise alerts.AlertSendError("The mail server refused the address.")

    monkeypatch.setattr(alerts, "send_email", refuse)
    answer = client.post("/settings/digest/sample", headers=headers, json={}).json()
    assert answer["ok"] is False and "refused the address" in answer["error"]
