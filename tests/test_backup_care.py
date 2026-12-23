"""Copies elsewhere, the monthly restore test, and saying so when there is no good backup."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from sqlalchemy import update

from app.models import AuthSession, SiteSetting, User
from app.services import backup, backup_check, backup_copy
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

NOW = datetime.now(timezone.utc)
SECRET = "made-up-value-1"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db import Base

    monkeypatch.setattr("app.config.Settings.data_dir", property(lambda _self: tmp_path / "data"))
    kept = {}

    class Store:
        backend = "test"
        put = staticmethod(kept.__setitem__)
        get = staticmethod(kept.__getitem__)
        exists = staticmethod(kept.__contains__)
        delete = staticmethod(lambda ref: kept.pop(ref, None))

    monkeypatch.setattr(backup, "_secret_store", Store)
    # A test folder is on the same disk as the test's data folder.
    monkeypatch.setattr(backup_copy, "check_folder", lambda text, _data: str(text or "").strip())
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(username="boss", password_hash="x", created_at=NOW - timedelta(days=30)))
        session.commit()
        session.kept = kept
        yield session
    engine.dispose()


def nightly(tmp_path, age=timedelta(hours=1), name="20260102-023000-nightly.dump", body=b"PGDMP x"):
    folder = tmp_path / "data" / "backups" / "daily"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / name
    file.write_bytes(body)
    when = (NOW - age).timestamp()
    os.utime(file, (when, when))
    return file


def warnings(db):
    return " ".join(backup.public_backup_status(db)["warnings"])


# ------------------------------------------------------------- 36 hours

def test_a_missed_night_is_said_and_cannot_be_snoozed(db, tmp_path):
    assert "no backup of this site yet" in warnings(db)
    nightly(tmp_path, timedelta(hours=35))
    assert warnings(db) == ""
    nightly(tmp_path, timedelta(hours=40))
    backup.snooze_offline_reminder(db)
    assert "last good backup is 40 hours old" in warnings(db)
    backup.mark_offline_saved(db)                      # a copy made by hand is a good backup too
    assert warnings(db) == ""


def test_a_new_site_and_a_lane_computer_are_left_alone(db, monkeypatch):
    db.query(User).one().created_at = NOW - timedelta(hours=3)
    db.commit()
    assert warnings(db) == ""
    db.query(User).one().created_at = NOW - timedelta(days=3)
    db.commit()
    assert warnings(db)
    monkeypatch.setattr("app.services.node_scope.is_processing_node", lambda: True)
    assert warnings(db) == ""


def test_a_failed_cloud_copy_of_an_earlier_version_is_not_a_backup(db):
    db.add(SiteSetting(key=backup.BACKUP_KEY, value={"last_cloud_at": NOW.isoformat(), "last_cloud_ok": False}))
    db.commit()
    assert backup.public_backup_status(db)["last_good_at"] is None


# --------------------------------------------------------- another place

def test_the_newest_backup_is_copied_once(db, tmp_path):
    away = tmp_path / "usb"
    source = nightly(tmp_path)
    Path(f"{source}.json").write_text("{}")
    backup.save_backup_settings(db, {"copy_folder": str(away), "copy_enabled": True})
    assert backup.run_due(db) == ["copy"]
    assert sorted(p.name for p in away.iterdir()) == [f"zirp-{source.name}", f"zirp-{source.name}.json"]
    assert (away / f"zirp-{source.name}").read_bytes() == source.read_bytes()
    assert backup.run_due(db) == []


def test_a_share_that_is_off_is_tried_again_every_hour(db, tmp_path, monkeypatch):
    nightly(tmp_path, timedelta(hours=40))
    tries = []

    def fail(*_args):
        tries.append(1)
        raise backup_copy.CopyFailed(r"\\nas\zirp cannot be used: not found")

    monkeypatch.setattr(backup_copy, "copy_backup", fail)
    backup.save_backup_settings(db, {"copy_folder": r"\\nas\zirp", "copy_enabled": True})
    assert backup.run_due(db) == [] and backup.run_due(db) == [] and len(tries) == 1
    backup.run_due(db, now=datetime.now(timezone.utc) + timedelta(minutes=61))
    assert len(tries) == 2
    assert r"not being copied to another place: \\nas\zirp cannot be used" in warnings(db)


def test_a_copy_that_differs_is_not_kept(tmp_path, monkeypatch):
    source = nightly(tmp_path)
    real = backup_copy.shutil.copyfile
    monkeypatch.setattr(backup_copy.shutil, "copyfile", lambda a, b: (real(a, b), Path(b).write_bytes(b"PGDMP ?")))
    with pytest.raises(backup_copy.CopyFailed, match="not the same"):
        backup_copy.copy_file(source, str(tmp_path / "usb"))
    assert not list((tmp_path / "usb").iterdir())


def test_only_our_own_oldest_copies_are_removed(tmp_path):
    away = tmp_path / "usb"
    away.mkdir()
    for day in range(1, 20):
        file = away / f"zirp-202601{day:02d}-023000-nightly.dump"
        file.write_bytes(b"PGDMP")
        os.utime(file, (1_700_000_000 + day, 1_700_000_000 + day))
    others = [away / "accounts.sql", away / "zirp-keep-this.dump", away / "family.jpg"]
    for file in others:
        file.write_bytes(b"x")
        os.utime(file, (1_600_000_000,) * 2)
    backup_copy.copy_file(nightly(tmp_path), str(away))
    left = {p.name for p in away.iterdir()}
    assert {p.name for p in others} <= left
    assert len(left) == backup_copy.COPIES_KEPT + len(others)
    assert "zirp-20260101-023000-nightly.dump" not in left


@pytest.mark.parametrize("folder", ["backups", r"..\x", r"\\nas", r"\\.\pipe\x", r"\\nas\share\..\c$", r"\\localhost\c$"])
def test_folders_that_make_no_sense_are_refused(folder, tmp_path):
    with pytest.raises(ValueError):
        backup_copy.check_folder(folder, tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="drive letters")
def test_another_disk_or_computer_is_wanted(tmp_path):
    with pytest.raises(ValueError, match="another disk"):
        backup_copy.check_folder(str(tmp_path / "x"), tmp_path)
    assert backup_copy.check_folder(r"\\nas\zirp\site one\ ".strip(), tmp_path) == r"\\nas\zirp\site one"
    assert backup_copy.check_folder("//nas/zirp", tmp_path) == r"\\nas\zirp"
    other = "Z:" if tmp_path.drive.upper() != "Z:" else "Y:"
    assert backup_copy.check_folder(other + r"\Zirp", tmp_path) == other + r"\Zirp"


@pytest.mark.skipif(os.name != "nt", reason="Windows shares")
def test_a_share_that_refuses_the_login_never_shows_the_password():
    with pytest.raises(backup_copy.CopyFailed) as raised:
        with backup_copy.signed_in(r"\\127.0.0.1\zirp-no-such-share", "nobody-here", SECRET):
            pass
    assert SECRET not in str(raised.value)


# --------------------------------------------------------------- the cloud

class _Cloud(BaseHTTPRequestHandler):
    seen: list = []
    answer = 200

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Cloud.seen.append((self.path, self.headers.get("Authorization"), body))
        self.send_response(_Cloud.answer)
        if _Cloud.answer == 302:
            self.send_header("Location", "/elsewhere")
        self.end_headers()

    do_GET = do_POST  # noqa: N815

    def log_message(self, *_args):
        return


@pytest.fixture()
def cloud(db, monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), _Cloud)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("app.services.outbound.check", lambda _url: ["127.0.0.1"])
    _Cloud.seen, _Cloud.answer = [], 200
    db.add(SiteSetting(key=backup.BACKUP_KEY, value={
        "cloud_enabled": True, "cloud_url": f"http://127.0.0.1:{server.server_port}/in", "cloud_token": SECRET}))
    db.commit()
    yield _Cloud
    server.shutdown()
    server.server_close()


def test_the_scheduled_cloud_copy_really_runs(db, cloud):
    assert backup.run_due(db) == ["cloud"]
    path, auth, body = cloud.seen[0]
    assert path == "/in" and auth == f"Bearer {SECRET}" and b"CREATE TABLE" in body
    assert backup.run_due(db) == []
    assert backup.run_due(db, now=NOW + timedelta(hours=25)) == ["cloud"]


def test_the_token_leaves_the_database(db, cloud):
    backup.run_due(db)
    assert SECRET not in json.dumps(db.get(SiteSetting, backup.BACKUP_KEY).value)
    assert db.kept == {backup.CLOUD_TOKEN: SECRET}
    status = backup.public_backup_status(db)
    assert status["cloud_token_set"] is True and SECRET not in json.dumps(status)
    backup.run_due(db, now=NOW + timedelta(hours=25))
    assert cloud.seen[-1][1] == f"Bearer {SECRET}"


@pytest.mark.parametrize("answer", [500, 302])
def test_a_refused_cloud_copy_waits_and_is_not_a_backup(db, cloud, answer):
    cloud.answer = answer
    assert backup.run_due(db) == [] and backup.run_due(db) == []
    assert len(cloud.seen) == 1                       # not again at once, and a redirect is not followed
    status = backup.public_backup_status(db)
    assert str(answer) in status["last_cloud_error"] and status["last_good_at"] is None


# ------------------------------------------------------------- restore test

@pytest.mark.parametrize("raised, ok, says", [
    (None, True, "7 visits"),
    (backup_check.BackupCheckError("The restored database has no users."), False, "no users"),
    (RuntimeError("initdb was not found."), None, "Could not be tested"),
])
def test_the_result_of_the_restore_test_is_kept(db, tmp_path, monkeypatch, raised, ok, says):
    def check(_file):
        if raised:
            raise raised
        return {"visits": 7, "payments": 3}

    monkeypatch.setattr(backup_check, "check_backup", check)
    file = nightly(tmp_path)
    assert backup.restore_test_due(db)
    result = backup.run_restore_test(db, file)
    assert result["ok"] is ok and says in result["message"]
    assert backup.restore_test_due(db) is (ok is not True)      # tried again next night until one passes
    assert backup.restore_test_due(db, now=NOW + timedelta(days=31))
    assert ("could not be restored in a test" in warnings(db)) is (ok is False)


def test_the_nightly_task_tests_the_backup_it_just_made():
    ctl = (Path(__file__).resolve().parents[1] / "packaging/installer/bin/zirpctl.ps1").read_text(encoding="utf-8-sig")
    daily = ctl[ctl.index("} elseif ($Daily) {"):ctl.index('"reset-admin" {')]
    assert daily.index("Backup-Database") < daily.index('@("restore-test", "--in", $made, "--if-due")')


# --------------------------------------------------------------------- API

def test_a_new_destination_needs_the_password_again(site, tmp_path, monkeypatch):  # noqa: F811
    client, headers = site
    monkeypatch.setattr("app.services.outbound.check_when_saving", lambda _url: None)
    monkeypatch.setattr(backup, "_keep_secret", lambda *_args: None)
    from app import db as database

    with database.SessionLocal() as session:       # the fixture had just typed it
        session.execute(update(AuthSession).values(confirmed_at=None))
        session.commit()
    assert client.patch("/backup", headers=headers, json={"reminder_days": 3}).status_code == 200
    where = {"cloud_url": "https://backup.example/in"}
    assert client.patch("/backup", headers=headers, json=where).json()["detail"]["code"] == "reauth_required"
    confirmed(client, headers)
    saved = client.patch("/backup", headers=headers, json=where)
    assert saved.status_code == 200 and saved.json()["cloud_url"] == where["cloud_url"]
    wrong = client.patch("/backup", headers=headers, json={"copy_folder": "backups"})
    assert wrong.status_code == 400 and "whole path" in wrong.json()["detail"]
    assert client.post("/backup/copy", headers=headers).status_code == 400
