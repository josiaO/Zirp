"""The role picked in the Windows installer must reach the desktop and its setup wizard.

Windows PowerShell 5.1 wrote install\\role.json with a UTF-8 byte-order mark;
the launcher read it as plain UTF-8, failed, and silently ignored it. The
wizard then opened unlocked with Site Server preselected on a PC installed as
an Edge Node.
"""

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

ROLE_KEYS = ("SMARTPARK_ROLE_LOCKED", "SMARTPARK_STATION", "SMARTPARK_INSTALLER_ROLE", "SMARTPARK_DEPLOYMENT_PROFILE")
ZIRPCTL = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "bin" / "zirpctl.ps1"


@pytest.fixture
def clean_role_env(monkeypatch):
    for key in ROLE_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield
    for key in ROLE_KEYS:
        os.environ.pop(key, None)


def _write_role(path: Path, *, bom: bool) -> None:
    body = json.dumps({"installer_role": "EDGE", "deployment_role": "EDGE_NODE", "station": "",
                       "deployment_profile": "PRODUCTION"}, indent=4)
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + body.replace("\n", "\r\n").encode("utf-8"))


@pytest.mark.parametrize("bom", [True, False])
def test_role_file_with_or_without_bom_locks_the_role(tmp_path, monkeypatch, clean_role_env, bom):
    from app.desktop import launch

    role = tmp_path / "role.json"
    _write_role(role, bom=bom)
    monkeypatch.setattr(launch, "installed_role_path", lambda: role)
    launch._apply_installed_role()
    assert os.environ.get("SMARTPARK_ROLE_LOCKED") == "EDGE_NODE"
    assert os.environ.get("SMARTPARK_INSTALLER_ROLE") == "EDGE"


def test_zirpctl_writes_role_file_without_bom():
    text = ZIRPCTL.read_text(encoding="utf-8")
    start = text.index("function Write-LauncherConfig")
    body = text[start:text.index("\nfunction ", start + 1)]
    assert "Write-TextFile" in body and "role.json" in body
    assert "Set-Content -Path" not in body


def test_installer_role_lock_reads_the_environment(monkeypatch):
    from app.deployment import installer_role_lock

    monkeypatch.setenv("SMARTPARK_ROLE_LOCKED", "edge_node")
    assert installer_role_lock() == "EDGE_NODE"
    monkeypatch.setenv("SMARTPARK_ROLE_LOCKED", "nonsense")
    assert installer_role_lock() == ""
    monkeypatch.delenv("SMARTPARK_ROLE_LOCKED")
    assert installer_role_lock() == ""


@pytest.mark.parametrize("saved, configured, lock, conflict", [
    ("SITE_SERVER", True, "EDGE_NODE", True),      # the reported case
    ("EDGE_NODE", True, "SITE_SERVER", True),
    ("OPERATOR_CLIENT", True, "EDGE_NODE", True),
    ("EDGE_NODE", True, "EDGE_NODE", False),
    ("SITE_SERVER", False, "EDGE_NODE", False),     # not set up yet: the wizard opens locked anyway
    ("SITE_SERVER", True, "", False),               # no installer role (development, older installs)
])
def test_installer_role_conflict(saved, configured, lock, conflict):
    from app.deployment import DeploymentConfig, installer_role_conflict

    config = DeploymentConfig(role=saved, configured=configured, state="CONFIGURED" if configured else "UNCONFIGURED")
    message = installer_role_conflict(config, lock)
    assert bool(message) is conflict
    if conflict:
        assert "Processing / Edge Node" in message or "Site Server" in message


def test_wizard_opens_locked_to_the_installed_edge_role(tmp_path, monkeypatch, clean_role_env):
    from PySide6.QtWidgets import QApplication

    from app.deployment import DeploymentConfig, installer_role_lock
    from app.desktop import launch
    from app.desktop.setup import SetupWizard

    QApplication.instance() or QApplication([])
    role = tmp_path / "role.json"
    _write_role(role, bom=True)
    monkeypatch.setattr(launch, "installed_role_path", lambda: role)
    launch._apply_installed_role()
    wizard = SetupWizard(DeploymentConfig(), role_locked=installer_role_lock() or None)
    assert wizard.node_radio.isChecked()
    assert not wizard.server_radio.isChecked()
    assert not wizard.server_radio.isEnabled() and not wizard.node_radio.isEnabled()
    assert wizard.startId() == wizard.requirements_id


@pytest.mark.parametrize("saved, lock", [("EDGE_NODE", "SITE_SERVER"), ("SITE_SERVER", "EDGE_NODE"),
                                         ("OPERATOR_CLIENT", "EDGE_NODE"), ("EDGE_NODE", "OPERATOR_CLIENT")])
def test_locked_role_is_the_only_one_checked(saved, lock):
    from PySide6.QtWidgets import QApplication

    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    QApplication.instance() or QApplication([])
    wizard = SetupWizard(DeploymentConfig(role=saved), role_locked=lock)
    checked = {name for name, radio in (("SITE_SERVER", wizard.server_radio), ("EDGE_NODE", wizard.node_radio),
                                        ("OPERATOR_CLIENT", wizard.client_radio)) if radio.isChecked()}
    assert checked == {lock}
