"""Deployment report: hardware states, payments, overall status, redaction, collection."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import deployment_report as dr

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ gates

def _gate(**kw):
    base = dict(enabled=True, mode="PRODUCTION", physical_control_verified=False, last_command=None,
                last_accepted_at=None, now=NOW)
    base.update(kw)
    return dr.gate_state(**base)[0]


def test_gate_states():
    assert _gate(enabled=False) == dr.HW_CONFIGURED
    assert _gate() == dr.HW_CONFIGURED  # configured, never proven
    assert _gate(physical_control_verified=True, mode="COMMISSIONING") == dr.HW_TESTED
    assert _gate(physical_control_verified=True) == dr.HW_TESTED  # production, but no recent command
    assert _gate(last_accepted_at=NOW - timedelta(days=30)) == dr.HW_TESTED
    assert _gate(last_accepted_at=NOW - timedelta(hours=2)) == dr.HW_OPERATIONAL
    assert _gate(mode="SHADOW", last_accepted_at=NOW - timedelta(hours=2)) == dr.HW_TESTED
    failed = {"state": "FAILED", "ok": False, "message": "board did not answer"}
    state, detail = dr.gate_state(enabled=True, mode="PRODUCTION", physical_control_verified=True, last_command=failed,
                                  last_accepted_at=NOW - timedelta(hours=1), now=NOW)
    assert state == dr.HW_ERROR and "board did not answer" in detail


# ---------------------------------------------------------------- cameras

def _camera(**kw):
    base = dict(enabled=True, status="SDK_CONNECTED", last_seen_at=NOW - timedelta(minutes=1), last_error="",
                last_read_at=None, gate_state_value=dr.HW_OPERATIONAL, now=NOW)
    base.update(kw)
    return dr.camera_state(**base)[0]


def test_camera_states():
    assert _camera(enabled=False) == dr.HW_CONFIGURED
    assert _camera(status="SDK_FAILED", last_error="login refused") == dr.HW_ERROR
    assert _camera(status="UNKNOWN", last_seen_at=None) == dr.HW_CONFIGURED
    assert _camera(last_seen_at=NOW - timedelta(hours=2)) == dr.HW_CONFIGURED  # stale contact
    assert _camera() == dr.HW_CONNECTED
    assert _camera(last_read_at=NOW - timedelta(days=3)) == dr.HW_TESTED
    assert _camera(last_read_at=NOW - timedelta(minutes=5), gate_state_value=dr.HW_TESTED) == dr.HW_TESTED
    assert _camera(last_read_at=NOW - timedelta(minutes=5)) == dr.HW_OPERATIONAL
    # Naive timestamps (SQLite) are read as UTC.
    assert _camera(last_seen_at=(NOW - timedelta(minutes=1)).replace(tzinfo=None)) == dr.HW_CONNECTED


# --------------------------------------------------------------- payments

def test_payment_status_is_read_only_and_honest():
    sim = dr.payment_status(mobile_provider="simulated", provider_health={}, kiosk_count=0, public_base_url="")
    assert sim["kiosk_mobile"]["state"] == "Simulated" and sim["kiosk_cash"]["state"] == "Not configured"
    missing = dr.payment_status(mobile_provider="clickpesa", provider_health={"configured": False}, kiosk_count=2,
                                public_base_url="https://pay.example.test")
    assert missing["kiosk_mobile"]["state"] == "Incomplete" and missing["kiosk_cash"]["state"] == "Configured"
    live = dr.payment_status(mobile_provider="clickpesa", provider_health={"configured": True, "available": True, "mode": "LIVE"},
                             kiosk_count=1, public_base_url="")
    assert live["kiosk_mobile"]["state"] == "Live enabled"
    assert "verified only by a real payment" in live["kiosk_mobile"]["detail"]
    assert live["customer_mobile"]["state"] == "Incomplete"  # no public pay page address


# ---------------------------------------------------------- overall status

def _c(category, status):
    return dr.Check(category, "x", status)


def test_overall_status_order():
    assert dr.overall_status([_c("installation", dr.FAIL), _c("configuration", dr.FAIL)], operational=True) == dr.INSTALLATION_FAILED
    assert dr.overall_status([_c("connectivity", dr.FAIL)], operational=True) == dr.CONFIGURATION_INCOMPLETE
    assert dr.overall_status([_c("configuration", dr.WARN)], operational=False) == dr.INSTALLATION_SUCCESSFUL
    assert dr.overall_status([_c("configuration", dr.WARN)], operational=True) == dr.OPERATIONALLY_VERIFIED
    assert dr.overall_status([_c("operation", dr.NOT_CHECKED)], operational=False) == dr.INSTALLATION_SUCCESSFUL


def test_operational_evidence_per_role():
    gate_ok = dr.Device("Barrier / gate", "G1", dr.HW_OPERATIONAL)
    gate_tested = dr.Device("Barrier / gate", "G2", dr.HW_TESTED)
    cam_ok = dr.Device("ALPR camera", "C1", dr.HW_TESTED)
    cam_new = dr.Device("ALPR camera", "C2", dr.HW_CONNECTED)
    assert dr.operational_evidence("COMBINED", [gate_ok, cam_ok], [])[0] is True
    assert dr.operational_evidence("COMBINED", [gate_ok, cam_new], [])[0] is False
    assert dr.operational_evidence("COMBINED", [gate_ok, gate_tested, cam_ok], [])[0] is False
    assert dr.operational_evidence("COMBINED", [], [])[0] is False  # nothing proven, nothing claimed
    assert dr.operational_evidence("SERVER", [gate_ok, gate_tested], [])[0] is True
    assert dr.operational_evidence("KIOSK", [], [])[0] is False
    assert dr.operational_evidence("OPERATOR", [], [])[0] is True
    assert dr.operational_evidence("OPERATOR", [], [_c("connectivity", dr.FAIL)])[0] is False


# --------------------------------------------------------------- redaction

def test_redaction_removes_secrets_and_url_credentials():
    data = {
        "postgres_password": "hunter2", "api_key": "k", "checksum_key": "c", "node_token": "t",
        "checksum_configured": True, "password_set": True, "empty_secret": "",
        "url": "postgresql://zirp:hunter2@192.0.2.10:5432/zirp",
        "nested": [{"credential": "x", "ok": "fine"}],
    }
    clean = dr.redact(data)
    text = json.dumps(clean)
    assert "hunter2" not in text and '"k"' not in text and '"x"' not in text
    assert clean["checksum_configured"] is True and clean["password_set"] is True
    assert clean["empty_secret"] == ""
    assert clean["url"] == "postgresql://192.0.2.10:5432/zirp"
    assert clean["nested"][0]["ok"] == "fine"


# ------------------------------------------------------ hardware from a DB

@pytest.fixture()
def db():
    from app.models import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _seed(db, *, accepted=True, read=True):
    from app.models import Camera, Gate, GateCommandRecord, User, VehicleCapture

    db.add(User(username="admin", password_hash="x"))
    gate = Gate(name="Gate A", mode="PRODUCTION", enabled=True, physical_control_verified=True, site_id=1)
    db.add(gate)
    db.flush()
    camera = Camera(name="Gate A Entry", ip_address="192.0.2.31", gate_id=gate.id, status="SDK_CONNECTED",
                    last_seen_at=NOW - timedelta(minutes=2), site_id=1)
    db.add(camera)
    db.flush()
    if accepted:
        db.add(GateCommandRecord(command_uuid="c1", gate_id=gate.id, state="ACCEPTED", ok=True, dry_run=False,
                                 created_at=NOW - timedelta(hours=1)))
    db.add(GateCommandRecord(command_uuid="c0", gate_id=gate.id, state="ACCEPTED", ok=True, dry_run=True,
                             created_at=NOW - timedelta(minutes=1)))  # dry runs never count
    if read:
        db.add(VehicleCapture(camera_id=camera.id, gate_id=gate.id, plate="T000AAA", created_at=NOW - timedelta(minutes=30)))
    db.commit()
    return gate, camera


def test_collect_hardware_from_records(db):
    _seed(db)
    devices = {d.name: d.state for d in dr.collect_hardware(db, now=NOW)}
    assert devices == {"Gate A": dr.HW_OPERATIONAL, "Gate A Entry": dr.HW_OPERATIONAL}


def test_collect_hardware_dry_runs_and_missing_reads_are_not_evidence(db):
    _seed(db, accepted=False, read=False)
    devices = {d.name: d.state for d in dr.collect_hardware(db, now=NOW)}
    assert devices == {"Gate A": dr.HW_TESTED, "Gate A Entry": dr.HW_CONNECTED}


def test_edge_node_only_sees_its_assigned_gates(db):
    from app.models import Gate, Node, NodeGateAssignment

    gate, _camera = _seed(db)
    other = Gate(name="Gate B", mode="PRODUCTION", site_id=1)
    db.add(other)
    node = Node(node_id="node-test-1", site_id=1)
    db.add(node)
    db.flush()
    db.add(NodeGateAssignment(node_id=node.id, gate_id=gate.id, enabled=True))
    db.commit()
    names = {d.name for d in dr.collect_hardware(db, now=NOW, node_id="node-test-1", edge_node=True)}
    assert names == {"Gate A", "Gate A Entry"}
    assert {d.name for d in dr.collect_hardware(db, now=NOW, node_id="someone-else", edge_node=True)} == set()


# ------------------------------------------------------------ full collect

class _Ctx:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *exc):
        return False


def _server_deployment(tmp_path):
    from app.database_config import DatabaseConfig
    from app.deployment import DeploymentConfig

    return DeploymentConfig(configured=True, state="CONFIGURED", role="SITE_SERVER", installation_id="install-1",
                            database=DatabaseConfig(engine="sqlite", sqlite_path=str(tmp_path / "zirp.db")))


def _probes(db, *, services="RUNNING", live=200, preflight_ok=True):
    def http_get(url):
        if url.endswith("/health/ready"):
            return 200, {"status": "ready"}
        return live, {}

    return dr.Probes(
        http_get=http_get,
        service_state=lambda name: services if isinstance(services, str) else services.get(name, "RUNNING"),
        task_exists=lambda name: False,
        preflight=lambda *a, **k: {"ok": preflight_ok, "error": "" if preflight_ok else "connection refused",
                                   "remediation": "" if preflight_ok else "Start PostgreSQL.",
                                   "migration": {"up_to_date": True, "revision": "r1", "head": "r1"}},
        open_db=lambda _config: _Ctx(db),
        detect_postgres=lambda: [],
        now=lambda: NOW,
    )


@pytest.fixture()
def quiet_payments(monkeypatch):
    monkeypatch.setattr(dr, "_payments", lambda kiosks, policy: dr.payment_status(
        mobile_provider="simulated", provider_health={}, kiosk_count=kiosks, public_base_url=""))


def test_collect_operationally_verified_site_server(tmp_path, db, quiet_payments):
    _seed(db)
    report = dr.collect(probes=_probes(db), deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    assert report["overall_status"] == dr.OPERATIONALLY_VERIFIED, report["checks"]
    assert report["role"] == "Site Server"
    assert report["payments"]["kiosk_mobile"]["state"] == "Simulated"


def test_collect_installation_successful_without_operation(tmp_path, db, quiet_payments):
    _seed(db, accepted=False)
    report = dr.collect(probes=_probes(db), deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    assert report["overall_status"] == dr.INSTALLATION_SUCCESSFUL
    assert "Gate A" in report["operational_reason"]


def test_collect_optional_services_missing_is_not_a_failure(tmp_path, db, quiet_payments):
    _seed(db)
    services = {dr.SERVICE_CACHE: "NOT INSTALLED", dr.SERVICE_MEDIA: "NOT INSTALLED"}
    report = dr.collect(probes=_probes(db, services=services), deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    assert report["overall_status"] == dr.OPERATIONALLY_VERIFIED


def test_collect_failure_categories(tmp_path, db, quiet_payments):
    _seed(db)
    deployment = _server_deployment(tmp_path)
    stopped = dr.collect(probes=_probes(db, services={dr.SERVICE_SITE: "STOPPED"}), deployment=deployment, data_dir=tmp_path)
    assert stopped["overall_status"] == dr.CONFIGURATION_INCOMPLETE
    missing = dr.collect(probes=_probes(db, services={dr.SERVICE_SITE: "NOT INSTALLED"}), deployment=deployment, data_dir=tmp_path)
    assert missing["overall_status"] == dr.INSTALLATION_FAILED
    no_db = dr.collect(probes=_probes(db, preflight_ok=False), deployment=deployment, data_dir=tmp_path)
    assert no_db["overall_status"] == dr.CONFIGURATION_INCOMPLETE
    assert any(c["name"] == "Database connection" and c["remediation"] == "Start PostgreSQL." for c in no_db["checks"])


def test_collect_unconfigured_and_interrupted_activation(tmp_path, db, quiet_payments):
    from app.deployment import DeploymentConfig

    report = dr.collect(probes=_probes(db), deployment=DeploymentConfig(), data_dir=tmp_path)
    assert report["overall_status"] == dr.CONFIGURATION_INCOMPLETE
    (tmp_path / "install").mkdir()
    (tmp_path / "install" / "activation-in-progress.json").write_text(
        json.dumps({"version": "9.9.9", "started": "2026-06-01T10:00:00Z"}), encoding="utf-8")
    report = dr.collect(probes=_probes(db), deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    assert report["overall_status"] == dr.INSTALLATION_FAILED
    assert any("9.9.9" in c["detail"] for c in report["checks"] if c["status"] == dr.FAIL)


def test_operator_workstation_checks_the_paired_site_server(tmp_path, db):
    from app.deployment import DeploymentConfig

    deployment = DeploymentConfig(configured=True, state="CONFIGURED", role="OPERATOR_CLIENT",
                                  server_base_url="http://192.0.2.10:8760", paired_server_id="server-1")
    identity = {"server_installation_id": "server-1", "site_name": "Test Site"}
    probes = dr.Probes(http_get=lambda url: (200, identity), service_state=lambda n: "RUNNING", now=lambda: NOW)
    report = dr.collect(probes=probes, deployment=deployment, data_dir=tmp_path)
    assert report["overall_status"] == dr.OPERATIONALLY_VERIFIED
    assert report["role"] == "Operator Workstation"
    wrong = dr.Probes(http_get=lambda url: (200, {"server_installation_id": "other"}), now=lambda: NOW)
    assert dr.collect(probes=wrong, deployment=deployment, data_dir=tmp_path)["overall_status"] == dr.CONFIGURATION_INCOMPLETE

    def down(url):
        raise ConnectionRefusedError()

    unreachable = dr.collect(probes=dr.Probes(http_get=down, now=lambda: NOW), deployment=deployment, data_dir=tmp_path)
    assert unreachable["overall_status"] == dr.CONFIGURATION_INCOMPLETE


def test_kiosk_role_never_claims_operational(tmp_path):
    from app.deployment import DeploymentConfig

    deployment = DeploymentConfig(configured=True, state="CONFIGURED", role="OPERATOR_CLIENT", station="KIOSK",
                                  server_base_url="http://192.0.2.10:8760")
    probes = dr.Probes(http_get=lambda url: (200, {"server_installation_id": "s"}), now=lambda: NOW)
    report = dr.collect(probes=probes, deployment=deployment, data_dir=tmp_path)
    assert report["role"] == "Windows Payment Kiosk"
    assert report["overall_status"] == dr.INSTALLATION_SUCCESSFUL


def test_written_report_has_no_secrets(tmp_path, db, quiet_payments, monkeypatch):
    _seed(db)
    deployment = _server_deployment(tmp_path)
    report = dr.collect(probes=_probes(db), deployment=deployment, data_dir=tmp_path)
    report["database"]["password"] = "hunter2"  # a value that slipped in is caught by redact()
    report = dr.redact(report)
    md, js = dr.write_report(report, tmp_path / "out")
    assert (tmp_path / "out" / "deployment-report-latest.md").read_text(encoding="utf-8") == md.read_text(encoding="utf-8")
    for path in (md, js):
        assert "hunter2" not in path.read_text(encoding="utf-8")
    assert "Operationally Verified" in md.read_text(encoding="utf-8")
    assert not list((tmp_path / "out").glob("*.partial"))


# -------------------------------------------------------------- zirpctl

ZIRPCTL = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "bin" / "zirpctl.ps1"


def test_zirpctl_has_report_and_activation_marker():
    text = ZIRPCTL.read_text(encoding="ascii")
    assert '"report" { Invoke-DeploymentReport }' in text
    assert "activation-in-progress.json" in text
    assert "interrupted-activation-detected" in text
    # The marker is removed on success, on a recorded failure, when a pre-check
    # stops activation before the switch, and after a healthy rollback.
    assert text.count("Remove-Item $ActivationMarker") == 4


def test_zirpctl_parses():
    import shutil

    shell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell not available")
    script = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
              f"'{ZIRPCTL}', [ref]$null, [ref]$e); if ($e) {{ $e | ForEach-Object {{ $_.ToString() }}; exit 1 }}")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                            text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stdout + result.stderr



def test_compiled_release_counts_as_installed(tmp_path, db, quiet_payments, monkeypatch):
    """Installed releases ship app/__init__.pyc only; that is not "missing files"."""
    root = tmp_path / "versions" / "9.9.9"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.pyc").write_bytes(b"")
    (root / "python64").mkdir()
    (root / "python64" / "python.exe").write_bytes(b"")
    monkeypatch.setattr("app.config.install_directory", lambda: root)
    report = dr.collect(probes=_probes(db), deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    files = next(c for c in report["checks"] if c["name"] == "Installation files")
    assert files["status"] == dr.PASS, files


def test_a_service_still_starting_is_a_warning_not_a_failure(tmp_path, db, quiet_payments):
    """The report runs seconds after activation starts the services."""
    report = dr.collect(probes=_probes(db, services={dr.SERVICE_SITE: "START_PENDING"}),
                        deployment=_server_deployment(tmp_path), data_dir=tmp_path)
    site = next(c for c in report["checks"] if c["name"] == f"Service {dr.SERVICE_SITE}")
    assert site["status"] == dr.WARN and site["detail"] == "still starting"
