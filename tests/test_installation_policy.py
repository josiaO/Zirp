"""Phase 1 installation policy: roles, database defaults, SQLite limits, honest checks.

Everything here is mocked or uses temporary files. No test touches a real
PostgreSQL server or the real data folder.
"""

import json
import os
import re
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from app import deployment, install_checks
from app.database_config import POSTGRESQL, SQLITE, DatabaseConfig, preflight, unreachable_message
from app.deployment import (
    CONFIGURED,
    DATABASE_LOCAL_POSTGRESQL,
    DATABASE_NONE,
    DATABASE_SITE_SERVER_POSTGRESQL,
    EDGE_NODE,
    OPERATOR_CLIENT,
    RECOVERY_REQUIRED,
    ROLE_PROFILES,
    SITE_SERVER,
    STATION_KIOSK,
    DeploymentConfig,
    database_policy,
    deployment_role_label,
    load_deployment_config,
    role_profile,
    save_deployment_config,
)

ROOT = Path(__file__).resolve().parents[1]
POSTGRES = DatabaseConfig(engine=POSTGRESQL, postgres_host="site-server", postgres_secret_reference="db-ref")


def _write(path: Path, body: dict) -> None:
    path.write_text(json.dumps(body), encoding="utf-8")


def _edge_file(**database) -> dict:
    body = {
        "config_version": 2, "configured": True, "state": "CONFIGURED", "role": "EDGE_NODE",
        "server_base_url": "http://site-server:8760", "installation_id": "edge-install",
    }
    if database:
        body["database"] = database
    return body


# --------------------------------------------------------------- role profiles

def test_role_profiles_keep_the_persisted_installer_keys():
    ctl = (ROOT / "packaging/installer/bin/zirpctl.ps1").read_text(encoding="utf-8")
    for profile in ROLE_PROFILES:
        expected = (
            f'"{profile.key}"' + r'\s*\{ return @\{ Deployment = "' + profile.deployment_role
            + r'"; Station = "' + profile.station + r'"; Services = \$\w+; Cameras = \$'
            + ("true" if profile.cameras else "false")
        )
        assert re.search(expected, ctl), f"zirpctl mapping changed for {profile.key}"
    assert [p.key for p in ROLE_PROFILES] == ["COMBINED", "SERVER", "EDGE", "OPERATOR", "KIOSK"]


def test_installer_role_page_uses_the_shared_labels_in_key_order():
    iss = (ROOT / "packaging/installer/Zirp.iss").read_text(encoding="utf-8")
    added = re.findall(r"RolePage\.Add\('([^']*)'\)", iss)
    assert len(added) == len(ROLE_PROFILES)
    for text, profile in zip(added, ROLE_PROFILES):
        assert text.startswith(profile.label + ":"), (text, profile.label)
    keys = re.findall(r"(\d): Result := '(\w+)';", iss)
    assert [k for _, k in keys] == [p.key for p in ROLE_PROFILES]


def test_install_guide_names_every_role_with_the_shared_label():
    guide = (ROOT / "docs/install.md").read_text(encoding="utf-8")
    for profile in ROLE_PROFILES:
        assert f"| **{profile.label}** |" in guide


def test_windows_payment_kiosk_is_not_the_android_app():
    kiosk = role_profile("KIOSK")
    assert kiosk.deployment_role == OPERATOR_CLIENT and kiosk.station == STATION_KIOSK
    assert "not the Android cash kiosk" in kiosk.responsibility
    assert deployment_role_label(OPERATOR_CLIENT, STATION_KIOSK) == "Windows Payment Kiosk"
    assert deployment_role_label(EDGE_NODE) == "Processing / Edge Node"
    with pytest.raises(ValueError):
        role_profile("ANDROID")


def test_database_policy_per_role():
    assert database_policy(SITE_SERVER) == DATABASE_LOCAL_POSTGRESQL
    assert database_policy(EDGE_NODE) == DATABASE_SITE_SERVER_POSTGRESQL
    assert database_policy(OPERATOR_CLIENT) == DATABASE_NONE
    for profile in ROLE_PROFILES:
        assert profile.database == database_policy(profile.deployment_role)


# ------------------------------------------------- Edge Node never uses SQLite

def test_edge_node_file_naming_sqlite_is_sent_back_to_setup(tmp_path):
    path = tmp_path / "deployment.json"
    _write(path, _edge_file(engine="SQLITE", sqlite_path=str(tmp_path / "x.db")))
    with patch("app.deployment.config_path", return_value=path):
        loaded = load_deployment_config()
    assert loaded.role == EDGE_NODE  # role kept, so the wizard reopens for this role
    assert loaded.state == RECOVERY_REQUIRED
    assert loaded.configured is False


def test_edge_node_file_without_a_database_does_not_default_to_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(deployment.settings, "database_url", "")
    path = tmp_path / "deployment.json"
    _write(path, _edge_file())
    with patch("app.deployment.config_path", return_value=path):
        loaded = load_deployment_config()
    assert loaded.configured is False
    assert loaded.state == RECOVERY_REQUIRED


def test_edge_node_with_site_server_postgresql_loads_configured(tmp_path):
    path = tmp_path / "deployment.json"
    _write(path, _edge_file(engine="POSTGRESQL", postgres_host="site-server", postgres_secret_reference="db-ref"))
    with patch("app.deployment.config_path", return_value=path):
        loaded = load_deployment_config()
    assert loaded.configured is True and loaded.state == CONFIGURED
    assert loaded.database.engine == POSTGRESQL


def test_saving_an_edge_node_on_sqlite_is_refused(tmp_path):
    path = tmp_path / "deployment.json"
    config = DeploymentConfig(role=EDGE_NODE, installation_id="edge", database=DatabaseConfig(engine=SQLITE))
    with patch("app.deployment.config_path", return_value=path):
        with pytest.raises(ValueError, match="PostgreSQL"):
            save_deployment_config(config, state=CONFIGURED)
    assert not path.exists()


# ---------------------------------------------- existing installs are preserved

def test_existing_sqlite_site_server_keeps_its_database(tmp_path):
    path = tmp_path / "deployment.json"
    config = DeploymentConfig(
        role=SITE_SERVER, installation_id="site",
        database=DatabaseConfig(engine=SQLITE, sqlite_path=str(tmp_path / "smartpark.db")),
    )
    with patch("app.deployment.config_path", return_value=path):
        save_deployment_config(config, state=CONFIGURED)
        loaded = load_deployment_config()
    assert loaded.configured is True
    assert loaded.database.engine == SQLITE


def test_legacy_sqlite_installation_is_still_recognised(tmp_path, monkeypatch):
    import app.config

    monkeypatch.setattr(app.config, "default_data_dir", lambda: tmp_path)
    monkeypatch.setattr(deployment.settings, "database_url", "")
    (tmp_path / "smartpark.db").write_bytes(b"")
    with patch("app.deployment.config_path", return_value=tmp_path / "deployment.json"):
        loaded = load_deployment_config()
    assert loaded.role == SITE_SERVER and loaded.configured is True
    assert loaded.database.engine == SQLITE


# ----------------------------------------------------------- wizard selection

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _wizard(config, **kwargs):
    from app.desktop.setup import SetupWizard

    return SetupWizard(config, **kwargs)


def test_wizard_reconfiguring_a_sqlite_site_keeps_sqlite(qapp):
    current = DeploymentConfig(configured=True, state=CONFIGURED, installation_id="site",
                               database=DatabaseConfig(engine=SQLITE))
    wizard = _wizard(current)
    assert wizard.sqlite_radio.isChecked()


def test_wizard_resuming_an_interrupted_sqlite_setup_keeps_sqlite(qapp):
    current = DeploymentConfig(state=RECOVERY_REQUIRED, installation_id="site", database=DatabaseConfig(engine=SQLITE))
    wizard = _wizard(current)
    assert wizard.sqlite_radio.isChecked()


def test_wizard_reconfiguring_a_postgresql_site_keeps_its_settings(qapp):
    current = DeploymentConfig(configured=True, state=CONFIGURED, installation_id="site", database=POSTGRES)
    wizard = _wizard(current)
    assert wizard.postgres_radio.isChecked()
    assert wizard.pg_host.text() == "site-server"
    # A stored secret means an empty password field keeps the saved password.
    assert wizard._database_config().postgres_secret_reference == "db-ref"


def test_wizard_role_labels_match_the_shared_profiles(qapp):
    wizard = _wizard(DeploymentConfig())
    assert wizard.server_radio.text() == "Site Server"
    assert wizard.node_radio.text() == "Processing / Edge Node"
    assert wizard.client_radio.text() == "Operator Workstation / Windows Payment Kiosk"


def test_edge_node_wizard_cannot_pick_sqlite(qapp):
    wizard = _wizard(DeploymentConfig(), role_locked=EDGE_NODE)
    wizard.sqlite_radio.setChecked(True)
    assert not wizard.sqlite_radio.isChecked()
    assert wizard._database_config().engine == POSTGRESQL


def test_requirements_page_reports_measurements_not_fixed_text(qapp):
    wizard = _wizard(DeploymentConfig(), role_locked=EDGE_NODE)
    wizard.initializePage(wizard.requirements_id)
    text = wizard.requirement_status.text()
    assert "Network adapter: PASS" not in text
    names = [row["name"] for row in wizard.requirement_checks]
    assert "Site Server connection" in names
    for row in wizard.requirement_checks:
        if row["name"] in {"Site Server connection", "PostgreSQL", "Camera SDK, MediaMTX, plate recognition"}:
            assert row["status"] == install_checks.NOT_CHECKED


# --------------------------------------------------------- PostgreSQL failure

def test_unreachable_postgresql_never_suggests_sqlite():
    remote = DatabaseConfig(engine=POSTGRESQL, postgres_host="192.0.2.10", postgres_port=5432)
    local = DatabaseConfig(engine=POSTGRESQL, postgres_host="127.0.0.1", postgres_port=5433)
    remote_text = unreachable_message(remote)
    local_text = unreachable_message(local)
    for text in (remote_text, local_text):
        assert "sqlite" not in text.lower()
    assert "listen_addresses" in remote_text and "Firewall" in remote_text and "5432" in remote_text
    assert "this computer" in local_text and "postgresql-x64" in local_text


def test_preflight_connection_failure_reports_the_fix_and_stays_postgresql():
    config = DatabaseConfig(engine=POSTGRESQL, postgres_host="192.0.2.10")
    with patch("app.database_config.socket.create_connection", side_effect=OSError("timed out")):
        result = preflight(config)
    assert result["ok"] is False
    assert result["engine"] == POSTGRESQL
    assert "sqlite" not in result["error"].lower()
    assert "192.0.2.10:5432" in result["error"]


# ------------------------------------------------------------ install checks

def test_runtime_bits_check():
    assert install_checks.check_runtime_bits(8)["status"] == install_checks.PASS
    assert install_checks.check_runtime_bits(4)["status"] == install_checks.FAIL


@pytest.mark.parametrize("addresses, status", [
    (["127.0.0.1", "192.0.2.5"], install_checks.PASS),
    (["169.254.3.4"], install_checks.WARN),
    (["127.0.0.1"], install_checks.FAIL),
    ([], install_checks.FAIL),
])
def test_lan_address_check(addresses, status):
    assert install_checks.check_lan_address(addresses)["status"] == status


def test_port_check_reports_a_port_in_use():
    def busy(_port):
        raise OSError(10048, "address in use")

    assert install_checks.check_port_free(8760, bind=lambda _p: None)["status"] == install_checks.PASS
    row = install_checks.check_port_free(8760, bind=busy)
    assert row["status"] == install_checks.WARN and "8760" in row["name"]


def test_disk_check(tmp_path):
    class Usage:
        def __init__(self, free):
            self.free = free

    low = install_checks.check_free_disk(tmp_path / "missing" / "dir", usage=lambda _p: Usage(1024))
    ok = install_checks.check_free_disk(tmp_path, usage=lambda _p: Usage(50 * 1024**3))
    assert low["status"] == install_checks.FAIL
    assert ok["status"] == install_checks.PASS


# ------------------------------------------------------------ repository URLs

def test_documentation_points_at_the_zirp_repository():
    stale = []
    for folder in ("docs", "docs-site"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in {".md", ".html", ".js"} and path.name != "installation-baseline.md":
                if "josiaO/ParkSystem" in path.read_text(encoding="utf-8", errors="ignore"):
                    stale.append(str(path.relative_to(ROOT)))
    assert "josiaO/ParkSystem" not in (ROOT / "README.md").read_text(encoding="utf-8")
    assert stale == []
