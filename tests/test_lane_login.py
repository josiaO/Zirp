"""A lane PC's own database login (app/lane_login.py): enough for a lane, and nothing else.

Against a private throw-away PostgreSQL server, never the one this PC may run
for a site. The site login is made as on a real site: it owns the tables and
is not a superuser.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import lane_login
from app.domain.parking_engine import CLOSED, LanePolicy
from app.infrastructure.payments.ledger import record_succeeded_payment
from app.models import (AuditLog, AuthSession, Camera, Gate, Lane, Node, NodeGateAssignment, ParkingSession, Role, Site, SiteSetting,
                        Tariff, User, UserRole, VehicleCapture)
from app.services import backup_check, database_dump
from app.services.gates import GateCommandResult
from app.services.parking_sessions import complete_casual_entry, start_entry

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
NODE = "LANE-1"
RULES = {"currency": "TZS", "day_start": "00:00:00", "day_end": "23:59:59", "free_day_seconds": 600, "free_night_seconds": 600,
         "day_block_seconds": 2700, "night_block_seconds": 2700, "day_block_fee": 1000, "night_block_fee": 1000,
         "daily_wrap_fee": 34000, "over_1000_subtract": 1000}


# ------------------------------------------------------------------ names

def test_every_lane_computer_gets_a_name_of_its_own():
    names = {lane_login.login_name("smartpark", node) for node in ("lane1", "lane-1", "lane_1", "LANE 1", "L" * 90, "L" * 91)}
    assert len(names) == 6 and "smartpark_lane_lane1" in names
    assert all(len(name) <= 63 for name in names)
    assert lane_login.login_name("smartpark", "LANE1") == lane_login.login_name("smartpark", "lane1")


def test_sqlite_and_a_site_without_lane_logins_are_left_alone():
    engine = create_engine("sqlite://")
    assert lane_login.refresh(engine) is False
    with engine.connect() as conn:
        assert lane_login.is_lane_login(conn) is False


def test_every_table_with_rights_exists():
    from app.db import Base

    for table, actions in lane_login.WRITES.items():
        columns = Base.metadata.tables[table].columns
        assert set(actions) <= {"INSERT", "UPDATE", "DELETE"}
        for what in actions.values():
            assert what is True or set(what) <= set(columns.keys()), table
    for table in ("users", "roles", "user_roles", "tariffs", "payment_transactions", "gates", "nodes", "node_gate_assignments"):
        assert lane_login.WRITES.get(table, {}).keys() <= ({"UPDATE"} if table in {"nodes", "gates"} else set()), table


# ------------------------------------------------------------------ with a real server

@pytest.fixture(scope="module")
def server():
    if not all(database_dump.find_tool(name) for name in ("initdb", "pg_ctl")):
        pytest.skip("no PostgreSQL programs on this computer")
    with backup_check.scratch_server() as url:
        yield url


@pytest.fixture(scope="module")
def site(server):
    """The site login's engine, with one paid car inside and one lane PC paired."""
    from app.migrations.runner import upgrade_to_head

    admin = create_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql("CREATE ROLE smartpark LOGIN PASSWORD 'site-login-for-tests'")
        conn.exec_driver_sql("CREATE DATABASE smartpark OWNER smartpark")
        conn.exec_driver_sql("REVOKE CONNECT, TEMPORARY ON DATABASE smartpark FROM PUBLIC")
    engine = create_engine(server.set(username="smartpark", password="site-login-for-tests", database="smartpark"), poolclass=NullPool)
    upgrade_to_head(engine)
    assert lane_login.refresh(engine) is False                       # nobody asked for lane logins yet
    with Session(engine) as db:
        site_id = db.scalar(select(Site.id)) or 1
        if db.get(Site, site_id) is None:
            db.add(Site(id=1, name="Site", currency="TZS"))
            db.flush()
        db.add_all([Gate(id=1, name="In", site_id=1, mode="PRODUCTION"), Gate(id=2, name="Out", site_id=1, mode="PRODUCTION")])
        db.flush()
        db.add_all([Lane(id=10, gate_id=1, name="In", direction="ENTRY"), Lane(id=20, gate_id=2, name="Out", direction="EXIT")])
        db.flush()
        db.add_all([Camera(id=100, name="In", ip_address="192.0.2.1", site_id=1, gate_id=1, lane_id=10, lane_direction="ENTRY"),
                    Camera(id=200, name="Out", ip_address="192.0.2.2", site_id=1, gate_id=2, lane_id=20, lane_direction="EXIT"),
                    Tariff(site_id=1, name="Car1", car_type="Car1", currency="TZS", rules=RULES, active=True)])
        roles = {name: Role(name=name, permissions_csv="", system_role=True) for name in ("Administrator", "Processing Node")}
        people = {"boss": User(username="boss", password_hash="h1"), "lane-1": User(username="lane-1", password_hash="h2")}
        db.add_all([*roles.values(), *people.values()])
        db.flush()
        db.add_all([UserRole(user_id=people["boss"].id, role_id=roles["Administrator"].id),
                    UserRole(user_id=people["lane-1"].id, role_id=roles["Processing Node"].id),
                    SiteSetting(key="alerts", value={"on": True})])
        node = Node(node_id=NODE, site_id=1, name="Lane 1", credential_hash="h2")
        db.add(node)
        db.flush()
        db.add_all([NodeGateAssignment(node_id=node.id, gate_id=1, enabled=True), NodeGateAssignment(node_id=node.id, gate_id=2, enabled=True)])
        db.commit()
    yield engine
    engine.dispose()
    admin.dispose()


@pytest.fixture(scope="module")
def made(site, server):
    return lane_login.add(site, NODE, admin_username=server.username, admin_password=server.password)


@pytest.fixture()
def lane(site, made):
    engine = create_engine(site.url.set(username=made["login"], password=made["password"]), poolclass=NullPool)
    yield engine
    engine.dispose()


def refused(engine, statement):
    with pytest.raises(DBAPIError) as raised:
        with engine.begin() as conn:
            conn.exec_driver_sql(statement)
    assert type(raised.value.orig).__name__ == "InsufficientPrivilege", raised.value.orig
    return True


def test_a_lane_login_is_only_made_for_a_paired_computer(site, server):
    with pytest.raises(lane_login.LaneLoginError, match="LANE-1"):
        lane_login.add(site, "LANE-9", admin_username=server.username, admin_password=server.password)
    with pytest.raises(lane_login.LaneLoginError, match="not a PostgreSQL administrator"):
        lane_login.add(site, NODE, admin_username="smartpark", admin_password="site-login-for-tests")


def test_the_login_has_what_a_lane_needs(site, lane, made):
    assert made["login"].startswith("smartpark_lane_lane_1") and len(made["password"]) >= 24
    with lane.connect() as conn:
        assert lane_login.is_lane_login(conn)
        assert lane_login.missing_rights(conn) == []
    with site.connect() as conn:
        assert not lane_login.is_lane_login(conn)
    assert lane_login.logins(site) == [{"node": NODE, "login": made["login"]}]


def test_the_login_cannot_change_the_site(lane):
    for statement in (
        "CREATE TABLE mine (id integer)", "DROP TABLE parking_sessions", "ALTER TABLE users ADD COLUMN x integer", "TRUNCATE audit_logs",
        "UPDATE users SET username = 'x'", "INSERT INTO users (username, full_name, password_hash, status) VALUES ('x', '', 'x', 'ACTIVE')",
        "INSERT INTO user_roles (user_id, role_id) VALUES (1, 1)", "UPDATE roles SET permissions_csv = '*'",
        "UPDATE tariffs SET active = false", "DELETE FROM payment_transactions", "UPDATE payment_transactions SET amount = 0",
        "DELETE FROM audit_logs", "UPDATE audit_logs SET action = 'x'", "DELETE FROM parking_sessions", "UPDATE gates SET mode = 'x'",
        "UPDATE node_gate_assignments SET enabled = false", "UPDATE nodes SET status = 'REVOKED'",
        "UPDATE auth_sessions SET user_id = 1",
    ):
        assert refused(lane, statement), statement


def test_the_login_cannot_read_passwords_or_two_step_secrets(lane):
    for statement in ("SELECT password_hash FROM users", "SELECT * FROM users", "SELECT 1 FROM user_second_factors",
                      "SELECT 1 FROM user_recovery_codes", "SELECT credential_hash FROM kiosk_devices"):
        assert refused(lane, statement), statement
    with Session(lane) as db:
        boss = db.scalar(select(User).where(User.username == "boss"))         # as every signed-in request does
        assert boss.roles[0].role.name == "Administrator"
        db.commit()
        assert boss.full_name == ""                                          # read again after a commit


def _sign_in(engine, username):
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.username == username))
        db.add(AuthSession(user_id=user.id, token_hash=f"t-{username}", expires_at=NOW + timedelta(days=900)))
        db.commit()


def test_a_lane_signs_in_itself_but_nobody_else(site, lane):
    _sign_in(lane, "lane-1")
    with pytest.raises(ProgrammingError, match="row-level security"):
        _sign_in(lane, "boss")
    _sign_in(site, "boss")                                                   # the Site Service is not subject to it


def test_the_lane_operator_signs_in_with_the_node_password(site, lane, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app import security
    from app.config import settings

    monkeypatch.setattr(settings, "node_id", NODE)
    monkeypatch.setattr("app.deployment.load_deployment_config", lambda: SimpleNamespace(node_username="lane-1"))
    with Session(site) as db:
        db.scalar(select(Node).where(Node.node_id == NODE)).credential_hash = security.hash_password("a-node-password-1")
        db.commit()
    with Session(lane) as db:
        user = security.authenticate_processing_node(db, "lane-1", "a-node-password-1")
        assert security.load_user_from_token(db, security.create_session(db, user)).username == "lane-1"
        with pytest.raises(HTTPException):
            security.authenticate_processing_node(db, "lane-1", "wrong")


def test_a_lane_writes_only_its_own_settings(site, lane):
    with Session(lane) as db:
        assert db.get(SiteSetting, "alerts").value == {"on": True}
        db.add(SiteSetting(key="node:abc", value={"recognition_gate_id": 1}))
        db.commit()
    with pytest.raises(ProgrammingError, match="row-level security"):
        with Session(lane) as db:
            db.add(SiteSetting(key="kiosk_site", value={}))
            db.commit()
    with lane.begin() as conn:
        assert conn.exec_driver_sql("UPDATE site_settings SET value = '{}' WHERE key = 'alerts'").rowcount == 0
        assert conn.exec_driver_sql("DELETE FROM site_settings WHERE key = 'alerts'").rowcount == 0


def test_a_lane_keeps_its_own_cameras_and_no_others(site, lane):
    with Session(site) as db:
        db.add_all([Gate(id=3, name="Other", site_id=1), Node(node_id="LANE-2", site_id=1, name="Lane 2")])
        db.flush()
        db.add(Camera(id=300, name="Other", ip_address="192.0.2.3", site_id=1, gate_id=3))
        db.commit()
    with Session(lane) as db:
        db.add(Camera(id=101, name="New", ip_address="192.0.2.4", site_id=1, gate_id=1))
        db.commit()
        db.delete(db.get(Camera, 101))
        db.commit()
    with lane.begin() as conn:
        assert conn.exec_driver_sql("UPDATE cameras SET name = 'x' WHERE id = 300").rowcount == 0
        assert conn.exec_driver_sql("DELETE FROM cameras WHERE id = 300").rowcount == 0
        assert conn.exec_driver_sql("UPDATE nodes SET last_seen_at = now() WHERE node_id = 'LANE-2'").rowcount == 0
        assert conn.exec_driver_sql(f"UPDATE nodes SET last_seen_at = now() WHERE node_id = '{NODE}'").rowcount == 1
    with pytest.raises(ProgrammingError, match="row-level security"):          # nor hand one over to another gate
        with lane.begin() as conn:
            conn.exec_driver_sql("UPDATE cameras SET gate_id = 3 WHERE id = 100")


class Relay:
    def __init__(self):
        self.opened = []

    async def open(self, gate, _cameras, _reason, **kwargs):
        self.opened.append(kwargs["side"])
        return GateCommandResult(ok=True, simulated=False, message="OPEN", timestamp="t")


def test_cars_go_in_and_out_with_the_lane_login(site, lane, monkeypatch):
    """The real lane code, over the lane login; the payment comes from the Site Service."""
    from app.application import exit_lane
    from app.application.entry_lane import EntryLaneController
    from app.application.exit_lane import ExitLaneController
    from app.domain.recognition import CONF_HIGH, NormalizedRecognitionEvent
    from app.services import lane_stay, simulation

    relay = Relay()
    monkeypatch.setitem(simulation._pulse_gate.__globals__, "controller", lambda: relay)
    lane_stay.reset()
    exit_lane.NOT_OPENED.clear()

    seen = NormalizedRecognitionEvent(
        event_id="in-1", site_id=1, camera_id=100, lane_id=10, occurred_at=NOW.isoformat(), provider="TEST", plate_raw="X777ABC",
        plate_normalized="X777ABC", confidence=0.99, bbox=None, vehicle_detected=True, image_ref=None, plate_crop_ref=None,
        confidence_class=CONF_HIGH, accepted=True, mode="TEST", presence=True)

    async def enter():
        with Session(lane, autoflush=False, expire_on_commit=False) as db:
            return await EntryLaneController().submit(
                db, seen, gate=db.get(Gate, 1), camera=db.get(Camera, 100), policy=LanePolicy(receipt_required_before_open=False),
                occupied=True, simulated=False, source="camera")

    asyncio.run(enter())
    assert relay.opened == ["ENTRY"]

    with Session(lane, autoflush=False, expire_on_commit=False) as db:
        row, _ = start_entry(db, plate="T000TEST", event_id="in-2", site_id=1, gate_id=1, lane_id=10, camera_id=100, policy=LanePolicy())
        row.entry_time = NOW - timedelta(minutes=60)
        db.commit()
        row = complete_casual_entry(db, row, policy=LanePolicy())
        row.amount_due = 2000
        db.commit()
        visit = row.id
    with Session(site) as db:
        record_succeeded_payment(db, db.get(ParkingSession, visit), amount=2000, method="KIOSK_CASH", provider_id="kiosk_manual",
                                 idempotency_key="cash")

    async def leave():
        with Session(lane, autoflush=False, expire_on_commit=False) as db:
            return await ExitLaneController().submit_plate(
                db, plate="T000TEST", event_id="out", site_id=1, gate=db.get(Gate, 2), camera=db.get(Camera, 200), lane_id=20,
                at=NOW + timedelta(minutes=1))

    assert asyncio.run(leave())["barrier_opened"]
    assert relay.opened == ["ENTRY", "EXIT"]
    with Session(site) as db:
        assert db.get(ParkingSession, visit).lifecycle == CLOSED


def test_what_the_lane_does_in_the_background(lane, monkeypatch):
    """Heartbeat, photo rows, audit rows, sign-in renewal and the camera's session number."""
    from app.models import MediaTransfer

    with Session(lane) as db:
        node = db.scalar(select(Node).where(Node.node_id == NODE))
        node.last_seen_at = NOW
        db.add(VehicleCapture(camera_id=100, plate="T002TEST"))
        db.add(AuditLog(user_id=None, action="watchdog.test", target_type="watchdog", target_id="1", detail=""))
        db.add(MediaTransfer(ref="2026/10/a.jpg", data=b"x", node_id=NODE))
        db.get(Camera, 100).sdk_handle = 7
        db.commit()
        db.scalar(select(AuthSession)).expires_at = NOW + timedelta(days=901)
        db.commit()


def test_grants_come_back_after_a_restore(site, lane):
    """A backup holds no grants; the Site Service gives them again when it starts."""
    group = lane_login.group_name("smartpark")
    with site.begin() as conn:
        conn.exec_driver_sql(f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{group}"')
        conn.exec_driver_sql("GRANT UPDATE ON users TO " + group)            # and what a lane must not have goes away
    assert refused(lane, "SELECT 1 FROM parking_sessions")
    assert lane_login.refresh(site) is True
    with lane.connect() as conn:
        assert lane_login.missing_rights(conn) == []
    assert refused(lane, "UPDATE users SET username = 'x'")


def test_the_lan_rule_is_written_once(server, site, made):
    with create_engine(server, poolclass=NullPool).connect() as conn:
        with open(conn.scalar(text("SHOW hba_file")), encoding="utf-8") as handle:
            lines = [line for line in handle.read().splitlines() if "smartpark_lanes" in line]
        errors = conn.scalar(text("SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL"))
    assert lines == ["host    smartpark    +smartpark_lanes    samenet    scram-sha-256"] and errors == 0


def test_the_lane_computer_changes_over_and_back(site, made, tmp_path, monkeypatch):
    from app.config import settings
    from app.database_config import POSTGRESQL, DatabaseConfig
    from app.deployment import EDGE_NODE, DeploymentConfig, load_deployment_config, save_deployment_config
    from app.infrastructure.secrets import resolve_secret, store_secret

    monkeypatch.setattr(type(settings), "data_dir", property(lambda _self: tmp_path))
    monkeypatch.setattr(settings, "node_id", NODE)
    monkeypatch.setattr("app.deployment.config_path", lambda: tmp_path / "deployment.json")
    old = store_secret("site-login-for-tests", kind="database")
    save_deployment_config(DeploymentConfig(role=EDGE_NODE, configured=True, server_base_url="http://127.0.0.1:1", database=DatabaseConfig(
        engine=POSTGRESQL, postgres_host="127.0.0.1", postgres_port=site.url.port, postgres_database="smartpark",
        postgres_username="smartpark", postgres_secret_reference=old)), state="CONFIGURED")

    def now():
        db = load_deployment_config().database
        return db.postgres_username, resolve_secret(db.postgres_secret_reference)

    with pytest.raises(lane_login.LaneLoginError, match="not a lane login"):
        lane_login.use("smartpark", "site-login-for-tests")
    with pytest.raises(lane_login.LaneLoginError) as wrong:
        lane_login.use(made["login"], "wrong-password")
    assert "wrong-password" not in str(wrong.value) and now() == ("smartpark", "site-login-for-tests")

    lane_login.use(made["login"], made["password"])
    assert now() == (made["login"], made["password"])
    assert made["password"] not in "".join(p.read_text(errors="replace") for p in tmp_path.rglob("*") if p.is_file())
    lane_login.undo()
    assert now() == ("smartpark", "site-login-for-tests")

    lane_login.use(made["login"], made["password"])
    lane_login.keep()
    assert now() == (made["login"], made["password"]) and not resolve_secret(old)
    with pytest.raises(lane_login.LaneLoginError, match="setup wizard"):
        lane_login.undo()


def test_a_lane_login_can_be_renewed_and_taken_away(site, server, made):
    again = lane_login.add(site, NODE, admin_username=server.username, admin_password=server.password)
    assert again["renewed"] and again["password"] != made["password"] and len(again["actions"]) == 1
    engine = create_engine(site.url.set(username=again["login"], password=again["password"]), poolclass=NullPool)
    with engine.connect() as held:
        held.execute(text("SELECT 1"))
        lane_login.remove(site, NODE, admin_username=server.username, admin_password=server.password)
        with pytest.raises(DBAPIError):
            held.execute(text("SELECT 1"))
    with pytest.raises(DBAPIError):
        engine.connect()
    assert {row["login"] for row in lane_login.logins(site)} == {""}
