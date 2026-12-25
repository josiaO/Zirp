"""The health and setup checklist: honest states, and a barrier test nobody can start by accident.

No hardware: the gate command is a stand-in everywhere in this file.
"""

from __future__ import annotations

import os
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.config import settings
from app.models import AuditLog, Camera, Gate, KioskDevice, Site, SiteSetting, VehicleCapture
from app.services import setup_checklist as sc
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _own_data_folder(tmp_path, monkeypatch):
    """The checklist looks at backup files: never this PC's own, and nothing left behind for the next run."""
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))


@pytest.fixture
def db(site):  # noqa: F811
    from app import db as database

    with database.SessionLocal() as session:
        yield session


def rows(client, headers):
    body = client.get("/setup/checklist", headers=headers).json()
    return {row["id"]: row for row in body["rows"]}, body["todo"]


def lane(db, side="ENTRY", **camera):
    gate = Gate(name="North", mode="PRODUCTION", enabled=True)
    db.add(gate); db.flush()
    row = Camera(name="North in", ip_address="192.0.2.21", gate_id=gate.id, lane_direction=side, enabled=True,
                 **{"status": "SDK_CONNECTED", "last_seen_at": datetime.now(timezone.utc), **camera})
    db.add(row); db.commit()
    return gate, row


def test_an_empty_site(site):  # noqa: F811
    client, headers = site
    found, todo = rows(client, headers)
    assert list(found) == ["database", "cameras", "barriers", "printer", "kiosks", "payments", "alerts", "backup", "disk"]
    assert found["database"]["state"] == "ready"
    assert (found["cameras"]["state"], found["backup"]["state"]) == ("attention", "attention")
    assert (found["barriers"]["state"], found["printer"]["state"], found["kiosks"]["state"], found["payments"]["state"]) == ("off",) * 4
    assert "by itself every night" in found["backup"]["text"]
    assert todo == sum(row["state"] == "attention" for row in found.values())


def test_only_people_who_manage_the_site(site):  # noqa: F811
    client, _headers = site
    assert client.get("/setup/checklist").status_code == 401
    assert client.post("/setup/checklist/barrier", json={"gate_id": 1, "side": "ENTRY", "moved": True}).status_code == 401


def test_cameras_and_kiosks(site, db):  # noqa: F811
    client, headers = site
    _gate, camera = lane(db)
    assert "no plate read yet" in rows(client, headers)[0]["cameras"]["text"]
    db.add(VehicleCapture(camera_id=camera.id, plate="T000TST", created_at=NOW)); db.commit()
    assert rows(client, headers)[0]["cameras"]["state"] == "ready"
    camera.status = "OFFLINE"
    home = db.query(Site).first() or Site(name="Test site")
    db.add(home); db.flush()
    db.add(KioskDevice(device_id="k1", site_id=home.id, user_id=1, created_by=1, name="Exit kiosk", kind="ANDROID", status="ACTIVE", last_seen_at=NOW - timedelta(hours=2)))
    db.commit()
    found, _ = rows(client, headers)
    assert "1 of 1 not connected: North in" in found["cameras"]["text"] and "Exit kiosk" in found["kiosks"]["text"]


def test_a_barrier_is_ready_when_somebody_saw_it_open(site, db):  # noqa: F811
    client, headers = site
    gate, camera = lane(db)

    def item():
        return rows(client, headers)[0]["barriers"]["items"][0]

    def answer(moved, side="ENTRY", gate_id=None):
        return client.post("/setup/checklist/barrier", headers=headers, json={"gate_id": gate_id or gate.id, "side": side, "moved": moved}).status_code

    assert item()["text"] == "Not tested yet." and item()["side"] == "ENTRY"
    assert answer(False) == 200 and "did not open" in item()["text"]
    assert answer(True) == 200 and item()["state"] == "ready"
    assert rows(client, headers)[0]["barriers"]["state"] == "ready"
    assert [a.detail for a in db.query(AuditLog).filter_by(action="gate.test")] == [
        "entry barrier did not open in a test", "entry barrier seen opening in a test"]
    # Another controller is another barrier: the old answer says nothing about it.
    camera.controller_ip = "192.0.2.40"; db.commit()
    assert item()["text"] == "Not tested yet."
    assert answer(True, side="EXIT") == 422 and answer(True, gate_id=999) == 404


def test_gate_opening_switched_off_is_said(site, db, monkeypatch):  # noqa: F811
    client, headers = site
    lane(db)
    monkeypatch.setattr("app.services.developer.gate_opening_enabled", lambda _db: False)
    found = rows(client, headers)[0]["barriers"]
    assert found["can_test"] is False and "switched off" in found["text"]


def test_backup_and_disk(site, db, monkeypatch):  # noqa: F811
    from app.services.backup import BACKUP_KEY

    client, headers = site
    row = SiteSetting(key=BACKUP_KEY, value={"last_offline_at": (NOW - timedelta(hours=5)).isoformat()})
    db.add(row); db.commit()
    assert rows(client, headers)[0]["backup"]["state"] == "ready"
    # A cloud copy that failed is not a backup.
    row.value = {"last_offline_at": (NOW - timedelta(days=3)).isoformat(), "last_cloud_at": NOW.isoformat(), "last_cloud_ok": False}   # as earlier versions wrote it
    db.commit()
    assert rows(client, headers)[0]["backup"]["state"] == "attention"
    # The nightly task's own copies count, and one that stopped is said even when a hand-made one is fresh.
    daily = Path(settings.data_dir) / "backups" / "daily"
    daily.mkdir(parents=True)
    copy = daily / "20260101-023000-nightly.sql"
    copy.write_text("-- made up")
    found = rows(client, headers)[0]["backup"]
    assert found["state"] == "ready" and "outside this computer" not in found["text"]      # saved by hand 3 days ago
    row.value = {}; db.commit()
    assert "outside this computer" in rows(client, headers)[0]["backup"]["text"]
    row.value = {"last_offline_at": NOW.isoformat()}; db.commit()
    old = (NOW - timedelta(days=4)).timestamp()
    os.utime(copy, (old, old))
    found = rows(client, headers)[0]["backup"]
    assert found["state"] == "attention" and "last nightly copy" in found["text"]
    Usage = namedtuple("Usage", "total used free")
    for free, state in ((50, "ready"), (15, "attention")):
        monkeypatch.setattr("shutil.disk_usage", lambda _p, free=free: Usage(100 * 1024**3, 0, free * 1024**3))
        assert rows(client, headers)[0]["disk"]["state"] == state


def test_one_part_that_fails_hides_nothing_else(site, monkeypatch):  # noqa: F811
    client, headers = site

    def broken(_db, _devices):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(sc, "ROWS", tuple((n, t, broken if n == "printer" else f) for n, t, f in sc.ROWS))
    found, _ = rows(client, headers)
    assert found["printer"]["text"] == "Could not be checked. See the log on the Site Server."
    assert found["disk"]["text"] and "hunter2" not in str(found)


# ----------------------------------------------------------------- the page

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from app.desktop import checklist as ui  # noqa: E402

ITEM = {"gate_id": 7, "gate": "North", "side": "ENTRY", "state": "attention", "text": "Not tested yet."}
DATA = {"todo": 2, "rows": [
    {"id": "database", "title": "Database", "state": "ready", "text": "PostgreSQL 18.6 answers."},
    {"id": "barriers", "title": "Barriers", "state": "attention", "text": "1 of 1 still to test.", "items": [ITEM], "can_test": True},
    {"id": "payments", "title": "Mobile money", "state": "off", "text": "TEST"}]}


class Api:
    base_url = "http://127.0.0.1:1"

    def __init__(self):
        self.calls, self.result, self.allowed = [], {"ok": True, "message": "sent"}, True

    def can(self, _permission):
        return self.allowed

    def runtime_client(self):
        return self

    def get(self, path, timeout=15):
        return DATA

    def post(self, path, payload=None, timeout=15):
        self.calls.append((path, payload))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def page(monkeypatch):
    QApplication.instance() or QApplication([])
    fake = Api()
    monkeypatch.setattr(ui, "api", fake)
    monkeypatch.setattr("app.desktop.common.TASKS_INLINE", True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    went = []
    widget = ui.ChecklistPage(lambda *way: went.append(way) or True)
    widget.load()
    yield widget, fake, went
    widget.deleteLater()


def dialogs(monkeypatch, closed, saw=None):
    monkeypatch.setattr(ui.LaneClosed, "exec", lambda self: QDialog.DialogCode.Accepted if closed else QDialog.DialogCode.Rejected)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: saw)


def test_the_barrier_button_needs_the_lane_closed(page):
    dialog = ui.LaneClosed(None, "North, entry")
    assert not dialog.open.isEnabled() and not dialog.open.isDefault()
    dialog.closed.setChecked(True)
    assert dialog.open.isEnabled()
    dialog.closed.setChecked(False)
    assert not dialog.open.isEnabled()


def test_a_cancelled_warning_sends_nothing(page, monkeypatch):
    widget, fake, _went = page
    dialogs(monkeypatch, closed=False)
    widget.tests[(7, "ENTRY")].click()
    assert fake.calls == []


@pytest.mark.parametrize("saw, moved", [(QMessageBox.StandardButton.Yes, True), (QMessageBox.StandardButton.No, False)])
def test_one_barrier_is_opened_and_the_answer_is_kept(page, monkeypatch, saw, moved):
    widget, fake, _went = page
    dialogs(monkeypatch, True, saw)
    widget.tests[(7, "ENTRY")].click()
    assert fake.calls == [("/gates/7/open", {"reason": ui.REASON, "side": "ENTRY", "action": "open"}),
                          ("/setup/checklist/barrier", {"gate_id": 7, "side": "ENTRY", "moved": moved})]


def test_nothing_is_recorded_that_nobody_saw(page, monkeypatch):
    widget, fake, _went = page
    dialogs(monkeypatch, True, QMessageBox.StandardButton.Cancel)
    widget.tests[(7, "ENTRY")].click()
    assert len(fake.calls) == 1 and "not recorded" in widget.status.text()
    fake.calls.clear(); fake.result = {"ok": True, "simulated": True}
    widget.tests[(7, "ENTRY")].click()
    assert len(fake.calls) == 1 and "simulated" in widget.status.text()
    fake.calls.clear(); fake.result = RuntimeError("The controller did not answer.")
    widget.tests[(7, "ENTRY")].click()
    assert len(fake.calls) == 1 and "North, entry" in widget.status.text()


def test_rows_lead_to_the_right_place(page):
    widget, fake, went = page
    assert widget.summary.text() == "2 things need attention." and "database" not in widget.ways
    widget.ways["payments"].click()
    assert went == [("settings", "Integrations", "payments-setup")]
    fake.allowed = False
    widget.show_rows(DATA)
    assert widget.tests == {}


# ------------------------------------------------------------- the main window

@pytest.fixture
def window(monkeypatch):
    from app.desktop import common, main
    from tests.test_desktop_ticket_settings import InlineWorker, TicketApi

    QApplication.instance() or QApplication([])

    class Desk(TicketApi):
        modules, navigation = {}, []

        def get(self, _path, timeout=15):
            return {}

        def can(self, permission):
            return permission in {"settings.view", "settings.manage", "simulation.run"}

        def nav_page(self, name):
            return name in {"settings", "reports"}

    fake = Desk()
    for module in (main, common, ui):
        monkeypatch.setattr(module, "api", fake)
    monkeypatch.setattr("app.desktop.desk.api", fake)
    monkeypatch.setattr(main, "Worker", InlineWorker); monkeypatch.setattr(common, "Worker", InlineWorker)
    main_window = main.MainWindow()
    values = {}
    monkeypatch.setattr(main_window, "display_settings", type("Memory", (), {
        "value": lambda _s, key, default=None, type=None: values.get(key, default),
        "setValue": lambda _s, key, value: values.__setitem__(key, value),
        "remove": lambda _s, key: values.pop(key, None)})())
    yield main, main_window, values
    main_window.deleteLater()


def test_every_button_finds_its_page(window):
    _main, main_window, _values = window
    for name, (_label, page_id, tab, section) in ui.WAYS.items():
        if page_id in {"settings", "reports"}:
            assert main_window.open_page(page_id, tab, section) is True, name
    assert main_window.open_page("gates") is False          # this account has no such page


def test_the_checklist_comes_first_once_after_setup(window):
    main, main_window, values = window
    assert main_window.checklist_after_setup() == 0
    values[main.SHOW_CHECKLIST] = True
    row = main_window.checklist_after_setup()
    assert row > 0 and row == main_window.page_row("Setup checklist")
    assert main_window.checklist_after_setup() == 0
