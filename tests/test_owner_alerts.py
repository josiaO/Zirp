"""The owner hears about the changes a thief would make first, without any secret in the message."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import NotificationDelivery, Role, StaffNotification, User, UserRole
from app.services import alerts, owner_alerts, staff_notifications
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

OWNER = {"channel": "email", "to": "owner@example.com", "name": "Owner"}
THIEF = {"channel": "email", "to": "thief@example.com", "name": "Me"}
KEYS = ("payments_mobile_provider", "clickpesa_client_id", "clickpesa_api_key", "clickpesa_checksum_key",
        "clickpesa_base_url", "clickpesa_live_enabled", "payments_live_provider_confirmed", "public_base_url", "alerts_smtp_password")


@pytest.fixture()
def owned(site, monkeypatch, tmp_path):  # noqa: F811
    """A site whose owner receives alerts, and a way to read what was queued."""
    import app.db

    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    before = {key: getattr(settings, key) for key in KEYS}
    settings.clickpesa_live_enabled = settings.payments_live_provider_confirmed = False
    settings.clickpesa_base_url = ""
    client, headers = site
    with app.db.SessionLocal() as db:
        alerts.save_alert_settings(db, {"enabled": True, "recipients": [OWNER]})

    def queued():
        with app.db.SessionLocal() as db:
            rows = db.execute(select(NotificationDelivery.recipient, NotificationDelivery.text)
                              .join(StaffNotification, StaffNotification.id == NotificationDelivery.notification_id)
                              .where(StaffNotification.kind == owner_alerts.SECURITY).order_by(NotificationDelivery.id)).all()
            return [tuple(row) for row in rows]

    yield client, {**headers, "X-Zirp-Machine": "OFFICE-1"}, queued
    for key, value in before.items():
        setattr(settings, key, value)


def test_a_payment_key_change_names_everything_but_the_key(owned):
    client, headers, queued = owned
    assert client.patch("/settings/payments", headers=headers, json={"clickpesa_api_key": "very-secret-key"}).status_code == 200
    (to, text), = queued()
    assert to == "owner@example.com"
    for part in ("mobile-money settings changed", "clickpesa_api_key", "admin", "OFFICE-1", "When: "):
        assert part in text
    assert "very-secret-key" not in text
    # Saving the same again changes nothing and says nothing.
    client.patch("/settings/payments", headers=headers, json={"clickpesa_api_key": "very-secret-key"})
    assert len(queued()) == 1


def test_real_money_is_named(owned):
    client, headers, queued = owned
    change = {"clickpesa_live_enabled": True}
    detail = client.patch("/settings/payments", headers=headers, json=change).json()["detail"]
    assert queued() == []
    client.patch("/settings/payments", headers=headers,
                 json={**change, "confirm_live": {key: detail[key] for key in ("provider", "webhook_url")}})
    assert "REAL MONEY switched on" in queued()[0][1]


def test_removed_recipients_hear_it_and_switching_alerts_off_does_not_silence_it(owned):
    client, headers, queued = owned
    assert client.put("/settings/alerts", headers=headers, json={"enabled": False, "recipients": [THIEF]}).status_code == 200
    sent = queued()
    assert {to for to, _text in sent} == {"owner@example.com", "thief@example.com"}
    assert "recipients, enabled" in sent[0][1]
    client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_password": "mail-pass"}})
    last = queued()[-1]
    assert last[0] == "thief@example.com" and "alerts_smtp_password" in last[1] and "mail-pass" not in last[1]


def test_users_and_kiosks(owned):
    client, headers, queued = owned
    new = {"password": "long-enough-1", "full_name": "", "status": "ACTIVE"}
    assert client.post("/users", headers=headers, json={**new, "username": "clerk", "roles": ["Operator"]}).status_code == 200
    assert queued() == []                               # an ordinary user is not news
    boss = client.post("/users", headers=headers, json={**new, "username": "boss2", "roles": ["Admin"]}).json()
    clerk = next(u for u in client.get("/users", headers=headers).json() if u["username"] == "clerk")
    client.patch(f"/users/{clerk['id']}", headers=headers, json={"full_name": "Clerk"})
    client.patch(f"/users/{clerk['id']}", headers=headers, json={"roles": ["Admin"]})
    client.patch(f"/users/{boss['id']}", headers=headers, json={"password": "another-long-1"})
    client.delete(f"/users/{boss['id']}", headers=headers)
    client.post("/kiosk-devices", headers=headers, json={"name": "Exit"})
    texts = [text for _to, text in queued()]
    expected = ['new administrator "boss2" added', 'roles of "clerk" changed', 'sign-in of administrator "boss2" changed',
                'administrator "boss2" deleted', 'kiosk "Exit" added']
    assert len(texts) == len(expected) and all(part in text for part, text in zip(expected, texts)), texts
    assert "long-1" not in "".join(texts)


def test_the_barrier_switch(owned):
    client, headers, queued = owned
    assert client.patch("/developer/settings", headers=headers, json={"developer_mode": True}).status_code == 200
    assert queued() == []
    client.patch("/developer/settings", headers=headers, json={"gate_opening_enabled": False})
    client.patch("/developer/settings", headers=headers, json={"gate_opening_enabled": True})
    assert ["switched off" in t for _to, t in queued()] == [True, False]


def test_repeated_wrong_passwords_are_reported_once(owned):
    client, headers, queued = owned
    for _ in range(5):
        client.post("/auth/confirm", headers=headers, json={"password": "guess-guess"})
    (_to, text), = queued()
    assert "wrong passwords" in text and "guess-guess" not in text


def test_a_failing_alert_never_undoes_the_change(owned, monkeypatch):
    client, headers, queued = owned

    def broken(*_args, **_kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(staff_notifications, "notify", broken)
    assert client.patch("/settings/payments", headers=headers, json={"clickpesa_client_id": "id-9"}).status_code == 200
    assert settings.clickpesa_client_id == "id-9" and queued() == []


def test_it_goes_out_through_the_ordinary_channels(owned, monkeypatch):
    import app.db

    client, headers, _queued = owned
    client.patch("/settings/payments", headers=headers, json={"clickpesa_client_id": "id-10"})
    sent = []
    monkeypatch.setattr(alerts, "send_email", lambda to, subject, text, *a, **k: sent.append((to, subject)) or "m1")
    with app.db.SessionLocal() as db:
        assert staff_notifications.deliver_due(db)["sent"] == 1
    assert sent[0][0] == "owner@example.com" and sent[0][1].startswith("Zirp security: mobile-money")
