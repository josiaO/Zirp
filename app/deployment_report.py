"""Role-specific deployment verification and the deployment report.

Run on any Zirp computer:

    python -m app.deployment_report            (writes the report, prints its path)
    zirpctl report                             (same, from the installed tool)

It writes ``logs\\install\\deployment-report-<time>.md`` and ``.json`` (and a
``deployment-report-latest`` copy) under the Zirp data folder.

What it promises:

* Every check reports what it measured. A check that could not run is
  NOT CHECKED, never PASS. Checks that do not apply to this role are not run.
* Hardware is reported from evidence Zirp already records: camera
  connection state and last contact, plate reads per camera, gate mode,
  verified barrier control and durable barrier command results. A device is
  never OPERATIONAL just because it is configured.
* Overall status is one of: Installation Failed, Configuration Incomplete,
  Installation Successful, Operationally Verified, decided in that order.
* No password, key, token or credential reaches the report: values are
  never read into it, and a final redaction pass enforces that.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

PASS, WARN, FAIL, NOT_CHECKED = "PASS", "WARN", "FAIL", "NOT CHECKED"

INSTALLATION_FAILED = "Installation Failed"
CONFIGURATION_INCOMPLETE = "Configuration Incomplete"
INSTALLATION_SUCCESSFUL = "Installation Successful"
OPERATIONALLY_VERIFIED = "Operationally Verified"

# Hardware commissioning states, weakest to strongest, plus ERROR.
HW_NOT_CONFIGURED = "Not configured"
HW_CONFIGURED = "Configured"
HW_CONNECTED = "Connected"
HW_TESTED = "Tested"
HW_OPERATIONAL = "Operational"
HW_ERROR = "Error"

CONNECTED_WITHIN = timedelta(minutes=10)
RECENT_READ_WITHIN = timedelta(hours=24)
RECENT_GATE_COMMAND_WITHIN = timedelta(days=7)

SERVICE_SITE = "SmartParkSiteService"
SERVICE_MEDIA = "SmartParkMediaService"
SERVICE_WORKER = "SmartParkRecognitionWorker"
SERVICE_HVX = "SmartParkHvxHost"
SERVICE_PORTAL = "SmartParkPortal"
SERVICE_CACHE = "SmartParkCache"
HVX_TASK = "SmartPark HVX Host"
NODE_SCHEMA_TABLES = ("nodes", "node_auth_sessions", "node_gate_assignments")

_SECRET_KEY = re.compile(r"pass(word)?|secret|api_?key|checksum|token|credential", re.IGNORECASE)
_URL_USERINFO = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)


@dataclass
class Check:
    category: str  # installation | configuration | connectivity | operation
    name: str
    status: str
    detail: str = ""
    remediation: str = ""


@dataclass
class Device:
    kind: str
    name: str
    state: str
    detail: str = ""


# ------------------------------------------------------------ hardware

def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def gate_state(*, enabled: bool, mode: str, physical_control_verified: bool, last_command: dict | None,
               last_accepted_at: datetime | None, now: datetime) -> tuple[str, str]:
    """Barrier state from gate settings and the durable command log.

    ``last_command`` is the newest non-dry-run command ({state, ok, message}).
    """
    mode = str(mode or "").upper()
    if not enabled:
        return HW_CONFIGURED, "disabled"
    if last_command and str(last_command.get("state") or "").upper() == "FAILED":
        return HW_ERROR, f"last barrier command failed: {str(last_command.get('message') or '')[:120]}"
    tested = bool(physical_control_verified) or last_accepted_at is not None
    if not tested:
        return HW_CONFIGURED, f"mode {mode or '?'}; barrier control not verified yet"
    recent = last_accepted_at is not None and now - _aware(last_accepted_at) <= RECENT_GATE_COMMAND_WITHIN
    if mode == "PRODUCTION" and recent:
        return HW_OPERATIONAL, "production mode, barrier commands accepted recently"
    if mode != "PRODUCTION":
        return HW_TESTED, f"barrier control verified; gate is in {mode or 'unknown'} mode, not PRODUCTION"
    return HW_TESTED, "production mode, but no accepted barrier command in the last 7 days"


def camera_state(*, enabled: bool, status: str, last_seen_at: datetime | None, last_error: str,
                 last_read_at: datetime | None, gate_state_value: str | None, now: datetime) -> tuple[str, str]:
    """Camera state from its connection status, last contact and plate reads."""
    status = str(status or "").upper()
    if not enabled:
        return HW_CONFIGURED, "disabled"
    if status in {"SDK_FAILED", "OFFLINE"}:
        return HW_ERROR, (last_error or status.lower())[:160]
    seen = _aware(last_seen_at)
    connected = status in {"SDK_CONNECTED", "VIDEO_CONNECTED", "DEGRADED"} and seen is not None and now - seen <= CONNECTED_WITHIN
    if not connected:
        when = seen.isoformat(timespec="minutes") if seen else "never"
        return HW_CONFIGURED, f"not connected now (status {status or 'UNKNOWN'}, last contact {when})"
    read = _aware(last_read_at)
    if read is None:
        return HW_CONNECTED, "connected; no plate read recorded yet"
    if read and now - read <= RECENT_READ_WITHIN and gate_state_value == HW_OPERATIONAL:
        return HW_OPERATIONAL, "connected, reading plates, gate operational"
    note = "connected and has read plates"
    if now - read > RECENT_READ_WITHIN:
        note += f" (last read {read.isoformat(timespec='minutes')})"
    if gate_state_value != HW_OPERATIONAL:
        note += "; its gate is not operational" if gate_state_value else "; not assigned to a gate"
    return HW_TESTED, note


def collect_hardware(db, *, now: datetime, node_id: str = "", edge_node: bool = False) -> list[Device]:
    """Cameras, barriers and kiosks from the site database (read-only)."""
    from sqlalchemy import func, select

    from app.models import Camera, Gate, GateCommandRecord, KioskDevice, Node, NodeGateAssignment, VehicleCapture

    gates = list(db.scalars(select(Gate).order_by(Gate.id)))
    if edge_node:
        owned = set(db.scalars(
            select(NodeGateAssignment.gate_id).join(Node, Node.id == NodeGateAssignment.node_id)
            .where(Node.node_id == node_id, NodeGateAssignment.enabled == True)  # noqa: E712
        ))
        gates = [g for g in gates if g.id in owned]
    devices: list[Device] = []
    gate_states: dict[int, str] = {}
    for gate in gates:
        last = db.scalars(
            select(GateCommandRecord).where(GateCommandRecord.gate_id == gate.id, GateCommandRecord.dry_run == False)  # noqa: E712
            .order_by(GateCommandRecord.id.desc()).limit(1)
        ).first()
        accepted_at = db.scalar(
            select(func.max(GateCommandRecord.created_at)).where(
                GateCommandRecord.gate_id == gate.id, GateCommandRecord.dry_run == False,  # noqa: E712
                GateCommandRecord.state == "ACCEPTED", GateCommandRecord.ok == True,  # noqa: E712
            )
        )
        state, detail = gate_state(
            enabled=bool(gate.enabled), mode=gate.mode, physical_control_verified=bool(gate.physical_control_verified),
            last_command={"state": last.state, "ok": last.ok, "message": last.message} if last else None,
            last_accepted_at=accepted_at, now=now,
        )
        gate_states[gate.id] = state
        devices.append(Device("Barrier / gate", gate.name, state, detail))
    camera_query = select(Camera).order_by(Camera.id)
    cameras = list(db.scalars(camera_query))
    if edge_node:
        cameras = [c for c in cameras if c.gate_id in gate_states]
    for camera in cameras:
        last_read = db.scalar(
            select(func.max(VehicleCapture.created_at)).where(VehicleCapture.camera_id == camera.id, VehicleCapture.plate != "")
        )
        state, detail = camera_state(
            enabled=bool(camera.enabled), status=camera.status, last_seen_at=camera.last_seen_at,
            last_error=camera.last_error or "", last_read_at=last_read,
            gate_state_value=gate_states.get(camera.gate_id) if camera.gate_id else None, now=now,
        )
        devices.append(Device("ALPR camera", camera.name, state, detail))
    if not edge_node:
        # A deleted kiosk is kept only for its money records; it is not a device.
        for kiosk in db.scalars(select(KioskDevice).where(KioskDevice.status != "DELETED").order_by(KioskDevice.id)):
            seen = _aware(kiosk.last_seen_at)
            if kiosk.revoked_at is not None or str(kiosk.status).upper() != "ACTIVE":
                devices.append(Device("Payment kiosk", kiosk.name or kiosk.device_id, HW_CONFIGURED, "revoked or inactive"))
            elif seen is not None and now - seen <= CONNECTED_WITHIN:
                devices.append(Device("Payment kiosk", kiosk.name or kiosk.device_id, HW_CONNECTED,
                                      f"{kiosk.kind.lower()} kiosk signed in recently; its printer and cash devices are checked at the kiosk"))
            else:
                devices.append(Device("Payment kiosk", kiosk.name or kiosk.device_id, HW_CONFIGURED,
                                      f"{kiosk.kind.lower()} kiosk enrolled; not seen in the last 10 minutes"))
    return devices


# ------------------------------------------------------------ payments

def payment_status(*, mobile_provider: str, provider_health: dict, kiosk_count: int, public_base_url: str) -> dict:
    """Payment integration status. Read-only: nothing is enabled here."""
    provider = str(mobile_provider or "simulated").lower()
    if provider == "simulated":
        mobile = {"state": "Simulated", "detail": "no real money; choose ClickPesa in Settings > Payments to go live"}
    elif provider == "test":
        mobile = {"state": "Simulated", "detail": "test money: nobody is charged and the exit still opens"}
    else:
        health = provider_health or {}
        if not health.get("configured"):
            mobile = {"state": "Incomplete", "detail": f"{provider}: client id, API key or checksum key missing"}
        elif health.get("mode") == "LIVE" and health.get("available"):
            mobile = {"state": "Live enabled", "detail": f"{provider}: real-money collection switched on; "
                      "verified only by a real payment and its callback"}
        elif health.get("available"):
            mobile = {"state": "Configured", "detail": f"{provider}: configured, {str(health.get('mode') or '').lower()} mode"}
        else:
            mobile = {"state": "Configured, not available", "detail": f"{provider}: {health.get('reason') or 'not available'}"}
    customer = dict(mobile)
    if mobile["state"] != "Simulated" and not str(public_base_url or "").strip():
        customer = {"state": "Incomplete", "detail": "the public pay page address (public base URL) is not set"}
    return {
        "kiosk_cash": {
            "state": "Configured" if kiosk_count else "Not configured",
            "detail": f"{kiosk_count} kiosk device(s) enrolled" if kiosk_count else "no kiosk enrolled",
        },
        "kiosk_mobile": mobile,
        "customer_mobile": customer,
        "provider": provider,
    }


# ------------------------------------------------------------- overall

def overall_status(checks: list[Check], *, operational: bool) -> str:
    if any(c.status == FAIL and c.category == "installation" for c in checks):
        return INSTALLATION_FAILED
    if any(c.status == FAIL for c in checks):
        return CONFIGURATION_INCOMPLETE
    return OPERATIONALLY_VERIFIED if operational else INSTALLATION_SUCCESSFUL


def operational_evidence(role_key: str, devices: list[Device], checks: list[Check]) -> tuple[bool, str]:
    """Whether this computer's own job is proven to work, and why not."""
    if any(c.status == FAIL for c in checks):
        return False, "some checks failed"
    gates = [d for d in devices if d.kind == "Barrier / gate"]
    cameras = [d for d in devices if d.kind == "ALPR camera"]
    if role_key in {"OPERATOR"}:
        return True, "Site Server reachable and identity verified"
    if role_key == "KIOSK":
        return False, "the kiosk's printer, scanner and payment devices are verified at the kiosk, not by this report"
    if not gates:
        return False, "no gate is configured" + (" or assigned to this node" if role_key == "EDGE" else "")
    not_ready = [g.name for g in gates if g.state != HW_OPERATIONAL]
    if role_key in {"COMBINED", "EDGE"}:
        not_ready += [c.name for c in cameras if c.state not in {HW_TESTED, HW_OPERATIONAL}]
    elif role_key == "SERVER":
        if any(g.state == HW_OPERATIONAL for g in gates):
            return True, "the site has operational gates"
        return False, "no gate on the site is operational yet"
    if not_ready:
        return False, "not operational yet: " + ", ".join(not_ready[:8])
    return True, "all gates operational and cameras reading plates"


# ------------------------------------------------------------- redaction

def redact(value: Any, *, key: str = "") -> Any:
    if key and _SECRET_KEY.search(key) and not key.endswith(("_set", "_configured")):
        return "[redacted]" if value not in (None, "", False) else value
    if isinstance(value, dict):
        return {k: redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _URL_USERINFO.sub(lambda m: m.group("scheme"), value)
    return value


# -------------------------------------------------------------- probes

def _http_get(url: str, timeout: float = 4.0) -> tuple[int, dict]:
    import httpx

    response = httpx.get(url, timeout=timeout, trust_env=False)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body if isinstance(body, dict) else {}


def _service_state(name: str) -> str:
    if os.name != "nt":
        return "NOT WINDOWS"
    try:
        out = subprocess.run(["sc.exe", "query", name], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return "UNKNOWN"
    for line in out.splitlines():
        if line.strip().upper().startswith("STATE"):
            return line.split()[-1].upper()
    return "NOT INSTALLED"


def _task_exists(name: str) -> bool:
    if os.name != "nt":
        return False
    try:
        return subprocess.run(["schtasks.exe", "/query", "/tn", name], capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass
class Probes:
    http_get: Callable[[str], tuple[int, dict]] = _http_get
    service_state: Callable[[str], str] = _service_state
    task_exists: Callable[[str], bool] = _task_exists
    preflight: Callable[..., dict] | None = None
    open_db: Callable[[Any], Any] | None = None  # DatabaseConfig -> Session context manager
    detect_postgres: Callable[[], list] | None = None
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def _default_open_db(config):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from app.database_config import database_url

    url = database_url(config)
    kwargs = {"future": True, "poolclass": NullPool}
    if url.startswith("postgresql"):
        kwargs["connect_args"] = {"connect_timeout": 5}
    engine = create_engine(url, **kwargs)

    class _Ctx:
        def __enter__(self_inner):
            self_inner.session = Session(engine)
            return self_inner.session

        def __exit__(self_inner, *exc):
            self_inner.session.close()
            engine.dispose()
            return False

    return _Ctx()


# ---------------------------------------------------------------- collect

def _installer_role(data_dir: Path, deployment) -> str:
    try:
        data = json.loads((data_dir / "install" / "role.json").read_text(encoding="utf-8-sig"))
        key = str(data.get("installer_role") or "").upper()
        if key:
            return key
    except (OSError, ValueError):
        pass
    if deployment.role == "EDGE_NODE":
        return "EDGE"
    if deployment.role == "OPERATOR_CLIENT":
        return "KIOSK" if deployment.station == "KIOSK" else "OPERATOR"
    return "COMBINED"


def _product_version() -> str:
    from app.config import install_directory, settings

    marker = install_directory() / "VERSION"
    if marker.is_file():
        return marker.read_text(encoding="utf-8").strip()
    return f"{settings.app_version} (development checkout)"


def _recovery_info(data_dir: Path) -> dict:
    from app.services.database_dump import backup_files

    info: dict[str, Any] = {"backups": {}, "previous_version": "", "recent_events": []}
    for label in ("pre-upgrade", "pre-setup"):
        folder = data_dir / "backups" / label
        files = backup_files(folder)
        info["backups"][label] = [{"file": str(p), "utc": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="minutes")}
                                  for p in files[:3]]
    try:
        state = json.loads((data_dir / "install" / "state.json").read_text(encoding="utf-8-sig"))
        info["previous_version"] = str(state.get("PreviousVersion") or "")
    except (OSError, ValueError):
        pass
    history = data_dir / "logs" / "install" / "history.jsonl"
    try:
        lines = history.read_text(encoding="utf-8-sig").splitlines()[-5:]
        info["recent_events"] = [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError):
        pass
    info["rollback"] = r'& "C:\Program Files\Zirp\bin\zirpctl.ps1" rollback [-RestoreDatabase]'
    return info


def collect(*, probes: Probes | None = None, deployment=None, data_dir: Path | None = None) -> dict:
    from app.config import settings
    from app.database_config import is_this_computer, preflight as _preflight
    from app.deployment import deployment_role_label, load_deployment_config, role_profile
    from app.install_checks import check_free_disk, check_runtime_bits

    probes = probes or Probes()
    deployment = deployment or load_deployment_config()
    data_dir = Path(data_dir or settings.data_dir)
    now = probes.now()
    role_key = _installer_role(data_dir, deployment)
    try:
        profile = role_profile(role_key)
    except ValueError:
        profile = role_profile("COMBINED")
    is_server = deployment.role == "SITE_SERVER"
    is_edge = deployment.role == "EDGE_NODE"
    has_db = is_server or is_edge
    checks: list[Check] = []
    add = lambda *a, **k: checks.append(Check(*a, **k))  # noqa: E731

    # ---------------------------------------------------------- installation
    if platform.system() == "Windows":
        build = getattr(sys, "getwindowsversion", lambda: None)()
        ok = build is None or (build.major, build.build) >= (10, 17763)
        add("installation", "Windows version", PASS if ok else FAIL, platform.platform(),
            "" if ok else "Zirp needs Windows 10 1809 or later, 64-bit.")
    else:
        add("installation", "Windows version", WARN, f"{platform.system()}: not a Windows deployment (development)")
    bits = check_runtime_bits()
    add("installation", bits["name"], bits["status"], bits["detail"])
    from app.config import install_directory

    root = install_directory()
    packaged = root.parent.name == "versions"
    # Installed releases ship compiled modules (app/__init__.pyc), a checkout the source.
    has_app = (root / "app" / "__init__.py").exists() or (root / "app" / "__init__.pyc").exists()
    missing = ([] if has_app else ["app/__init__.py"]) + [
        p for p in (("python64/python.exe",) if packaged else ()) if not (root / p).exists()
    ]
    add("installation", "Installation files", FAIL if missing else (PASS if packaged else WARN),
        f"missing: {', '.join(missing)}" if missing else (str(root) if packaged else f"{root} (development checkout, not an installed release)"),
        "Run the installer again and choose Repair." if missing else "")
    marker = data_dir / "install" / "activation-in-progress.json"
    if marker.is_file():
        try:
            pending = json.loads(marker.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pending = {}
        add("installation", "Last installation finished", FAIL,
            f"activation of {pending.get('version', '?')} started {pending.get('started', '?')} did not finish",
            "Run the same installer again (it repairs the activation), or roll back with zirpctl rollback.")
    else:
        add("installation", "Last installation finished", PASS, "no interrupted activation")
    if has_db:
        required = [SERVICE_SITE]
        optional = []
        if profile.cameras:
            required.append(SERVICE_WORKER)
            # Registered only when the release bundles Redis / MediaMTX.
            optional = [SERVICE_CACHE, SERVICE_MEDIA]
        if is_server:
            required.append(SERVICE_PORTAL)
        services = {name: probes.service_state(name) for name in required + optional}
        hvx = probes.service_state(SERVICE_HVX) if profile.cameras else ""
        for name, state in services.items():
            if state == "NOT WINDOWS":
                add("installation", f"Service {name}", NOT_CHECKED, "not a Windows computer")
            elif state == "NOT INSTALLED" and name in optional:
                add("installation", f"Service {name}", PASS, "not part of this release (optional)")
            elif state == "NOT INSTALLED":
                add("installation", f"Service {name}", FAIL, "not registered", "Run the installer again (Repair).")
            elif state == "START_PENDING":
                # The report runs seconds after activation started the services.
                add("operation", f"Service {name}", WARN, "still starting",
                    f"If it is not running in a minute, read logs\\services\\{name}*.log.")
            else:
                add("operation", f"Service {name}", PASS if state == "RUNNING" else FAIL, state.lower(),
                    "" if state == "RUNNING" else f"Start it (zirpctl services start) and read logs\\services\\{name}*.log if it stops.")
        if profile.cameras and hvx not in {"NOT WINDOWS"}:
            if hvx == "NOT INSTALLED":
                ok = probes.task_exists(HVX_TASK)
                add("installation", "Camera SDK host", PASS if ok else WARN,
                    "runs as a sign-in task" if ok else "neither service nor sign-in task found",
                    "" if ok else "Run the installer again; needed only for SDK cameras.")
            else:
                add("operation", "Camera SDK host", PASS if hvx == "RUNNING" else WARN, f"service {hvx.lower()}")
    else:
        services = {}

    # --------------------------------------------------------- configuration
    configured = deployment.configured and deployment.state == "CONFIGURED"
    add("configuration", "Deployment configuration", PASS if configured else FAIL,
        f"{deployment_role_label(deployment.role, deployment.station)}, state {deployment.state}",
        "" if configured else "Open Zirp and complete the setup wizard.")
    if is_server:
        disk = check_free_disk(data_dir)
        add("configuration", "Free disk space", disk["status"], disk["detail"],
            "" if disk["status"] == PASS else "Free disk space; photos and backups need room.")
        if deployment.lan_address:
            here = is_this_computer(deployment.lan_address)
            add("configuration", "Site LAN address", PASS if here else FAIL,
                f"{deployment.lan_interface or 'adapter'} {deployment.lan_address}" + ("" if here else " is no longer on this computer"),
                "" if here else "The address changed: set a static address or DHCP reservation, or rerun setup to pick the adapter.")
        else:
            add("configuration", "Site LAN address", WARN, "no LAN adapter recorded (set up with an older version)",
                "Run setup again to record the site LAN adapter.")

    # -------------------------------------------------------------- database
    database: dict[str, Any] = {}
    devices: list[Device] = []
    payments: dict = {}
    site: dict = {}
    if has_db:
        config = deployment.database
        database = {"engine": config.display_name}
        if config.is_sqlite:
            database["location"] = str(config.sqlite_file())
            add("configuration", "Database engine", WARN if is_server else FAIL,
                "SQLite (development / demo / evaluation only)",
                "A production site needs PostgreSQL; see docs/database.md.")
        else:
            database["server"] = f"{config.postgres_host}:{config.postgres_port}/{config.postgres_database} as {config.postgres_username}"
            if is_this_computer(config.postgres_host):
                from app.postgres_assistant import detect_installations

                found = (probes.detect_postgres or detect_installations)()
                running = [i for i in found if i.service_status == "RUNNING"]
                add("operation", "PostgreSQL service", PASS if running else FAIL,
                    ", ".join(i.summary() for i in found) or "no PostgreSQL installation found",
                    "" if running else "Start the postgresql-x64-<version> service (services.msc).")
        result = (probes.preflight or _preflight)(
            config, initialize=False, required_tables=NODE_SCHEMA_TABLES if is_edge else (),
        ) if configured else {"ok": False, "error": "not configured"}
        database["connected"] = bool(result.get("ok"))
        database["server_major"] = result.get("server_major")
        migration = result.get("migration") or {}
        database["schema_revision"] = migration.get("revision")
        database["schema_head"] = migration.get("head")
        if not configured:
            add("connectivity", "Database connection", NOT_CHECKED, "deployment not configured")
        else:
            add("connectivity", "Database connection", PASS if result.get("ok") else FAIL,
                result.get("error") or "connected, read/write test passed",
                result.get("remediation") or ("" if result.get("ok") else "See docs/database.md, 'Letting Edge Nodes connect'."))
            for warning in result.get("warnings") or []:
                add("configuration", "Database warning", WARN, warning)
            if result.get("ok"):
                current = bool(migration.get("up_to_date"))
                add("configuration", "Database schema", PASS if current else (FAIL if is_edge else WARN),
                    f"revision {migration.get('revision')} (newest {migration.get('head')})",
                    "" if current else ("Upgrade the Site Server first." if is_edge else
                                        "The Site Service upgrades it on start after a backup; restart it."))
        if configured and result.get("ok"):
            try:
                open_db = probes.open_db or _default_open_db
                with open_db(config) as db:
                    from sqlalchemy import func, select

                    from app.models import KioskDevice, User
                    from app.services.site_policy import site_policy

                    devices = collect_hardware(db, now=now, node_id=str(settings.node_id), edge_node=is_edge)
                    policy = site_policy(db)
                    site = {k: policy.get(k) for k in ("name", "site_code", "country", "currency", "timezone", "language", "plate_validation")}
                    if is_server:
                        from app.services.users import SERVICE_ACCOUNT_PREFIX
                        users = db.scalar(select(func.count(User.id)).where(~User.username.startswith(SERVICE_ACCOUNT_PREFIX))) or 0
                        add("configuration", "Administrator account", PASS if users else FAIL,
                            f"{users} user account(s)", "" if users else "Run setup again to create the administrator.")
                        add("configuration", "Site identity", PASS if policy.get("site_code") else WARN,
                            f"{policy.get('name')} ({policy.get('site_code') or 'no site code'}), {policy.get('currency')}, {policy.get('timezone')}",
                            "" if policy.get("site_code") else "Set a site code in the setup wizard.")
                        kiosks = db.scalar(select(func.count(KioskDevice.id)).where(KioskDevice.revoked_at.is_(None))) or 0
                        payments = _payments(kiosks, policy)
            except Exception as exc:  # noqa: BLE001 - report, do not crash
                add("operation", "Hardware and site records", NOT_CHECKED, f"could not read: {str(exc)[:200]}")

    # ------------------------------------------------------------- the API
    if has_db:
        local = f"http://127.0.0.1:{int(deployment.server_bind_port or settings.api_port)}"
        _api_checks(add, probes, local, "This computer's API", ready=True)
    if is_edge or not has_db:
        base = str(deployment.server_base_url or "").rstrip("/")
        if base:
            ok = _api_checks(add, probes, base, "Site Server API", ready=False)
            if ok and not has_db:
                try:
                    status, identity = probes.http_get(f"{base}/deployment/info")
                    expected = deployment.paired_server_id
                    got = str(identity.get("server_installation_id") or identity.get("installation_id") or "")
                    match = status == 200 and (not expected or got == expected)
                    add("connectivity", "Site Server identity", PASS if match else FAIL,
                        f"{identity.get('site_name') or '?'}" + ("" if match else " (not the Site Server this computer was paired with)"),
                        "" if match else "Run setup again and pair with the right Site Server.")
                except Exception as exc:  # noqa: BLE001
                    add("connectivity", "Site Server identity", FAIL, str(exc)[:160])
        else:
            add("connectivity", "Site Server API", FAIL, "no Site Server address configured", "Run setup on this computer.")
    if is_edge:
        add("configuration", "Edge Node identity", PASS if deployment.node_username and deployment.paired_server_id else FAIL,
            f"node account {deployment.node_username or 'missing'}, paired with {deployment.paired_server_id or 'nothing'}",
            "" if deployment.node_username else "Run setup on this Edge Node.")

    operational, why = operational_evidence(role_key, devices, checks)
    status = overall_status(checks, operational=operational)
    report = {
        "generated_utc": now.isoformat(timespec="seconds"),
        "zirp_version": _product_version(),
        "role": profile.label,
        "role_key": role_key,
        "overall_status": status,
        "operational_reason": why,
        "machine": {
            "computer_name": socket.gethostname(),
            "installation_id": deployment.installation_id,
            "site_name": site.get("name") or deployment.site_name,
            "site_id": deployment.site_id or deployment.paired_site_id,
        },
        "network": {"lan_interface": deployment.lan_interface, "lan_address": deployment.lan_address,
                    "api": f"0.0.0.0:{deployment.server_bind_port}" if has_db else deployment.server_base_url},
        "site": site,
        "database": database,
        "services": services,
        "hardware": [asdict(d) for d in devices],
        "payments": payments,
        "checks": [asdict(c) for c in checks],
        "files": {
            "deployment": str(data_dir / "deployment.json"),
            "settings": str(data_dir / "config" / "zirp.env"),
            "portal_settings": str(data_dir / "config" / "portal.env"),
            "installer_role": str(data_dir / "install" / "role.json"),
        },
        "logs": {"services": str(data_dir / "logs" / "services"), "install": str(data_dir / "logs" / "install"),
                 "application": str(data_dir / "logs")},
        "recovery": _recovery_info(data_dir),
    }
    return redact(report)


def _api_checks(add, probes: Probes, base: str, label: str, *, ready: bool) -> bool:
    try:
        status, _body = probes.http_get(f"{base}/health/live")
    except Exception as exc:  # noqa: BLE001
        from app.postgres_assistant import tcp_failure_kind

        add("connectivity", label, FAIL, f"{base}: not answering ({tcp_failure_kind(exc).lower()})",
            "Check that the Zirp Site Service is running and that TCP 8760 is allowed from this computer.")
        return False
    add("connectivity", label, PASS if status == 200 else FAIL, f"{base}/health/live -> {status}")
    if status != 200:
        return False
    if ready:
        try:
            r_status, body = probes.http_get(f"{base}/health/ready")
            state = str(body.get("status") or r_status)
            add("operation", f"{label} readiness", PASS if state == "ready" else WARN, state,
                "" if state == "ready" else "See /health/ready for the part that is not ready (often the camera SDK host).")
        except Exception as exc:  # noqa: BLE001
            add("operation", f"{label} readiness", WARN, str(exc)[:160])
    return True


def _payments(kiosks: int, policy: dict) -> dict:
    from app.config import settings

    try:
        from app.infrastructure.payments import payment_provider_for

        provider = str(settings.payments_mobile_provider or "simulated")
        handler = payment_provider_for(provider)
        health = handler.health() if hasattr(handler, "health") and provider != "simulated" else {}
    except Exception as exc:  # noqa: BLE001
        provider, health = str(getattr(settings, "payments_mobile_provider", "simulated")), {"reason": str(exc)[:120]}
    return payment_status(mobile_provider=provider, provider_health=health, kiosk_count=kiosks,
                          public_base_url=str(policy.get("public_base_url") or ""))


# ------------------------------------------------------------------ output

def render_markdown(report: dict) -> str:
    lines = [
        f"# Zirp deployment report: {report['overall_status']}",
        "",
        f"- Generated (UTC): {report['generated_utc']}",
        f"- Zirp version: {report['zirp_version']}",
        f"- Role: {report['role']}",
        f"- Computer: {report['machine']['computer_name']} (installation {report['machine']['installation_id'] or '?'})",
        f"- Site: {report['machine'].get('site_name') or '?'}",
        f"- Network: {report['network'].get('lan_interface') or '-'} {report['network'].get('lan_address') or ''} · API {report['network'].get('api') or '-'}",
        "",
        "**Status meanings.** Installation Failed: files or services are missing. Configuration Incomplete: "
        "installed, but setup or a connection is not done. Installation Successful: installed, configured and "
        "connected, but not yet proven in operation. Operationally Verified: also proven by recorded operation.",
        "",
        f"Operational evidence: {report.get('operational_reason') or '-'}",
        "",
    ]
    failed = [c for c in report["checks"] if c["status"] == FAIL]
    warned = [c for c in report["checks"] if c["status"] == WARN]
    if failed:
        lines += ["## Failed checks", ""]
        lines += [f"- **{c['name']}**: {c['detail']}" + (f"  \n  Fix: {c['remediation']}" if c["remediation"] else "") for c in failed]
        lines.append("")
    if warned:
        lines += ["## Warnings", ""]
        lines += [f"- **{c['name']}**: {c['detail']}" + (f"  \n  Fix: {c['remediation']}" if c["remediation"] else "") for c in warned]
        lines.append("")
    lines += ["## All checks", "", "| Area | Check | Result | Detail |", "|---|---|---|---|"]
    lines += [f"| {c['category']} | {c['name']} | {c['status']} | {str(c['detail']).replace('|', '/')} |" for c in report["checks"]]
    lines.append("")
    if report.get("database"):
        db = report["database"]
        lines += ["## Database", ""] + [f"- {k}: {v}" for k, v in db.items()] + [""]
    if report.get("site"):
        lines += ["## Site", ""] + [f"- {k}: {v}" for k, v in report["site"].items()] + [""]
    if report.get("services"):
        lines += ["## Services", ""] + [f"- {k}: {v}" for k, v in report["services"].items()] + [""]
    lines += ["## Hardware commissioning", ""]
    if report.get("hardware"):
        lines += ["| Device | Name | State | Detail |", "|---|---|---|---|"]
        lines += [f"| {d['kind']} | {d['name']} | {d['state']} | {d['detail']} |" for d in report["hardware"]]
    else:
        lines.append("No hardware recorded for this computer's role (or the site database was not readable).")
    lines += ["", "Receipt printers, QR scanners, RFID readers and cash devices are configured and checked on the "
              "kiosk or workstation they are attached to; this report does not see them.", ""]
    if report.get("payments"):
        lines += ["## Payments", ""]
        for key, title in (("kiosk_cash", "Kiosk cash"), ("kiosk_mobile", "Kiosk mobile money"), ("customer_mobile", "Customer mobile money")):
            row = report["payments"].get(key) or {}
            lines.append(f"- {title}: {row.get('state', '?')} ({row.get('detail', '')})")
        lines.append("")
    recovery = report.get("recovery") or {}
    lines += ["## Backup and recovery", ""]
    for label, files in (recovery.get("backups") or {}).items():
        lines.append(f"- {label} backups: " + (", ".join(f"{f['file']} ({f['utc']})" for f in files) or "none"))
    lines.append(f"- Previous version: {recovery.get('previous_version') or 'none recorded'}")
    lines.append(f"- Roll back: `{recovery.get('rollback')}`")
    for event in recovery.get("recent_events") or []:
        lines.append(f"- {event.get('utc', '')}: {event.get('event', '')} {event.get('version', '') or ''}")
    lines += ["", "## Files and logs", ""]
    lines += [f"- {k}: {v}" for k, v in (report.get("files") or {}).items()]
    lines += [f"- logs ({k}): {v}" for k, v in (report.get("logs") or {}).items()]
    lines.append("")
    lines.append("This report never contains passwords, API keys or other credentials.")
    return "\n".join(lines) + "\n"


def write_report(report: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    md = out_dir / f"deployment-report-{stamp}.md"
    js = out_dir / f"deployment-report-{stamp}.json"
    body_md = render_markdown(report)
    body_js = json.dumps(report, indent=2, default=str)
    for path, body in ((md, body_md), (js, body_js), (out_dir / "deployment-report-latest.md", body_md),
                       (out_dir / "deployment-report-latest.json", body_js)):
        temporary = path.with_suffix(path.suffix + ".partial")
        temporary.write_text(body, encoding="utf-8")
        os.replace(temporary, path)
    return md, js


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the Zirp deployment report for this computer.")
    parser.add_argument("--out", default="", help="folder for the report (default: <data>\\logs\\install)")
    parser.add_argument("--json", action="store_true", help="print the JSON report instead of its path")
    args = parser.parse_args(argv)
    from app.config import settings

    report = collect()
    md, _js = write_report(report, Path(args.out) if args.out else settings.data_dir / "logs" / "install")
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(f"{report['overall_status']}: {md}")
    return 0 if report["overall_status"] != INSTALLATION_FAILED else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
