"""Protected changes need the password typed again; real money needs a second yes."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from sqlalchemy import select, update

from app.config import settings
from app.models import AuditLog, AuthSession, Role, User, UserRole
from app.security import hash_password
from app.services import step_up
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

PAYMENT_KEYS = ("payments_mobile_provider", "clickpesa_client_id", "clickpesa_api_key", "clickpesa_checksum_key",
                "clickpesa_base_url", "clickpesa_live_enabled", "payments_live_provider_confirmed", "public_base_url")


@pytest.fixture()
def fresh(site, monkeypatch, tmp_path):  # noqa: F811
    """A sign-in that has not confirmed its password (the shared fixture's has)."""
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    before = {key: getattr(settings, key) for key in PAYMENT_KEYS}
    client, _ = site
    token = client.post("/auth/login", json={"username": "admin", "password": "correct-horse"}).json()["token"]
    yield client, {"Authorization": f"Bearer {token}"}
    for key, value in before.items():
        setattr(settings, key, value)


def session():
    import app.db

    return app.db.SessionLocal()


PROTECTED = [
    ("patch", "/settings/payments", {"clickpesa_api_key": "new-key"}),
    ("put", "/settings/alerts", {"recipients": []}),
    ("post", "/settings/public-access/lock", {}),
    ("patch", "/settings/digest", {"daily": True}),
    ("post", "/settings/digest/sample", {}),
    ("post", "/settings/alerts/test", {"channel": "email", "to": "owner@example.com"}),
    ("patch", "/settings/control", {"changes": {"alerts_smtp_password": "x"}}),
    ("patch", "/settings/control", {"changes": {"gate_physical_control_enabled": True}}),
    ("patch", "/settings/control", {"changes": {"alerts_smtp_host": "mail.example.com"}}),
    ("post", "/settings/control/test", {"group": "email", "to": "owner@example.com"}),
    ("patch", "/settings/site", {"public_base_url": "https://pay.example.com"}),
    ("post", "/users", {"username": "new", "password": "long-enough-1", "roles": ["Admin"]}),
    ("patch", "/users/1", {"roles": ["Admin"]}),
    ("delete", "/users/99", None),
    ("post", "/kiosk-devices", {"name": "Exit"}),
    ("post", "/kiosk-cash/pairing/none/approve", {}),
]


@pytest.mark.parametrize("method,path,body", PROTECTED)
def test_protected_changes_are_refused_without_the_password(fresh, method, path, body):
    client, headers = fresh
    reply = client.request(method.upper(), path, headers=headers, json=body)
    assert reply.status_code == 403, reply.text
    assert reply.json()["detail"]["code"] == "reauth_required"


def test_everyday_settings_do_not_ask(fresh):
    client, headers = fresh
    assert client.patch("/settings/control", headers=headers, json={"changes": {"detect_fps": 9}}).status_code == 200
    assert client.patch("/settings/control", headers=headers, json={"changes": {"detect_fps": None}}).status_code == 200
    assert client.patch("/settings/site", headers=headers, json={"currency": "TZS", "public_base_url": ""}).status_code == 200


def test_the_password_opens_a_five_minute_window_for_this_sign_in_only(fresh):
    client, headers = fresh
    other = {"Authorization": "Bearer " + client.post(
        "/auth/login", json={"username": "admin", "password": "correct-horse"}).json()["token"]}
    change = {"json": {"payments_mobile_provider": "simulated"}}
    confirmed(client, headers)
    assert client.patch("/settings/payments", headers=headers, **change).status_code == 200
    assert client.patch("/settings/payments", headers=other, **change).status_code == 403
    for age in (step_up.WINDOW + timedelta(seconds=1), timedelta(minutes=-10)):       # too old; clock set back
        with session() as db:
            db.execute(update(AuthSession).values(confirmed_at=datetime.now(timezone.utc) - age))
            db.commit()
        assert client.patch("/settings/payments", headers=headers, **change).status_code == 403


def test_a_wrong_password_is_not_a_sign_out_and_is_limited(fresh):
    client, headers = fresh
    for _ in range(5):
        reply = client.post("/auth/confirm", headers=headers, json={"password": "nope"})
        assert (reply.status_code, reply.json()["detail"]["code"]) == (403, "wrong_password")
    blocked = client.post("/auth/confirm", headers=headers, json={"password": "correct-horse"})
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) >= 1
    # The sign-in page is not locked by it.
    assert client.post("/auth/login", json={"username": "admin", "password": "correct-horse"}).status_code == 200
    with session() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "auth.confirm_failed")).all()
        assert len(rows) == 5 and "nope" not in "".join(row.detail for row in rows)


def test_the_permission_comes_before_the_password(fresh):
    client, _ = fresh
    with session() as db:
        clerk = User(username="clerk", full_name="Clerk", password_hash=hash_password("correct-horse"))
        db.add(clerk)
        db.flush()
        db.add(UserRole(user_id=clerk.id, role_id=db.scalar(select(Role.id).where(Role.name == "Operator"))))
        db.commit()
    token = client.post("/auth/login", json={"username": "clerk", "password": "correct-horse"}).json()["token"]
    reply = client.patch("/settings/payments", headers={"Authorization": f"Bearer {token}"}, json={})
    assert reply.status_code == 403 and "Missing permission" in reply.json()["detail"]


def test_test_messages_are_limited(fresh, monkeypatch):
    client, headers = fresh
    monkeypatch.setattr("app.services.alerts.send_test", lambda channel, to: {"ok": True})
    confirmed(client, headers)
    codes = [client.post("/settings/alerts/test", headers=headers, json={"channel": "sms", "to": "+255700000000"}).status_code
             for _ in range(step_up.TESTS_A_MINUTE + 1)]
    assert codes == [200] * step_up.TESTS_A_MINUTE + [429]


# --------------------------------------------------------------- real money --
def test_real_money_needs_a_second_yes_that_names_provider_and_webhook(fresh):
    client, headers = fresh
    confirmed(client, headers)
    settings.public_base_url = "https://pay.example.com"
    settings.clickpesa_live_enabled = settings.payments_live_provider_confirmed = False
    settings.clickpesa_base_url = ""
    change = {"payments_mobile_provider": "clickpesa", "clickpesa_client_id": "id", "clickpesa_api_key": "live-key",
              "clickpesa_live_enabled": True, "payments_live_provider_confirmed": True}
    asked = client.patch("/settings/payments", headers=headers, json=change)
    detail = asked.json()["detail"]
    assert asked.status_code == 409 and detail["code"] == "live_money_confirmation_required"
    assert detail["provider"] == "clickpesa" and detail["webhook_url"].endswith("/api/webhooks/clickpesa")
    assert detail["webhook_url"] in detail["message"]
    assert settings.clickpesa_live_enabled is False and settings.clickpesa_api_key != "live-key"      # nothing saved

    wrong = {"provider": "clickpesa", "webhook_url": "https://other.example.com/api/webhooks/clickpesa"}
    assert client.patch("/settings/payments", headers=headers, json={**change, "confirm_live": wrong}).status_code == 409
    agreed = {key: detail[key] for key in ("provider", "webhook_url")}
    saved = client.patch("/settings/payments", headers=headers, json={**change, "confirm_live": agreed})
    assert saved.status_code == 200, saved.text
    assert saved.json()["mode"] == "LIVE"
    with session() as db:
        row = db.scalar(select(AuditLog).where(AuditLog.action == "settings.payments.live_on"))
        assert row.user_id and row.created_at and detail["webhook_url"] in row.detail and "live-key" not in row.detail
    # Already on: an ordinary change does not ask again.
    assert client.patch("/settings/payments", headers=headers, json={**change, "clickpesa_client_id": "id2"}).status_code == 200


def test_every_way_of_starting_real_money_is_noticed():
    from app.api.payment_settings import turns_on_real_money

    before = {key: getattr(settings, key) for key in PAYMENT_KEYS}
    try:
        live = {"payments_mobile_provider": "clickpesa", "clickpesa_client_id": "id", "clickpesa_api_key": "k",
                "clickpesa_base_url": "https://api.clickpesa.com/third-parties",
                "clickpesa_live_enabled": True, "payments_live_provider_confirmed": True}
        for missing, then in (("payments_mobile_provider", "ClickPesa"), ("clickpesa_api_key", " k "), ("clickpesa_live_enabled", True),
                              ("clickpesa_base_url", "https://api.clickpesa.com/third-parties")):
            for key, value in live.items():
                setattr(settings, key, value)
            assert not turns_on_real_money({missing: then}), missing       # it was live already
            setattr(settings, missing, {"payments_mobile_provider": "simulated", "clickpesa_live_enabled": False,
                                        "clickpesa_base_url": "http://127.0.0.1:9100"}.get(missing, ""))
            assert turns_on_real_money({missing: then}), missing
        for key, value in live.items():
            setattr(settings, key, value)
        settings.clickpesa_live_enabled = False
        assert not turns_on_real_money({"clickpesa_live_enabled": True, "clickpesa_base_url": "http://127.0.0.1:9100"})
        assert not turns_on_real_money({"clickpesa_api_key": ""})
    finally:
        for key, value in before.items():
            setattr(settings, key, value)


# ----------------------------------------------------------------- desktop --
def desktop(monkeypatch, answers):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from app.desktop import common

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    asked = []
    monkeypatch.setattr(common, "ask_password", lambda owner, message: (asked.append(message), answers.pop(0))[1])
    return common, asked


class Server:
    """Answers like the Site Server, through the desktop's own client."""

    def __init__(self, monkeypatch):
        import httpx

        self.open, self.calls = False, []

        def post(url, json=None, **_kwargs):
            path = url.split("8760", 1)[1]
            self.calls.append(path)
            if path == "/auth/confirm":
                self.open = json["password"] == "right"
                return httpx.Response(200, json={"ok": True}) if self.open else httpx.Response(
                    403, json={"detail": {"code": "wrong_password", "message": "That password is not correct."}})
            return httpx.Response(200, json={"id": 1}) if self.open else httpx.Response(
                403, json={"detail": {"code": "reauth_required", "message": "Enter your password again to make this change."}})

        monkeypatch.setattr(httpx, "post", post)


def test_the_desktop_asks_and_repeats_the_change(monkeypatch):
    from app.desktop.api import ApiClient

    common, asked = desktop(monkeypatch, ["wrong", "right"])
    server, done = Server(monkeypatch), []
    api = ApiClient(base_url="http://server:8760")
    common.run_task(None, lambda: api.post("/users", {}), done.append)
    assert done == [{"id": 1}]
    assert asked == ["Enter your password again to make this change.", "That password is not correct."]
    assert server.calls == ["/users", "/auth/confirm", "/auth/confirm", "/users"]


def test_cancelling_the_password_changes_nothing(monkeypatch):
    from app.desktop.api import ApiClient

    common, _asked = desktop(monkeypatch, [None])
    server, errors = Server(monkeypatch), []
    api = ApiClient(base_url="http://server:8760")
    common.run_task(None, lambda: api.post("/users", {}), on_error=lambda message, _e: errors.append(message))
    assert server.calls == ["/users"] and errors == ["Nothing was changed: the password was not confirmed."]
