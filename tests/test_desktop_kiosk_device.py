"""Phase 2.3 desktop: kiosk enrolment and silent re-authentication."""

from __future__ import annotations

from unittest.mock import PropertyMock, patch

import cv2
import httpx
import numpy as np

from PySide6.QtGui import QImage

from app.config import Settings
from app.desktop.api import ApiClient

_APP = None


class _Response:
    def __init__(self, status: int, body: dict):
        self.status_code = status
        self.is_success = 200 <= status < 300
        self._body = body
        self.text = str(body)
        self.content = b""

    def json(self):
        return self._body


def _login_body(token: str) -> dict:
    return {"token": token, "username": "kiosk-device:kiosk-1", "permissions": ["kiosk.use"],
            "navigation": [], "modules": {}}


def test_expired_kiosk_session_signs_in_again_and_retries_once():
    calls = []

    def fake_get(url, headers=None, **_kwargs):
        calls.append(("GET", headers.get("Authorization")))
        if headers.get("Authorization") == "Bearer old":
            return _Response(401, {"detail": "Session expired"})
        return _Response(200, {"ok": True})

    def fake_post(url, json=None, **_kwargs):
        calls.append(("POST", url.rsplit("/", 2)[-2:]))
        return _Response(200, _login_body("fresh" if len([c for c in calls if c[0] == "POST"]) > 1 else "old"))

    client = ApiClient(base_url="http://server:8760")
    with patch.object(httpx, "get", fake_get), patch.object(httpx, "post", fake_post):
        client.login_device("kiosk-1", "secret")
        assert client.token == "old"
        assert client.get("/p/x/status") == {"ok": True}
    assert client.token == "fresh"
    assert [c[0] for c in calls] == ["POST", "GET", "POST", "GET"]


def test_person_sessions_are_not_silently_renewed():
    def fake_get(url, headers=None, **_kwargs):
        return _Response(401, {"detail": "Session expired"})

    client = ApiClient(base_url="http://server:8760")
    client.token = "person"
    with patch.object(httpx, "get", fake_get), patch.object(httpx, "post") as post:
        try:
            client.get("/auth/me")
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401
        else:
            raise AssertionError("expected 401")
    post.assert_not_called()


def test_kiosk_enrolment_keeps_the_credential_out_of_the_json(tmp_path):
    from app.desktop import kiosk_device
    from app.infrastructure.secrets import MemorySecretStore, set_secret_store

    set_secret_store(MemorySecretStore())
    try:
        with patch.object(Settings, "data_dir", new_callable=PropertyMock, return_value=tmp_path):
            assert kiosk_device.load_device() is None
            kiosk_device.enrol("kiosk-abc", "very-secret-credential")
            assert "very-secret-credential" not in (tmp_path / "kiosk_device.json").read_text()
            assert kiosk_device.enrolled_device_id() == "kiosk-abc"
            assert kiosk_device.load_device() == ("kiosk-abc", "very-secret-credential")
            kiosk_device.forget()
            assert kiosk_device.load_device() is None
            assert kiosk_device.enrolled_device_id() == ""
    finally:
        set_secret_store(None)


def test_admin_kiosk_section_lists_creates_and_revokes():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    import app.desktop.main as desktop

    global _APP
    _APP = QApplication.instance() or QApplication([])  # keep a reference: a freed app crashes Qt
    calls = []
    payloads = []
    devices = [{"id": 1, "device_id": "kiosk-1", "name": "Exit B", "status": "ACTIVE",
                "last_seen_at": None, "created_at": "2026-11-15T08:00:00"}]

    class FakeApi:
        def get(self, path):
            calls.append(("GET", path))
            return devices

        def post(self, path, payload=None):
            calls.append(("POST", path))
            if path == "/kiosk-devices":
                payloads.append(payload)
            return {**devices[0], "credential": "shown-once"}

        def delete(self, path):
            calls.append(("DELETE", path))
            return {"id": 1, "outcome": "deleted"}

        def can(self, permission):
            return True

    shown = []
    # Plain functions, not MagicMocks: a mock keeps the widget in call_args,
    # and freeing a QWidget tree through Python's cyclic GC crashes PySide.
    import app.desktop.common as desktop_common
    # The kiosk list loads when the Users page is first shown, on a worker
    # thread; the test drives it directly and inline.
    with patch.object(desktop, "api", FakeApi()), patch.object(desktop_common, "TASKS_INLINE", True), \
         patch.object(desktop.QInputDialog, "getText", new=lambda *_a, **_k: ("Exit B", True)), \
         patch.object(desktop.QInputDialog, "getItem", new=lambda _p, _t, _l, items, *_a, **_k: (items[1], True)), \
         patch.object(desktop.KioskDevicesBox, "show_credential", new=lambda _self, created: shown.append(created["credential"])), \
         patch.object(desktop.QMessageBox, "question", new=lambda *_a, **_k: QMessageBox.Yes):
        box = desktop.KioskDevicesBox()
        box.refresh()
        assert box.table.rowCount() == 1 and box.table.item(0, 0).text() == "kiosk-1"
        box.create_device()
        assert shown == ["shown-once"]
        box.table.setCurrentCell(0, 0)
        box.revoke_device()
        box.table.setCurrentCell(0, 0)
        box.delete_device()
    assert ("POST", "/kiosk-devices") in calls and ("POST", "/kiosk-devices/1/revoke") in calls
    assert ("DELETE", "/kiosk-devices/1") in calls
    assert payloads == [{"name": "Exit B", "kind": "ANDROID_CASH"}]


def test_admin_approves_a_waiting_kiosk_after_checking_its_number():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    import app.desktop.main as desktop
    import app.desktop.common as desktop_common

    global _APP
    _APP = QApplication.instance() or QApplication([])
    calls, asked = [], []
    waiting = {"requests": [{"id": "r1", "name": "Exit kiosk", "code": "4821", "address": "192.0.2.50",
                             "status": "pending", "created_at": "2026-12-04T10:15:00+00:00"}],
               "server_addresses": ["192.0.2.10"]}

    class FakeApi:
        def get(self, path):
            calls.append(("GET", path))
            return waiting if path == "/kiosk-cash/pairing" else []

        def post(self, path, payload=None):
            calls.append(("POST", path))
            return {}

        def can(self, permission):
            return True

    def question(_parent, _title, text, *_a, **_k):
        asked.append(text)
        return QMessageBox.Yes

    with patch.object(desktop, "api", FakeApi()), patch.object(desktop_common, "TASKS_INLINE", True), \
         patch.object(desktop.QMessageBox, "question", new=question):
        box = desktop.KioskDevicesBox()
        box.refresh()
        assert "192.0.2.10" in box.pair_hint.text()
        assert box.pair_table.rowCount() == 1 and box.pair_table.item(0, 1).text() == "4821"
        # The setup code: shown as a QR that a scanner really reads back, or an explanation.
        told, shown = [], []
        with patch.object(desktop.QMessageBox, "information", new=lambda _p, _t, text, *_a: told.append(text)), \
             patch.object(desktop.SetupCodeDialog, "exec", new=lambda self: shown.append(self)):
            box.show_setup_code()
            assert told == [desktop.NO_CODE] and not shown
            waiting["setup_code"] = '{"zirp_kiosk":1,"servers":["https://192.0.2.10:8761"],"server_pin":"sha256/' + "A" * 43 + '="}'
            box.refresh_pairing(); box.show_setup_code()
        assert len(shown) == 1 and len(told) == 1
        image = shown[0].picture.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
        pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())[:, :image.width()]
        assert cv2.QRCodeDetector().detectAndDecode(cv2.cvtColor(pixels.copy(), cv2.COLOR_GRAY2BGR))[0] == waiting["setup_code"]
        box.approve_pairing()
        waiting["requests"] = []            # the kiosk collected its key
        box.refresh_pairing()
        assert box.pair_table.isHidden()
    assert ("POST", "/kiosk-cash/pairing/r1/approve") in calls
    assert asked and "4821" in asked[0]
