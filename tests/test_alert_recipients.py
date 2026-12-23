"""Who receives alerts: a switch for each person, errors that say which row, and SMS errors in plain words."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.db import Base
from app.models import AlertDelivery, ManualOpenEvent
from app.models.subscriptions import NotificationDelivery
from app.services import alerts, outbound, owner_alerts
from app.services.staff_notifications import notify
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

ON = {"channel": "email", "to": "on@example.com", "name": "On"}
OFF = {"channel": "email", "to": "off@example.com", "name": "Off", "enabled": False}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        yield session


def test_a_recipient_saved_before_the_switch_existed_is_on(db):
    saved = alerts.save_alert_settings(db, {"recipients": [ON, OFF]})
    assert [row["enabled"] for row in saved["recipients"]] == [True, False]
    assert alerts.active_recipients({"recipients": [{"channel": "sms", "to": "+255700000001"}]})
    assert alerts.active_recipients(saved) == [saved["recipients"][0]]


def test_a_person_switched_off_gets_nothing(db):
    alerts.save_alert_settings(db, {"recipients": [ON, OFF]})
    event = ManualOpenEvent(source="desktop", command_ok=True, plate="")
    db.add(event)
    db.commit()
    alerts.queue_for_event(db, event)
    assert [row.recipient for row in db.scalars(select(AlertDelivery))] == ["on@example.com"]
    notify(db, kind="TEST", title="Hello")
    assert [row.recipient for row in db.scalars(select(NotificationDelivery))] == ["on@example.com"]
    assert [row["to"] for row in owner_alerts.recipients(db)] == ["on@example.com"]


def test_everybody_off_counts_as_no_recipients(db):
    alerts.save_alert_settings(db, {"recipients": [OFF]})
    event = ManualOpenEvent(source="desktop", command_ok=True, plate="")
    db.add(event)
    db.commit()
    assert alerts.queue_for_event(db, event) == [] and event.alert_status == "NO_RECIPIENTS"


@pytest.mark.parametrize("row, words", [
    ({"channel": "sms", "to": "12"}, "phone number"),
    ({"channel": "sms", "to": ""}, "phone number"),
    ({"channel": "email", "to": "nobody"}, "e-mail address"),
    ({"channel": "webhook", "to": "example.com"}, "https://"),
    ({"channel": "pigeon", "to": "x"}, "SMS, E-mail or Webhook"),
])
def test_a_wrong_row_is_named(db, row, words):
    with pytest.raises(ValueError, match="Recipient 2") as error:
        alerts.save_alert_settings(db, {"recipients": [ON, row]})
    assert words in str(error.value)
    assert alerts.alert_settings(db)["recipients"] == []


def test_switching_the_owner_off_is_reported_to_the_owner(site, monkeypatch):  # noqa: F811
    client, headers = site
    confirmed(client, headers)
    assert client.put("/settings/alerts", headers=headers, json={"recipients": [ON]}).status_code == 200
    told = []
    monkeypatch.setattr(owner_alerts, "tell", lambda _db, _user, what, fields, also_to=(): told.append((what, fields, also_to)))
    off = {**ON, "enabled": False}
    assert client.put("/settings/alerts", headers=headers, json={"recipients": [off]}).status_code == 200
    assert told[0][1] == ["recipients"] and [row["to"] for row in told[0][2]] == ["on@example.com"]


# ---- Africa's Talking, in words

def _sms(monkeypatch, status, body):
    monkeypatch.setattr(settings, "alerts_sms_provider", "africastalking")
    monkeypatch.setattr(settings, "alerts_africastalking_username", "mall")
    monkeypatch.setattr(settings, "alerts_africastalking_api_key", "at-hidden-key")
    monkeypatch.setattr(outbound, "post", lambda *_a, **_k: outbound.Reply(status, body))
    return alerts.send_test("sms", "+255700000001")


def _answer(code, status):
    return json.dumps({"SMSMessageData": {"Message": "x", "Recipients": [{"statusCode": code, "status": status}]}})


@pytest.mark.parametrize("status, body, words", [
    (401, "The supplied authentication is invalid", "user name or API key"),
    (201, _answer(405, "InsufficientBalance"), "credit"),
    (201, _answer(402, "InvalidSenderId"), "Sender name"),
    (201, _answer(403, "InvalidPhoneNumber"), "phone number"),
    (201, _answer(406, "UserInBlacklist"), "blocked"),
    (201, json.dumps({"SMSMessageData": {"Message": "InvalidSenderId", "Recipients": []}}), "Sender name"),
    (500, "oops", "HTTP 500"),
    (201, "<html>", "answer"),
])
def test_sms_errors_say_what_to_correct(monkeypatch, status, body, words):
    result = _sms(monkeypatch, status, body)
    assert result["ok"] is False and words in result["error"]
    assert "at-hidden-key" not in result["error"] and "SMARTPARK_" not in result["error"]


def test_sms_without_an_account_names_the_screen(monkeypatch):
    monkeypatch.setattr(settings, "alerts_sms_provider", "africastalking")
    monkeypatch.setattr(settings, "alerts_africastalking_username", "")
    error = alerts.send_test("sms", "+255700000001")["error"]
    assert "Settings → Integrations → SMS" in error and "SMARTPARK_" not in error


def test_an_accepted_sms_is_reported_as_sent(monkeypatch):
    assert _sms(monkeypatch, 201, _answer(101, "Success"))["ok"] is True
