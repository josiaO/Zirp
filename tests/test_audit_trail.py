"""The audit log says who, from where, and shows when somebody edited it."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, update

from app.config import settings
from app.models import AuditLog, User
from app.services import audit_chain, integration_secrets
from app.services.audit import write_audit
from tests.test_runtime_settings import site  # noqa: F401  (fixture)


@pytest.fixture()
def db(site):  # noqa: F811
    import app.db

    _forget_keys()
    with app.db.SessionLocal() as session:
        session.execute(delete(AuditLog))
        session.commit()
        yield session
    _forget_keys()


def _forget_keys():
    for ref in (audit_chain.KEY_REF, audit_chain.HEAD_REF):
        audit_chain._store().delete(ref)


def rows(db, action):
    db.expire_all()
    return db.scalars(select(AuditLog).where(AuditLog.action == action)).all()


def filled(db, count=5):
    for number in range(count):
        write_audit(db, None, "test.row", "x", str(number), f"row {number}")
    assert audit_chain.seal_once(db) == count
    assert audit_chain.verify(db)["ok"]


def test_a_change_records_person_address_and_computer(site, db, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    monkeypatch.setattr(settings, "clickpesa_api_key", "old-key-value")
    monkeypatch.setattr(settings, "clickpesa_client_id", settings.clickpesa_client_id)
    client, headers = site
    reply = client.patch("/settings/payments", headers={**headers, "X-Zirp-Machine": "OFFICE-1<script>\n", "X-Forwarded-For": "198.51.100.7"},
                         json={"clickpesa_api_key": "new-key-value", "clickpesa_client_id": "id-1"})
    assert reply.status_code == 200, reply.text
    row, = rows(db, "settings.payments")
    assert (row.actor, row.client_ip, row.machine) == ("admin", "testclient", "OFFICE-1script")      # a forwarded address is not believed
    old, new = (integration_secrets.fingerprint(v) for v in ("old-key-value", "new-key-value"))
    assert f"clickpesa_api_key ({old} -> {new})" in row.detail and "clickpesa_client_id" in row.detail
    assert "key-value" not in row.detail
    listed = client.get("/audit", headers=headers).json()
    assert listed[0]["machine"] == "OFFICE-1script" and listed[0]["sealed"] is False


def test_control_center_keys_are_written_as_fingerprints(site, db, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    monkeypatch.setattr(settings, "alerts_smtp_password", "")
    client, headers = site
    assert client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_password": "mail-pass"}}).status_code == 200
    row, = rows(db, "settings.control")
    assert row.detail == f"alerts_smtp_password (none -> {integration_secrets.fingerprint('mail-pass')})"


def test_rows_from_the_lanes_have_no_address(db):
    write_audit(db, None, "gate.auto", "lane", "1", "x")
    row, = rows(db, "gate.auto")
    assert (row.actor, row.client_ip, row.machine) == ("", "", "")


def test_the_name_outlives_the_user_and_the_seal_holds(site, db):  # noqa: F811
    user = User(username="clerk", full_name="", password_hash="x")
    db.add(user)
    db.commit()
    write_audit(db, user, "test.clerk")
    audit_chain.seal_once(db)
    db.execute(update(AuditLog).values(user_id=None))          # what deleting a user does
    db.commit()
    assert rows(db, "test.clerk")[0].actor == "clerk"
    assert audit_chain.verify(db)["ok"]


@pytest.mark.parametrize("change", [{"detail": "row 2!"}, {"actor": "somebody"}, {"client_ip": "10.0.0.1"}, {"row_hash": "0" * 73}])
def test_an_edited_row_is_found(db, change):
    filled(db)
    target = db.scalar(select(AuditLog.id).where(AuditLog.detail == "row 2"))
    db.execute(update(AuditLog).where(AuditLog.id == target).values(**change))
    db.commit()
    db.expire_all()
    result = audit_chain.verify(db)
    assert result["ok"] is False and result["first_problem"]["id"] == target


@pytest.mark.parametrize("number", [0, 2, 4])
def test_a_removed_row_is_found_at_either_end_too(db, number):
    filled(db)
    db.execute(delete(AuditLog).where(AuditLog.detail == f"row {number}"))
    db.commit()
    result = audit_chain.verify(db)
    assert result["ok"] is False
    assert result["first_problem"] == {"kind": "missing", "id": None, "seal_seq": number + 1}


def test_a_stop_between_database_and_store_is_not_an_alarm(db):
    filled(db)
    head = audit_chain._get(audit_chain.HEAD_REF)
    write_audit(db, None, "test.row", detail="late")
    audit_chain.seal_once(db)
    audit_chain._store().put(audit_chain.HEAD_REF, head)      # the second write never happened
    assert audit_chain.verify(db)["ok"]
    write_audit(db, None, "test.row", detail="later")
    audit_chain.seal_once(db)
    assert audit_chain.verify(db) == {"ok": True, "checked": 7, "sealed_by_earlier_server": 0, "waiting": 0,
                                      "problems": 0, "first_problem": None}


def test_a_database_moved_to_a_new_server_is_told_apart_from_tampering(db):
    filled(db)
    _forget_keys()
    write_audit(db, None, "test.row", detail="new server")
    audit_chain.seal_once(db)
    result = audit_chain.verify(db)
    assert result["ok"] and (result["sealed_by_earlier_server"], result["checked"]) == (5, 1)


def test_verify_is_for_people_who_may_read_the_log(site, db):  # noqa: F811
    client, headers = site
    filled(db)
    assert client.get("/audit/verify", headers=headers).json()["ok"] is True
    client.cookies.clear()
    assert client.get("/audit/verify").status_code in (401, 403)
