"""Local deployment identity and role configuration.

This file deliberately contains only non-secret installation metadata. Site
data and parking rules remain in the server database; camera/database/payment
credentials remain in the existing secret mechanisms.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import tempfile
import uuid
from urllib.parse import urlsplit, urlunsplit

from app.config import settings
from app.database_config import DatabaseConfig, database_config_from_mapping, default_database_config


CONFIG_VERSION = 2
UNCONFIGURED = "UNCONFIGURED"
CONFIGURING = "CONFIGURING"
CONFIGURED = "CONFIGURED"
RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
SITE_SERVER = "SITE_SERVER"
OPERATOR_CLIENT = "OPERATOR_CLIENT"
EDGE_NODE = "EDGE_NODE"
# A station type refines a role. KIOSK = an Operator Client that is a
# driver-facing payment kiosk: full screen, signs in with its device credential.
STATION_STANDARD = ""
STATION_KIOSK = "KIOSK"
STATIONS = (STATION_STANDARD, STATION_KIOSK)

# Where a role's production database lives. The policy is about fresh
# installations: a saved deployment.json keeps the engine it already names.
DATABASE_LOCAL_POSTGRESQL = "LOCAL_POSTGRESQL"            # this PC hosts the site database
DATABASE_SITE_SERVER_POSTGRESQL = "SITE_SERVER_POSTGRESQL"  # joins the Site Server's database
DATABASE_NONE = "NONE"                                     # no local production database


@dataclass(frozen=True)
class RoleProfile:
    """One installer role: its stable keys, its label and what it is for.

    ``key`` is the value the installer, zirpctl and ``HKLM\\SOFTWARE\\Zirp\\Role``
    use. ``deployment_role``/``station`` are what deployment.json stores. Those
    identifiers are persisted on live sites and must not change; only the
    human-facing ``label`` and ``responsibility`` are presentation.
    """

    key: str
    label: str
    deployment_role: str
    station: str
    cameras: bool
    database: str
    responsibility: str


ROLE_PROFILES: tuple[RoleProfile, ...] = (
    RoleProfile(
        "COMBINED", "Site Server", SITE_SERVER, STATION_STANDARD, True, DATABASE_LOCAL_POSTGRESQL,
        "The central computer of the site, also wired to cameras and barriers: site database "
        "(PostgreSQL), API, web portal, backups, camera SDK host, video and plate recognition.",
    ),
    RoleProfile(
        "SERVER", "Site Server (software only)", SITE_SERVER, STATION_STANDARD, False, DATABASE_LOCAL_POSTGRESQL,
        "The central computer of the site without cameras: site database (PostgreSQL), API, web portal "
        "and backups. Cameras and barriers are on Processing / Edge Nodes.",
    ),
    RoleProfile(
        "EDGE", "Processing / Edge Node", EDGE_NODE, STATION_STANDARD, True, DATABASE_SITE_SERVER_POSTGRESQL,
        "A lane computer wired to cameras and barriers: video, plate recognition and the camera SDK host "
        "for its assigned gate. It uses the Site Server's PostgreSQL database and has no database of its own.",
    ),
    RoleProfile(
        "OPERATOR", "Operator Workstation", OPERATOR_CLIENT, STATION_STANDARD, False, DATABASE_NONE,
        "A cashier or supervisor desk: the Zirp desktop application only. It connects to the Site Server "
        "and keeps no local production database.",
    ),
    RoleProfile(
        "KIOSK", "Windows Payment Kiosk", OPERATOR_CLIENT, STATION_KIOSK, False, DATABASE_NONE,
        "A driver-facing pay station running Windows: the Zirp kiosk screen, full screen under a dedicated "
        "Windows account. It connects to the Site Server and keeps no local production database. "
        "This is not the Android cash kiosk app, which is a separate application installed on the kiosk device.",
    ),
)


def role_profile(key: str) -> RoleProfile:
    wanted = str(key or "").strip().upper()
    for profile in ROLE_PROFILES:
        if profile.key == wanted:
            return profile
    raise ValueError(f"Unknown installer role: {key}")


def deployment_role_label(role: str, station: str = STATION_STANDARD) -> str:
    """Human label for a saved deployment role (Site Server covers both variants)."""
    role = str(role or "").upper()
    if role == SITE_SERVER:
        return "Site Server"
    for profile in ROLE_PROFILES:
        if profile.deployment_role == role and profile.station == (station or STATION_STANDARD):
            return profile.label
    return role


def installer_role_lock() -> str:
    """Deployment role the Windows installer chose for this PC, or "".

    Set by app.desktop.launch from install\\role.json (SMARTPARK_ROLE_LOCKED).
    """
    role = str(os.environ.get("SMARTPARK_ROLE_LOCKED") or "").strip().upper()
    return role if role in {SITE_SERVER, EDGE_NODE, OPERATOR_CLIENT} else ""


def installer_role_conflict(config: "DeploymentConfig", lock: str | None = None) -> str:
    """Explain why a saved configuration does not match the installed role, or "".

    A PC installed as an Edge Node must not start as a Site Server (it would
    run a second, separate site) just because its deployment.json says so.
    """
    lock = installer_role_lock() if lock is None else str(lock or "").upper()
    if not lock or not config.configured or config.role == lock:
        return ""
    return (
        f"This computer was installed as {deployment_role_label(lock)}, but its saved configuration "
        f"is {deployment_role_label(config.role, config.station)}. Zirp will not start in a role "
        f"the installer did not set up. Run setup to configure it as {deployment_role_label(lock)}, "
        "or run the installer again and choose \"Change the role or options of this computer\"."
    )


def database_policy(role: str) -> str:
    """Where a deployment role's production database lives."""
    role = str(role or "").upper()
    if role == SITE_SERVER:
        return DATABASE_LOCAL_POSTGRESQL
    if role == EDGE_NODE:
        return DATABASE_SITE_SERVER_POSTGRESQL
    return DATABASE_NONE


def config_path() -> Path:
    return settings.data_dir / "deployment.json"


def _normalise_url(value: str, *, default: str = "") -> str:
    raw = str(value or default).strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Server URL must be an HTTP(S) address without credentials")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _stable_installation_id() -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"smartpark-installation:{settings.node_id}"))


@dataclass(frozen=True)
class DeploymentConfig:
    config_version: int = CONFIG_VERSION
    configured: bool = False
    state: str = UNCONFIGURED
    role: str = SITE_SERVER
    server_base_url: str = "http://127.0.0.1:8760"
    server_bind_host: str = "127.0.0.1"
    server_bind_port: int = 8760
    installation_id: str = ""
    server_id: str = ""
    site_id: str = ""
    client_id: str = ""
    paired_site_id: str = ""
    paired_server_id: str = ""
    site_name: str = "Parking Site"
    # A node stores only an identity and protected credential reference. Human
    # users are separate central sessions and are never serialized here.
    node_username: str = ""
    node_credential_ref: str = ""
    machine_name: str = ""
    configured_at: str = ""
    database: DatabaseConfig = field(default_factory=default_database_config)
    station: str = STATION_STANDARD
    # The site LAN adapter the technician picked in the wizard. Informational:
    # the API still binds 0.0.0.0; this records which address other PCs use.
    lan_interface: str = ""
    lan_address: str = ""

    @property
    def is_kiosk(self) -> bool:
        return self.role == OPERATOR_CLIENT and self.station == STATION_KIOSK

    @property
    def is_site_server(self) -> bool:
        """Whether this installation is the central SmartPark authority."""
        return self.role == SITE_SERVER

    @property
    def runs_local_gate_runtime(self) -> bool:
        """Whether this machine owns local hardware/runtime processes."""
        return self.role in {SITE_SERVER, EDGE_NODE}

    @property
    def uses_remote_site_server(self) -> bool:
        """Whether the central API is hosted by another machine."""
        return self.role in {EDGE_NODE, OPERATOR_CLIENT}

    @property
    def is_operator_workstation(self) -> bool:
        return self.role == OPERATOR_CLIENT

    @property
    def is_server(self) -> bool:
        """Compatibility alias for older runtime callers.

        This intentionally means *central Site Server*, not "runs a local
        process".  Local-runtime callers use ``runs_local_gate_runtime``.
        """
        return self.is_site_server

    @property
    def is_operator_client(self) -> bool:
        return self.role == OPERATOR_CLIENT


def _from_mapping(data: dict) -> DeploymentConfig:
    role = str(data.get("role") or SITE_SERVER).upper()
    if role == "CLIENT":
        role = OPERATOR_CLIENT
    if role not in {SITE_SERVER, OPERATOR_CLIENT, EDGE_NODE}:
        raise ValueError(f"Unsupported deployment role: {role}")
    server_port = int(data.get("server_bind_port") or settings.api_port)
    base = _normalise_url(data.get("server_base_url") or "", default=f"http://127.0.0.1:{server_port}")
    configured = bool(data.get("configured"))
    state = str(data.get("state") or (CONFIGURED if configured else UNCONFIGURED)).upper()
    if state not in {UNCONFIGURED, CONFIGURING, CONFIGURED, RECOVERY_REQUIRED}:
        raise ValueError(f"Unsupported deployment state: {state}")
    database = database_config_from_mapping(data.get("database"))
    if role == EDGE_NODE and database.is_sqlite and state in {CONFIGURED, CONFIGURING}:
        # An Edge Node never runs on a local SQLite file: that would split the
        # site's parking data. A file that says so (or names no database at
        # all, which used to default to SQLite) is sent back to the wizard
        # with its role kept, instead of starting on a private database.
        state = RECOVERY_REQUIRED
        configured = False
    return DeploymentConfig(
        config_version=int(data.get("config_version") or CONFIG_VERSION),
        configured=configured and state == CONFIGURED,
        state=state,
        role=role,
        server_base_url=base,
        server_bind_host=str(data.get("server_bind_host") or "127.0.0.1"),
        server_bind_port=server_port,
        installation_id=str(data.get("installation_id") or ""),
        server_id=str(data.get("server_id") or ""),
        site_id=str(data.get("site_id") or data.get("server_id") or ""),
        client_id=str(data.get("client_id") or ""),
        paired_site_id=str(data.get("paired_site_id") or ""),
        paired_server_id=str(data.get("paired_server_id") or ""),
        site_name=str(data.get("site_name") or settings.site_name),
        node_username=str(data.get("node_username") or ""),
        node_credential_ref=str(data.get("node_credential_ref") or ""),
        machine_name=str(data.get("machine_name") or socket.gethostname()),
        configured_at=str(data.get("configured_at") or ""),
        database=database,
        station=_station(data.get("station"), role),
        lan_interface=str(data.get("lan_interface") or ""),
        lan_address=str(data.get("lan_address") or ""),
    )


def _station(value, role: str) -> str:
    station = str(value or "").strip().upper()
    if station not in STATIONS:
        raise ValueError(f"Unsupported station type: {station}")
    if station == STATION_KIOSK and role != OPERATOR_CLIENT:
        raise ValueError("A kiosk station must use the Operator Client role")
    return station


def _legacy_config() -> DeploymentConfig:
    """Recognize the current working installation without forcing re-entry."""
    db_file = settings.data_dir / "smartpark.db"
    production_existing = db_file.is_file() or bool(settings.database_url)
    configured = production_existing
    server_id = str(settings.node_id or socket.gethostname())
    # Pre-deployment builds used the local-only API default and did not write
    # deployment.json.  When such an existing Site Server is upgraded, keep
    # the local desktop URL but migrate the listener to the documented LAN
    # default so Operator Workstations can reach it.  An explicit
    # SMARTPARK_API_HOST remains respected for administrators who intentionally
    # choose a specific interface.
    bind_host = str(settings.api_host or "").strip() or "0.0.0.0"
    if bind_host in {"127.0.0.1", "localhost", "::1"} and not os.environ.get("SMARTPARK_API_HOST"):
        bind_host = "0.0.0.0"
    return DeploymentConfig(
        configured=configured,
        state=CONFIGURED if configured else UNCONFIGURED,
        role=SITE_SERVER,
        server_base_url=f"http://127.0.0.1:{int(settings.api_port)}",
        server_bind_host=bind_host,
        server_bind_port=int(settings.api_port),
        installation_id=_stable_installation_id(),
        server_id=server_id,
        site_name=str(settings.site_name or "Parking Site"),
        machine_name=socket.gethostname(),
        configured_at="legacy-compatible" if configured else "",
        database=default_database_config(),
    )


def load_deployment_config() -> DeploymentConfig:
    path = config_path()
    if not path.is_file():
        return _legacy_config()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        config = _from_mapping(data)
        if config.config_version not in {1, CONFIG_VERSION} or not config.installation_id:
            raise ValueError("unsupported or incomplete deployment configuration")
        return config
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        # The launcher will send an invalid file to the wizard rather than
        # silently starting a role with unknown ownership.
        return DeploymentConfig(configured=False, role=SITE_SERVER, installation_id=_stable_installation_id())


def save_deployment_config(config: DeploymentConfig | dict, *, state: str | None = None) -> DeploymentConfig:
    resolved = config if isinstance(config, DeploymentConfig) else _from_mapping(config)
    next_state = str(state or resolved.state or (CONFIGURED if resolved.configured else UNCONFIGURED)).upper()
    if next_state not in {UNCONFIGURED, CONFIGURING, CONFIGURED, RECOVERY_REQUIRED}:
        raise ValueError(f"Unsupported deployment state: {next_state}")
    if resolved.role == EDGE_NODE and resolved.database.is_sqlite and next_state in {CONFIGURED, CONFIGURING}:
        raise ValueError(
            "A Processing / Edge Node must use the Site Server's PostgreSQL database; "
            "a local SQLite database is not allowed on an Edge Node."
        )
    resolved = DeploymentConfig(
        **{
            **asdict(resolved),
            "config_version": CONFIG_VERSION,
            "configured": next_state == CONFIGURED,
            "state": next_state,
            "installation_id": resolved.installation_id or _stable_installation_id(),
            "server_id": resolved.server_id or (str(settings.node_id) if resolved.is_site_server else ""),
            "site_id": resolved.site_id or (str(uuid.uuid4()) if resolved.is_site_server else ""),
            "client_id": resolved.client_id or (str(uuid.uuid4()) if resolved.is_operator_client else ""),
            "machine_name": resolved.machine_name or socket.gethostname(),
            "configured_at": resolved.configured_at or datetime.now(timezone.utc).isoformat(),
            "database": resolved.database,
        }
    )
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="deployment-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(asdict(resolved), stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return resolved


def ensure_legacy_config_saved() -> DeploymentConfig:
    """Persist a compatible identity for an existing installation once."""
    path = config_path()
    config = load_deployment_config()
    if not path.is_file() and config.configured:
        return save_deployment_config(config)
    return config


def central_server_base_url(config: DeploymentConfig | None = None) -> str:
    """Resolve the central control-plane API target.

    Site Server and Edge Node are deliberately different here: an Edge Node
    uses its configured paired server, while its local runtime is addressed
    through ``local_node_runtime_url``.
    """
    config = config or load_deployment_config()
    if config.uses_remote_site_server:
        return config.server_base_url
    return f"http://127.0.0.1:{int(config.server_bind_port or settings.api_port)}"


def local_node_runtime_url(config: DeploymentConfig | None = None) -> str:
    """Resolve the local operational-plane runtime, if this PC owns one."""
    config = config or load_deployment_config()
    if not config.runs_local_gate_runtime:
        return ""
    return f"http://127.0.0.1:{int(config.server_bind_port or settings.api_port)}"


def desktop_base_url(config: DeploymentConfig | None = None) -> str:
    """Resolve the API used by the local desktop for its interactive session.

    An Edge Node owns a local Site Service and shares the Site Server's
    PostgreSQL database.  Its operator UI must therefore remain usable when
    the central Site Server process is temporarily offline.  The local API
    still enforces the node's assigned-gate scope, so this is not a bypass of
    the central authorization model; it is the same API/data plane through
    the node's local service.
    """
    config = config or load_deployment_config()
    if config.role == EDGE_NODE:
        local = local_node_runtime_url(config)
        if local:
            return local
    return central_server_base_url(config)


def server_base_url(config: DeploymentConfig | None = None) -> str:
    """Backward-compatible name for the central API target."""
    return central_server_base_url(config)


def installed_release() -> str:
    """The installed release (its VERSION file); empty in a source checkout."""
    from app.config import install_directory

    try:
        return (install_directory() / "VERSION").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def public_server_identity(config: DeploymentConfig | None = None) -> dict:
    from app.branding import PRODUCT_NAME

    config = config or load_deployment_config()
    return {
        "application": PRODUCT_NAME,
        "legacy_application": "SmartPark",
        "version": settings.app_version,
        "release": installed_release(),
        "installation_id": config.installation_id,
        "server_installation_id": config.installation_id,
        "server_id": config.server_id,
        "site_id": config.site_id or config.server_id,
        "site_name": config.site_name,
        "role": config.role,
        "api_protocol": 1,
    }
