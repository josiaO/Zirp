"""Desktop: choosing a new password, the code from the phone, and enrolling it."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

import app.desktop.common as common
from app.desktop import sign_in
from app.desktop.api import ApiClient, _check
from app.services import second_factor
from tests.test_runtime_settings import site  # noqa: F401  (fixture)
from tests.test_sign_in_strength import NEW, clean, clock, login  # noqa: F401  (fixtures)

Accepted = QDialog.DialogCode.Accepted


class Bridge:
    """The desktop's client, talking to the real application in this process."""

    def __init__(self, client, headers):
        self.client, self.headers = client, headers

    def get(self, path):
        return _check(self.client.get(path, headers=self.headers)).json()

    def post(self, path, body=None):
        return _check(self.client.post(path, headers=self.headers, json=body or {})).json()


@pytest.fixture()
def desk(site, monkeypatch):  # noqa: F811
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    client, headers = site
    return client, Bridge(client, headers)


def test_choose_a_new_password(desk):
    client, bridge = desk
    dialog = sign_in.ChangePasswordDialog(client=bridge, required=True, current="correct-horse")
    dialog.new.setText(NEW)
    dialog.again.setText("something else")
    dialog.save.click()
    assert "not the same" in dialog.status.text() and dialog.result() != Accepted
    dialog.new.setText("password123")
    dialog.again.setText("password123")
    dialog.save.click()
    assert "guessed" in dialog.status.text() and dialog.result() != Accepted
    dialog.new.setText(NEW)
    dialog.again.setText(NEW)
    dialog.save.click()
    assert dialog.result() == Accepted
    assert login(client, NEW).status_code == 200


def test_a_wrong_current_password_does_not_open_the_confirm_dialog(desk, monkeypatch):
    _client, bridge = desk
    monkeypatch.setattr(common, "ask_password", lambda *_a: pytest.fail("asked twice"))
    dialog = sign_in.ChangePasswordDialog(client=bridge, current="not-it")
    dialog.new.setText(NEW)
    dialog.again.setText(NEW)
    dialog.save.click()
    assert "not correct" in dialog.status.text()


def test_enrol_with_the_qr_code_then_turn_it_off(desk, clock, monkeypatch):  # noqa: F811
    _client, bridge = desk
    page = sign_in.MySignInDialog(client=bridge)
    assert not page.toggle.isHidden() and "off" in page.state.text()
    dialog = sign_in.EnrolDialog(bridge.post("/auth/second-factor/start"), client=bridge)
    assert not dialog.qr.pixmap().isNull()
    dialog.code.setText("000000")
    dialog.turn_on.click()
    assert "not correct" in dialog.status.text()
    secret = second_factor._read(bridge.get("/auth/me")["id"])
    dialog.code.setText(second_factor.code_at(secret, clock["t"]))
    dialog.turn_on.click()
    assert dialog.result() == Accepted and len(dialog.recovery_codes) == 10
    assert dialog.recovery_codes[0] in sign_in.RecoveryCodesDialog(dialog.recovery_codes).codes.toPlainText()
    page.refresh()
    assert "on" in page.state.text() and "10" in page.state.text()
    monkeypatch.setattr(sign_in, "ask_code", lambda *_a: dialog.recovery_codes[0])
    page.toggle.click()
    assert "is off" in page.state.text()


@pytest.mark.parametrize("choice,signed_in", [(Accepted, True), (QDialog.DialogCode.Rejected, False)])
def test_the_sign_in_window_asks_for_the_code_and_the_new_password(desk, monkeypatch, choice, signed_in):
    from app.desktop import main
    from app.desktop.api import ApiError

    monkeypatch.setattr(main.Login, "_prefill", lambda self: None)
    monkeypatch.setattr(main.Login, "_kiosk_auto_sign_in", lambda self: None)
    seen, left = [], []

    def fake_login(self, username, password, code=""):
        seen.append(code)
        if not code:
            raise ApiError(401, "Enter the code", {"code": "second_factor_required", "message": "Enter the code"})
        self.must_change_password = True

    monkeypatch.setattr(ApiClient, "login", fake_login)
    monkeypatch.setattr(ApiClient, "logout", lambda self: left.append(True))
    monkeypatch.setattr("app.desktop.api.configure_desktop_base_url", lambda *a, **k: None)
    monkeypatch.setattr(sign_in, "ask_code", lambda *_a: "123456")
    monkeypatch.setattr(sign_in.ChangePasswordDialog, "exec", lambda self: choice)
    window = main.Login()
    window.pwd.setText("given")
    window.sign_btn.click()
    assert seen == ["", "123456"]
    assert (window.result() == Accepted) is signed_in and bool(left) is not signed_in
    main.api.must_change_password = False
