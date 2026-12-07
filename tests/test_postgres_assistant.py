"""PostgreSQL assistant: detection, version policy, diagnosis, safe provisioning, backup.

Every database here is a fake or a temporary SQLite file. Nothing connects to
a real PostgreSQL server.
"""

import os
import re
import socket
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from sqlalchemy import create_engine, text

from app import postgres_assistant as pa
from app.database_config import POSTGRESQL, SQLITE, DatabaseConfig, preflight

TARGET = DatabaseConfig(engine=POSTGRESQL, postgres_host="127.0.0.1", postgres_database="zirp", postgres_username="zirp")


# ------------------------------------------------------------ fake psycopg

def _sql_text(query) -> str:
    if isinstance(query, str):
        return query
    try:
        return query.as_string(None)
    except Exception:  # noqa: BLE001
        return repr(query)


class FakeCursor:
    def __init__(self, server):
        self.server = server
        self._rows = []

    def execute(self, query, params=None):
        sql = _sql_text(query)
        self.server.executed.append((sql, params))
        self._rows = []
        for needle, rows in self.server.answers:
            if needle in sql:
                self._rows = list(rows(params) if callable(rows) else rows)
                break

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConnection:
    def __init__(self, server, kwargs):
        self.server = server
        self.kwargs = kwargs

    def cursor(self):
        return FakeCursor(self.server)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeServer:
    def __init__(self, *, version=180001, admin=(True, True, True), role=None, database_owner=None,
                 listen="*", hba=None):
        self.executed = []
        self.connections = []
        self.answers = [
            ("FROM pg_roles WHERE rolname = current_user", [admin]),
            ("SHOW server_version_num", [(str(version),)]),
            ("FROM pg_roles WHERE rolname = %s", [role] if role else []),
            ("FROM pg_database WHERE datname", [(database_owner,)] if database_owner else []),
            ("SHOW listen_addresses", [(listen,)]),
            ("pg_hba_file_rules", hba if hba is not None else [("host", ["all"], ["all"], "192.0.2.0", None)]),
        ]

    def connect(self, **kwargs):
        self.connections.append(kwargs)
        return FakeConnection(self, kwargs)

    def statements(self) -> str:
        return "\n".join(sql for sql, _ in self.executed)


def _provision(server, **kwargs):
    args = dict(admin_username="postgres", admin_password="admin-secret-1", connect=server.connect)
    args.update(kwargs)
    return pa.provision(TARGET, **args)


# ------------------------------------------------------------ provisioning

def test_fresh_server_gets_a_least_privilege_login_and_owned_database():
    server = FakeServer()
    result = _provision(server, lan_subnet="192.0.2.0/24")

    sql = server.statements()
    assert result.created_login and result.created_database
    assert re.search(r'CREATE ROLE "zirp" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD', sql)
    assert "SCRAM-SHA-256$4096:" in sql
    assert result.generated_password and result.generated_password not in sql  # only the verifier is sent
    assert 'CREATE DATABASE "zirp" OWNER "zirp"' in sql
    assert 'REVOKE CONNECT, TEMPORARY ON DATABASE "zirp" FROM PUBLIC' in sql
    assert "DROP" not in sql.upper()
    assert all(c["dbname"] == "postgres" for c in server.connections)  # PG 18: no schema grant needed
    assert "admin-secret-1" not in result.report()


def test_existing_login_and_database_are_reused_unchanged():
    server = FakeServer(role=(False, True), database_owner="zirp")
    result = _provision(server)

    sql = server.statements().upper()
    assert not result.created_login and not result.created_database
    for forbidden in ("CREATE ROLE", "ALTER ROLE", "CREATE DATABASE", "DROP", "REVOKE"):
        assert forbidden not in sql
    assert result.generated_password == ""
    assert any("enter the existing password" in w.lower() for w in result.warnings)


def test_existing_database_owned_by_someone_else_warns_without_changing_it():
    server = FakeServer(role=(False, True), database_owner="legacy_owner")
    result = _provision(server, app_password="known-password")
    assert "ALTER DATABASE" not in server.statements().upper()
    assert any("owned by legacy_owner" in w for w in result.warnings)


def test_existing_superuser_login_is_refused():
    with pytest.raises(PermissionError, match="superuser"):
        _provision(FakeServer(role=(True, True)))


def test_existing_nologin_role_is_refused():
    with pytest.raises(RuntimeError, match="NOLOGIN"):
        _provision(FakeServer(role=(False, False)))


def test_administrator_without_create_rights_is_refused():
    server = FakeServer(admin=(False, False, False))
    with pytest.raises(PermissionError, match="cannot create logins"):
        _provision(server)
    assert "CREATE" not in server.statements().upper().replace("ROLCREATEROLE", "").replace("ROLCREATEDB", "")


def test_old_postgresql_is_refused_before_creating_anything():
    server = FakeServer(version=130010)
    with pytest.raises(RuntimeError, match="older than the minimum"):
        _provision(server)
    assert "CREATE ROLE" not in server.statements()


def test_untested_version_warns_and_pre15_grants_schema_create():
    server = FakeServer(version=140009)
    result = _provision(server)
    assert any("not field-tested" in w for w in result.warnings)
    assert server.connections[-1]["dbname"] == "zirp"
    assert 'GRANT CREATE, USAGE ON SCHEMA public TO "zirp"' in server.statements()


def test_missing_administrator_password_is_refused_without_connecting():
    server = FakeServer()
    with pytest.raises(ValueError, match="administrator"):
        _provision(server, admin_password="")
    assert server.connections == []


@pytest.mark.parametrize("name", ["postgres", "Zirp", "bad-name", "1zirp", "", "template1"])
def test_unsafe_identifiers_are_rejected(name):
    with pytest.raises(ValueError):
        pa.validate_identifier(name, "login name")


def test_scram_verifier_shape_and_determinism():
    salt = b"0123456789abcdef"
    one = pa.scram_sha256_verifier("s3cret-pass", salt=salt)
    assert one == pa.scram_sha256_verifier("s3cret-pass", salt=salt)
    assert re.fullmatch(r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+", one)
    assert "s3cret-pass" not in one
    with pytest.raises(ValueError):
        pa.scram_sha256_verifier("pässword")


# ---------------------------------------------------------- remote access

def test_remote_advice_for_local_only_listener_and_missing_lan_rule():
    advice = pa.remote_access_advice("localhost", [("host", ["all"], ["all"], "127.0.0.1", None)],
                                     database="zirp", user="zirp", lan_subnet="192.0.2.0/24")
    joined = " ".join(advice)
    assert "listen_addresses" in joined
    assert "host zirp zirp 192.0.2.0/24 scram-sha-256" in joined


def test_remote_advice_flags_rules_open_to_every_address():
    advice = pa.remote_access_advice("*", [("host", ["all"], ["all"], "0.0.0.0", None)],
                                     database="zirp", user="zirp", lan_subnet="192.0.2.0/24")
    assert any("any address" in a for a in advice)


def test_remote_advice_is_quiet_when_lan_rule_exists():
    advice = pa.remote_access_advice("*", [("host", ["zirp"], ["zirp"], "192.0.2.0", None)],
                                     database="zirp", user="zirp")
    assert advice == []


# ------------------------------------------------------------- detection

REGISTRY = [
    {"_kind": "installation", "_key": "postgresql-x64-18", "Version": "18.1", "Base Directory": r"C:\PG\18",
     "Data Directory": r"C:\PG\18\data", "Service ID": "postgresql-x64-18"},
    {"_kind": "service", "_key": "postgresql-x64-18", "Port": 5432},
]


def test_detect_reads_registry_service_state_and_conf():
    conf = "#port = 5432\nport = 5433   # moved\nlisten_addresses = 'localhost'\n"
    found = pa.detect_installations(registry=lambda: REGISTRY, services=lambda: {"postgresql-x64-18": "RUNNING"},
                                    read_text=lambda path: conf)
    assert len(found) == 1
    item = found[0]
    assert (item.major, item.port, item.service_status, item.listen_addresses) == (18, 5433, "RUNNING", "localhost")
    assert "PostgreSQL 18.1" in item.summary()


def test_detect_reports_unreadable_conf_and_service_only_installs():
    def unreadable(_path):
        raise PermissionError("denied")

    found = pa.detect_installations(
        registry=lambda: REGISTRY,
        services=lambda: {"postgresql-x64-18": "STOPPED", "postgresql-x64-16": "RUNNING"},
        read_text=unreadable,
    )
    assert found[0].service_status == "STOPPED"
    assert found[0].port == 5432 and "not readable" in found[0].notes[0]
    extra = [i for i in found if i.service == "postgresql-x64-16"][0]
    assert extra.major == 16 and extra.source == "service"


def test_detect_nothing_installed():
    assert pa.detect_installations(registry=lambda: [], services=lambda: {}) == []


def test_parse_sc_query_keeps_only_postgresql_services():
    out = (
        "SERVICE_NAME: postgresql-x64-18\n        TYPE  : 10  WIN32_OWN_PROCESS\n        STATE : 4  RUNNING\n\n"
        "SERVICE_NAME: Spooler\n        STATE : 4  RUNNING\n"
    )
    assert pa.parse_sc_query(out) == {"postgresql-x64-18": "RUNNING"}


@pytest.mark.parametrize("major, status", [(18, pa.PASS), (16, pa.WARN), (14, pa.WARN), (13, pa.FAIL), (0, pa.WARN)])
def test_version_policy(major, status):
    assert pa.version_assessment(major)["status"] == status


# -------------------------------------------------------------- diagnosis

REMOTE = DatabaseConfig(engine=POSTGRESQL, postgres_host="192.0.2.10", postgres_database="zirp", postgres_username="zirp")


@pytest.mark.parametrize("message, code", [
    ('FATAL:  no pg_hba.conf entry for host "192.0.2.21", user "zirp", database "zirp"', "PG_HBA"),
    ('FATAL:  password authentication failed for user "zirp"', "AUTH"),
    ('FATAL:  database "zirp" does not exist', "NO_DATABASE"),
    ('FATAL:  role "zirp" does not exist', "NO_ROLE"),
    ("permission denied for schema public", "PERMISSION"),
    ("connection timeout expired", "TIMEOUT"),
    ("Connection refused", "REFUSED"),
])
def test_connection_errors_are_classified(message, code):
    diagnosis = pa.diagnose_connection_error(message, REMOTE, client_address="192.0.2.21")
    assert diagnosis["code"] == code
    assert diagnosis["remediation"]
    assert "sqlite" not in (diagnosis["message"] + diagnosis["remediation"]).lower()


def test_pg_hba_remediation_names_the_exact_rule():
    diagnosis = pa.diagnose_connection_error("no pg_hba.conf entry for host", REMOTE, client_address="192.0.2.21")
    assert "host zirp zirp 192.0.2.21/32 scram-sha-256" in diagnosis["remediation"]
    assert "0.0.0.0/0" in diagnosis["remediation"]  # named only as what not to do


def test_tcp_failure_kinds():
    assert pa.tcp_failure_kind(ConnectionRefusedError()) == "REFUSED"
    assert pa.tcp_failure_kind(socket.timeout()) == "TIMEOUT"
    assert pa.tcp_failure_kind(socket.gaierror()) == "NAME"
    assert pa.tcp_failure_kind(OSError("other")) == "UNREACHABLE"


def test_preflight_refused_names_listen_addresses_for_a_remote_server():
    with patch("app.database_config.socket.create_connection", side_effect=ConnectionRefusedError()):
        result = preflight(REMOTE)
    assert result["ok"] is False and result["diagnosis"] == "REFUSED"
    assert "listen_addresses" in result["remediation"]


def test_preflight_auth_failure_is_diagnosed(monkeypatch):
    class Boom:
        def begin(self):
            raise RuntimeError('FATAL:  password authentication failed for user "zirp"')

        def dispose(self):
            pass

    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("app.database_config.socket.create_connection", lambda *a, **k: Sock())
    monkeypatch.setattr("app.database_config.create_engine", lambda *a, **k: Boom())
    result = preflight(REMOTE, password="wrong-password")
    assert result["diagnosis"] == "AUTH"
    assert "wrong-password" not in str(result)


def test_inspect_server_reads_version_and_privileges():
    answers = {
        "SHOW server_version_num": 180001,
        "SELECT rolsuper": True,
        "has_schema_privilege": False,
    }

    class Conn:
        def execute(self, sql):
            value = next(v for k, v in answers.items() if k in str(sql))

            class Row:
                def fetchone(self_inner):
                    return (value,)

            return Row()

    facts = pa.inspect_server(Conn())
    assert facts["major"] == 18 and facts["version"]["status"] == pa.PASS
    assert facts["is_superuser"] is True and facts["can_create_tables"] is False


# ------------------------------------------------------------------ backup

def _sqlite_engine(path: Path, *, rows: int):
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE visits (id INTEGER PRIMARY KEY, plate TEXT)"))
        for i in range(rows):
            conn.execute(text("INSERT INTO visits (plate) VALUES (:p)"), {"p": f"TEST{i}"})
    return engine


def test_backup_before_migration_writes_a_complete_file(tmp_path):
    engine = _sqlite_engine(tmp_path / "site.db", rows=3)
    try:
        out = pa.backup_before_migration(engine, tmp_path / "backups")
    finally:
        engine.dispose()
    body = out.read_text(encoding="utf-8")
    assert "CREATE TABLE visits" in body and body.count("INSERT INTO") == 3
    assert not list((tmp_path / "backups").glob("*.partial"))


def test_backup_failure_raises_and_leaves_no_file(tmp_path):
    engine = _sqlite_engine(tmp_path / "site.db", rows=1)
    try:
        with patch("app.services.backup.dump_sql", side_effect=RuntimeError("pg_dump missing")):
            with pytest.raises(RuntimeError, match="pg_dump missing"):
                pa.backup_before_migration(engine, tmp_path / "backups")
    finally:
        engine.dispose()
    assert not (tmp_path / "backups").exists() or not list((tmp_path / "backups").iterdir())


# ------------------------------------------------------------------ wizard

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _site_wizard(**config):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    return SetupWizard(DeploymentConfig(**config))


def test_wizard_backs_up_an_existing_database_before_upgrading(qapp, tmp_path, monkeypatch):
    import app.config

    monkeypatch.setattr(app.config, "default_data_dir", lambda: tmp_path)
    _sqlite_engine(tmp_path / "site.db", rows=2).dispose()
    wizard = _site_wizard()
    wizard.db_result = {"migration": {"revision": "0001", "head": "0099", "up_to_date": False}}
    path = wizard._backup_before_upgrade(DatabaseConfig(engine=SQLITE, sqlite_path=str(tmp_path / "site.db")))
    assert path is not None and path.parent == tmp_path / "backups" / "pre-setup"
    assert "TEST0" in path.read_text(encoding="utf-8")


def test_wizard_skips_backup_for_current_or_empty_databases(qapp, tmp_path, monkeypatch):
    import app.config

    monkeypatch.setattr(app.config, "default_data_dir", lambda: tmp_path)
    wizard = _site_wizard()
    wizard.db_result = {"migration": {"up_to_date": True}}
    assert wizard._backup_before_upgrade(DatabaseConfig(engine=SQLITE, sqlite_path=str(tmp_path / "a.db"))) is None
    wizard.db_result = {"migration": {"revision": None, "head": "0099", "up_to_date": False}}
    assert wizard._backup_before_upgrade(DatabaseConfig(engine=SQLITE, sqlite_path=str(tmp_path / "empty.db"))) is None


def test_wizard_stops_when_a_needed_backup_fails(qapp, tmp_path, monkeypatch):
    import app.config

    monkeypatch.setattr(app.config, "default_data_dir", lambda: tmp_path)
    _sqlite_engine(tmp_path / "site.db", rows=1).dispose()
    wizard = _site_wizard()
    wizard.db_result = {"migration": {"revision": "0001", "head": "0099", "up_to_date": False}}
    with patch("app.postgres_assistant.backup_before_migration", side_effect=RuntimeError("disk full")):
        with pytest.raises(RuntimeError, match="nothing was changed"):
            wizard._backup_before_upgrade(DatabaseConfig(engine=SQLITE, sqlite_path=str(tmp_path / "site.db")))


def test_wizard_provisioning_fills_the_login_and_forgets_the_admin_password(qapp, monkeypatch):
    wizard = _site_wizard()
    wizard.pg_host.setText("127.0.0.1")
    wizard.pg_name.setText("zirp")
    wizard.pg_user.setText("zirp")
    wizard.pg_admin_password.setText("admin-secret-1")
    result = pa.ProvisionResult(created_login=True, created_database=True, generated_password="generated-pass-123",
                                actions=["Created login zirp", "Created database zirp"])
    calls = {}

    def fake_provision(target, **kwargs):
        calls.update(kwargs, target=target)
        return result

    monkeypatch.setattr(pa, "provision", fake_provision)
    monkeypatch.setattr("app.desktop.setup_parts.QMessageBox.information", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_test_database", lambda: True)
    assert wizard._provision_postgres() is True
    assert calls["admin_password"] == "admin-secret-1" and calls["target"].postgres_username == "zirp"
    assert wizard.pg_password.text() == "generated-pass-123"
    assert wizard.pg_admin_password.text() == ""
    assert "admin-secret-1" not in wizard.pg_provision_status.text()
    assert "Created database zirp" in wizard.pg_provision_status.text()


def test_wizard_provisioning_is_only_offered_on_the_site_server_itself(qapp, monkeypatch):
    wizard = _site_wizard()
    wizard.pg_host.setText("192.0.2.10")
    wizard.pg_admin_password.setText("admin-secret-1")
    monkeypatch.setattr(pa, "provision", lambda *a, **k: pytest.fail("must not connect"))
    assert wizard._provision_postgres() is False
    assert "Site Server itself" in wizard.pg_provision_status.text()
    assert wizard.pg_admin_password.text() == ""


def test_wizard_detection_message_when_postgresql_is_missing(qapp, monkeypatch):
    wizard = _site_wizard()
    monkeypatch.setattr(pa, "detect_installations", lambda: [])
    wizard._detect_postgres()
    text_shown = wizard.pg_detect_status.text()
    assert "No PostgreSQL found" in text_shown and "does not install PostgreSQL" in text_shown


def test_edge_node_has_no_provisioning_assistant(qapp):
    from app.deployment import DeploymentConfig, EDGE_NODE
    from app.desktop.setup import SetupWizard

    wizard = SetupWizard(DeploymentConfig(), role_locked=EDGE_NODE)
    assert wizard.pg_assistant_box.isHidden()
