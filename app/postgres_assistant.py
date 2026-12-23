"""PostgreSQL setup assistant for the deployment wizard.

Detects existing PostgreSQL installations, checks their version, explains
connection failures in terms a technician can act on, and prepares a
dedicated least-privilege Zirp login and database on a Site Server.

Rules this module keeps:

* It never installs PostgreSQL (``app.postgres_bundle`` sets up the server that
  comes with Zirp) and never changes ``postgresql.conf`` or ``pg_hba.conf``:
  it reads them where it can and says exactly what to change.
* It never drops, recreates or resets a database or a login. An existing
  login keeps its password; an existing database keeps its owner and grants.
* The administrator password is used for one connection and never stored.
  New login passwords are sent as a SCRAM verifier, so the plaintext does not
  reach the server's statement log. Nothing here logs a password.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.database_config import DatabaseConfig, connect_host, is_this_computer

# Versions Zirp's schema and backups have been run against on site. Others in
# the supported range work with PostgreSQL features Zirp uses, but have not
# been field-tested, so the wizard says so.
TESTED_MAJOR_VERSIONS = (18,)
MIN_MAJOR_VERSION = 14

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


# --------------------------------------------------------------- detection

@dataclass
class Installation:
    version: str = ""
    major: int = 0
    base_dir: str = ""
    data_dir: str = ""
    service: str = ""
    service_status: str = ""
    port: int = 0
    listen_addresses: str = ""
    source: str = ""
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        bits = [f"PostgreSQL {self.version or '?'}"]
        if self.service:
            bits.append(f"service {self.service} ({self.service_status or 'status unknown'})")
        if self.port:
            bits.append(f"port {self.port}")
        if self.listen_addresses:
            bits.append(f"listen_addresses {self.listen_addresses}")
        return ", ".join(bits)


def _major(version: str) -> int:
    match = re.match(r"\s*(\d+)", str(version or ""))
    return int(match.group(1)) if match else 0


def version_assessment(major: int) -> dict:
    """Is this PostgreSQL major version usable by Zirp?"""
    if not major:
        return {"status": WARN, "detail": "version unknown"}
    if major < MIN_MAJOR_VERSION:
        return {
            "status": FAIL,
            "detail": f"PostgreSQL {major} is older than the minimum PostgreSQL {MIN_MAJOR_VERSION}; upgrade it first",
        }
    if major in TESTED_MAJOR_VERSIONS:
        return {"status": PASS, "detail": f"PostgreSQL {major} is tested with Zirp"}
    tested = ", ".join(str(v) for v in TESTED_MAJOR_VERSIONS)
    return {
        "status": WARN,
        "detail": f"PostgreSQL {major} is supported but not field-tested with Zirp (tested: {tested})",
    }


def read_conf_setting(text: str, name: str) -> str:
    """Last active value of ``name`` in postgresql.conf text ('' when unset)."""
    value = ""
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*=\s*(.+?)\s*(?:#.*)?$")
    for line in str(text or "").splitlines():
        match = pattern.match(line)
        if match:
            value = match.group(1).strip().strip("'\"")
    return value


def _registry_installations() -> list[dict]:  # pragma: no cover - Windows registry
    if os.name != "nt":
        return []
    import winreg

    rows: list[dict] = []
    for subkey, kind in ((r"SOFTWARE\PostgreSQL\Installations", "installation"),
                         (r"SOFTWARE\PostgreSQL\Services", "service")):
        try:
            root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                values: dict[str, Any] = {"_kind": kind, "_key": name}
                try:
                    with winreg.OpenKey(root, name) as key:
                        value_index = 0
                        while True:
                            try:
                                value_name, value, _ = winreg.EnumValue(key, value_index)
                            except OSError:
                                break
                            value_index += 1
                            values[value_name] = value
                except OSError:
                    continue
                rows.append(values)
    return rows


def _service_statuses() -> dict[str, str]:  # pragma: no cover - Windows services
    if os.name != "nt":
        return {}
    import subprocess

    try:
        out = subprocess.run(
            ["sc.exe", "query", "state=", "all"], capture_output=True, text=True, timeout=15, check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_sc_query(out)


def parse_sc_query(text: str) -> dict[str, str]:
    """PostgreSQL services and their state from ``sc query state= all`` output."""
    statuses: dict[str, str] = {}
    current = ""
    for line in str(text or "").splitlines():
        line = line.strip()
        if line.upper().startswith("SERVICE_NAME:"):
            current = line.split(":", 1)[1].strip()
        elif current and line.upper().startswith("STATE") and current.lower().startswith("postgresql"):
            statuses[current] = line.split()[-1].upper()
    return statuses


def detect_installations(
    *,
    registry: Callable[[], list[dict]] | None = None,
    services: Callable[[], dict[str, str]] | None = None,
    read_text: Callable[[Path], str] | None = None,
    bundled: Callable[[], dict] | None = None,
) -> list[Installation]:
    """PostgreSQL installations on this computer (registry + Windows services)."""
    rows = (registry or _registry_installations)()
    states = (services or _service_statuses)()
    reader = read_text or (lambda path: Path(path).read_text(encoding="utf-8", errors="replace"))
    service_rows = {str(r.get("_key")): r for r in rows if r.get("_kind") == "service"}
    found: list[Installation] = []
    seen_services: set[str] = set()
    for row in rows:
        if row.get("_kind") != "installation":
            continue
        service = str(row.get("Service ID") or "")
        svc = service_rows.get(service, {})
        version = str(row.get("Version") or svc.get("Product Version") or "")
        item = Installation(
            version=version,
            major=_major(version),
            base_dir=str(row.get("Base Directory") or ""),
            data_dir=str(row.get("Data Directory") or svc.get("Data Directory") or ""),
            service=service,
            service_status=states.get(service, "NOT FOUND" if service else ""),
            port=int(svc.get("Port") or 0),
            source="registry",
        )
        seen_services.add(service)
        found.append(item)
    from app.postgres_bundle import managed

    own = (bundled or managed)()
    if own and own["service"] in states:
        seen_services.add(own["service"])
        found.append(Installation(
            version=str(own.get("version") or ""), major=_major(own.get("version")), base_dir=str(Path(str(own.get("bin_dir") or "")).parent),
            data_dir=str(own.get("data_dir") or ""), service=own["service"], service_status=states[own["service"]],
            port=int(own["port"]), source="zirp",
        ))
    for service, state in states.items():
        if service not in seen_services:
            found.append(Installation(service=service, service_status=state, major=_major(service.split("-")[-1]),
                                      version=service.split("-")[-1] if "-" in service else "", source="service"))
    for item in found:
        if item.data_dir:
            try:
                conf = reader(Path(item.data_dir) / "postgresql.conf")
            except OSError:
                item.notes.append("postgresql.conf is not readable from this account (run the wizard as administrator to read it)")
            else:
                port = read_conf_setting(conf, "port")
                if port.isdigit():
                    item.port = int(port)
                item.listen_addresses = read_conf_setting(conf, "listen_addresses") or "localhost"
        if not item.port:
            item.port = 5432
    return found


# --------------------------------------------------------------- diagnosis

def tcp_failure_kind(exc: BaseException) -> str:
    if isinstance(exc, socket.gaierror):
        return "NAME"
    if isinstance(exc, ConnectionRefusedError) or getattr(exc, "winerror", None) == 10061 or getattr(exc, "errno", None) in {111, 10061}:
        return "REFUSED"
    if isinstance(exc, (socket.timeout, TimeoutError)) or getattr(exc, "winerror", None) == 10060:
        return "TIMEOUT"
    return "UNREACHABLE"


# One step on the Site Server that does listen_addresses, pg_hba.conf and the
# firewall rule together (zirpctl postgres-lan, from the Start menu).
SITE_SERVER_LAN_HELPER = (
    " Quickest fix: on the Site Server open Start menu > Zirp > \"Allow Edge Nodes to reach the database\"."
)


def unreachable_diagnosis(config: DatabaseConfig, kind: str = "UNREACHABLE") -> dict:
    where = f"{config.postgres_host}:{int(config.postgres_port)}"
    port = int(config.postgres_port)
    if is_this_computer(config.postgres_host):
        return {
            "code": "LOCAL_NOT_RUNNING",
            "message": f"PostgreSQL did not answer on {where} (this computer).",
            "remediation": (
                "Check that PostgreSQL is installed and that its Windows service (postgresql-x64-<version>) is "
                "running (services.msc), and that the port matches its postgresql.conf."
            ),
        }
    if kind == "NAME":
        return {
            "code": "NAME",
            "message": f"The name {config.postgres_host} could not be resolved.",
            "remediation": "Use the Site Server's IP address, or fix DNS / the hosts file on this computer.",
        }
    if kind == "REFUSED":
        return {
            "code": "REFUSED",
            "message": f"{config.postgres_host} answered, but nothing accepts connections on port {port}.",
            "remediation": (
                "On the Site Server: check that the PostgreSQL service is running and that postgresql.conf "
                "listen_addresses includes the Site Server's LAN address (or '*'), then restart the PostgreSQL service."
                + SITE_SERVER_LAN_HELPER
            ),
        }
    firewall = (
        f"that Windows Firewall on the Site Server allows inbound TCP {port} from this computer's subnet (not from "
        "everywhere), and that no router or VLAN blocks it. Do not turn Windows Firewall off."
    )
    if kind == "TIMEOUT":
        return {
            "code": "TIMEOUT",
            "message": f"No answer from {where} (timed out).",
            "remediation": f"Check that the Site Server is on and on the same network, {firewall}" + SITE_SERVER_LAN_HELPER,
        }
    return {
        "code": "UNREACHABLE",
        "message": f"PostgreSQL did not answer on {where}.",
        "remediation": (
            "Check that the Site Server is on and reachable, that its PostgreSQL service is running, that "
            "postgresql.conf listen_addresses includes the Site Server's LAN address, " + firewall
            + SITE_SERVER_LAN_HELPER
        ),
    }


def diagnose_connection_error(message: str, config: DatabaseConfig, *, client_address: str = "") -> dict:
    """Turn a driver error into the specific problem and its fix."""
    text = str(message or "")
    low = text.lower()
    user, database = config.postgres_username, config.postgres_database
    if "no pg_hba.conf entry" in low:
        source = client_address or "<this computer's IP>"
        return {
            "code": "PG_HBA",
            "message": f"PostgreSQL refused this computer: pg_hba.conf has no rule for {user} on {database} from {source}.",
            "remediation": (
                f"On the Site Server add to pg_hba.conf: host {database} {user} {source}/32 scram-sha-256 "
                "(or the site subnet, never 0.0.0.0/0), then reload PostgreSQL (SELECT pg_reload_conf(); or restart the service)."
                + SITE_SERVER_LAN_HELPER
            ),
        }
    if "password authentication failed" in low or "authentication failed" in low:
        return {
            "code": "AUTH",
            "message": f"PostgreSQL rejected the login {user}: wrong password, or the login does not exist.",
            "remediation": "Re-enter the password. On a Site Server you can create the login with 'Create Zirp login and database'.",
        }
    if re.search(r'role "[^"]+" does not exist', low):
        return {
            "code": "NO_ROLE",
            "message": f"The PostgreSQL login {user} does not exist.",
            "remediation": "Create it on the Site Server with 'Create Zirp login and database', or use the existing Zirp login.",
        }
    if re.search(r'database "[^"]+" does not exist', low):
        return {
            "code": "NO_DATABASE",
            "message": f"The database {database} does not exist on this PostgreSQL server.",
            "remediation": "Create it on the Site Server with 'Create Zirp login and database', or correct the database name.",
        }
    if "permission denied" in low:
        return {
            "code": "PERMISSION",
            "message": f"The login {user} lacks a permission Zirp needs ({text[:160]}).",
            "remediation": f"Make {user} the owner of database {database}, or grant it CREATE on schema public.",
        }
    if "timeout expired" in low or "timed out" in low:
        return unreachable_diagnosis(config, "TIMEOUT")
    if "connection refused" in low:
        return unreachable_diagnosis(config, "REFUSED")
    if "could not translate host name" in low or "name or service not known" in low:
        return unreachable_diagnosis(config, "NAME")
    return {
        "code": "UNKNOWN",
        "message": "PostgreSQL was found but the connection failed.",
        "remediation": "See the technical detail below and the PostgreSQL server log.",
    }


def inspect_server(conn) -> dict:
    """Version and privilege facts from an open DBAPI or SQLAlchemy connection."""

    def scalar(sql: str):
        result = conn.execute(_text(conn, sql))
        row = result.fetchone()
        return row[0] if row else None

    number = int(scalar("SHOW server_version_num") or 0)
    major = number // 10000
    facts = {
        "server_version_num": number,
        "major": major,
        "version": version_assessment(major),
        "is_superuser": bool(scalar("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")),
        "can_create_tables": bool(scalar("SELECT has_schema_privilege(current_schema(), 'CREATE')")),
    }
    return facts


def _text(conn, sql: str):
    try:
        from sqlalchemy import text

        from sqlalchemy.engine import Connection

        if isinstance(conn, Connection):
            return text(sql)
    except ImportError:  # pragma: no cover
        pass
    return sql


# ------------------------------------------------------------ provisioning

def generate_password(length: int = 32) -> str:
    return secrets.token_urlsafe(length)[:length]


def scram_sha256_verifier(password: str, *, salt: bytes | None = None, iterations: int = 4096) -> str:
    """The SCRAM-SHA-256 verifier PostgreSQL stores (RFC 5802/7677).

    Sending the verifier instead of the password keeps the plaintext out of
    PostgreSQL's statement log. ASCII passwords only: SASLprep of other text
    is not implemented, so callers generate or validate ASCII.
    """
    if not password or not password.isascii():
        raise ValueError("Use an ASCII password for the Zirp login")
    salt = salt or secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = lambda raw: base64.b64encode(raw).decode("ascii")  # noqa: E731
    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def validate_identifier(value: str, what: str) -> str:
    name = str(value or "").strip()
    if not _IDENTIFIER.match(name):
        raise ValueError(f"The {what} must be lowercase letters, digits and underscores, starting with a letter (got {name!r})")
    if name in {"postgres", "root", "template0", "template1", "public"}:
        raise ValueError(f"{name!r} is reserved; choose a dedicated {what} for Zirp")
    return name


@dataclass
class ProvisionResult:
    created_login: bool = False
    created_database: bool = False
    generated_password: str = ""  # set only when this run created the login
    server_major: int = 0
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    remote_access: list[str] = field(default_factory=list)

    def report(self) -> str:
        lines = list(self.actions)
        lines += [f"Warning: {w}" for w in self.warnings]
        lines += [f"Remote access: {r}" for r in self.remote_access]
        return "\n".join(lines)


def _psycopg_connect(**kwargs):  # pragma: no cover - real database
    import psycopg

    return psycopg.connect(**kwargs)


def provision(
    target: DatabaseConfig,
    *,
    admin_username: str,
    admin_password: str,
    app_password: str = "",
    lan_subnet: str = "",
    connect: Callable[..., Any] | None = None,
) -> ProvisionResult:
    """Create the Zirp login and database if missing; reuse them if present.

    ``admin_password`` is used for this call only. When the login is created
    and ``app_password`` is empty, a random password is generated and returned
    once in ``generated_password`` for the caller to store in the secret store.
    """
    from psycopg import sql

    user = validate_identifier(target.postgres_username, "login name")
    database = validate_identifier(target.postgres_database, "database name")
    if not admin_username or not admin_password:
        raise ValueError("Enter the PostgreSQL administrator login and password (used once, not saved)")
    opener = connect or _psycopg_connect
    common = dict(host=connect_host(target), port=int(target.postgres_port), user=admin_username,
                  password=admin_password, connect_timeout=5, autocommit=True)
    result = ProvisionResult()
    with opener(dbname="postgres", **common) as admin:
        cur = admin.cursor()
        cur.execute("SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user")
        su, create_role, create_db = cur.fetchone()
        if not (su or (create_role and create_db)):
            raise PermissionError(
                f"{admin_username} cannot create logins and databases. Use the PostgreSQL superuser (usually postgres)."
            )
        cur.execute("SHOW server_version_num")
        result.server_major = int(cur.fetchone()[0]) // 10000
        assessment = version_assessment(result.server_major)
        if assessment["status"] == FAIL:
            raise RuntimeError(assessment["detail"])
        if assessment["status"] == WARN:
            result.warnings.append(assessment["detail"])

        cur.execute("SELECT rolsuper, rolcanlogin FROM pg_roles WHERE rolname = %s", (user,))
        role = cur.fetchone()
        if role is None:
            password = app_password or generate_password()
            cur.execute(sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}"
            ).format(sql.Identifier(user), sql.Literal(scram_sha256_verifier(password))))
            result.created_login = True
            result.generated_password = "" if app_password else password
            result.actions.append(f"Created login {user} (no superuser, cannot create databases or logins).")
        else:
            if role[0]:
                raise PermissionError(
                    f"The existing login {user} is a superuser. Zirp needs a dedicated login without superuser rights: "
                    "choose another login name."
                )
            if not role[1]:
                raise RuntimeError(f"The existing role {user} cannot log in (NOLOGIN). Choose another login name.")
            result.actions.append(f"Login {user} already exists: kept as it is, password unchanged.")
            if not app_password:
                result.warnings.append(f"Enter the existing password of {user} in the Password field.")

        cur.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", (database,))
        owner = cur.fetchone()
        if owner is None:
            cur.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0").format(
                sql.Identifier(database), sql.Identifier(user)))
            cur.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
            result.created_database = True
            result.actions.append(f"Created database {database} owned by {user}; other logins cannot connect to it.")
        else:
            result.actions.append(f"Database {database} already exists (owner {owner[0]}): kept as it is, nothing dropped or reset.")
            if owner[0] != user:
                result.warnings.append(
                    f"{database} is owned by {owner[0]}, not {user}. Zirp needs CREATE on its schema; "
                    f"if migrations fail, run ALTER DATABASE {database} OWNER TO {user}; after taking a backup."
                )

        listen = ""
        try:
            cur.execute("SHOW listen_addresses")
            listen = str(cur.fetchone()[0])
        except Exception:  # noqa: BLE001 - informational only
            pass
        hba: list[tuple] = []
        try:
            cur.execute(
                "SELECT type, database, user_name, address, netmask FROM pg_hba_file_rules WHERE error IS NULL"
            )
            hba = list(cur.fetchall())
        except Exception:  # noqa: BLE001 - needs superuser on some versions
            pass

    if result.created_database and result.server_major and result.server_major < 15:
        # Before PostgreSQL 15 the public schema belongs to the bootstrap
        # superuser, so the database owner cannot create tables there.
        with opener(dbname=database, **common) as admin_db:
            admin_db.cursor().execute(sql.SQL("GRANT CREATE, USAGE ON SCHEMA public TO {}").format(sql.Identifier(user)))
        result.actions.append(f"Granted {user} CREATE on schema public (PostgreSQL {result.server_major}).")

    result.remote_access = remote_access_advice(listen, hba, database=database, user=user, lan_subnet=lan_subnet)
    return result


def remote_access_advice(listen_addresses: str, hba_rules: list, *, database: str, user: str, lan_subnet: str = "") -> list[str]:
    """What Edge Nodes need from this server, from its live settings."""
    advice: list[str] = []
    listen = [a.strip() for a in str(listen_addresses or "").split(",") if a.strip()]
    if listen and all(a in {"localhost", "127.0.0.1", "::1"} for a in listen):
        advice.append(
            "PostgreSQL listens on this computer only (listen_addresses = " + ", ".join(listen) + "). "
            "For Edge Nodes set listen_addresses to include the Site Server's LAN address in postgresql.conf "
            "and restart the PostgreSQL service."
        )
    subnet = lan_subnet or "<site subnet, e.g. the LAN's network/24>"
    remote_rule = False
    for rule in hba_rules or []:
        kind, dbs, users, address = (list(rule) + [None] * 5)[:4]
        if str(kind) not in {"host", "hostssl"}:
            continue
        dbs = set(dbs or [])
        users = set(users or [])
        if not ({"all", database} & dbs and {"all", user} & users):
            continue
        if str(address or "") in {"0.0.0.0", "::", "all"} or str(address or "").endswith("/0"):
            advice.append(
                f"pg_hba.conf lets {user} connect from any address. Limit it to the site subnet ({subnet}); "
                "never expose PostgreSQL to the internet."
            )
            remote_rule = True
            continue
        try:
            if not ipaddress.ip_address(str(address)).is_loopback:
                remote_rule = True
        except ValueError:
            remote_rule = remote_rule or bool(address) and str(address) not in {"localhost", "samehost"}
    if hba_rules and not remote_rule:
        advice.append(
            f"pg_hba.conf has no LAN rule for {user}. For Edge Nodes add: host {database} {user} {subnet} scram-sha-256 "
            "then reload PostgreSQL."
        )
    if not hba_rules:
        advice.append(
            f"Could not read pg_hba.conf rules. For Edge Nodes it needs: host {database} {user} {subnet} scram-sha-256."
        )
    return advice


# ---------------------------------------------------------------- backups

def backup_before_migration(engine, out_dir: Path, *, label: str = "pre-setup", find_pg_dump=None) -> Path:
    """A full SQL backup of the database ``engine`` points at, written atomically.

    Uses the same dump code as the Backup page and installer upgrades. Raises
    if no complete backup could be written; the caller must then not migrate.
    """
    from sqlalchemy.orm import Session

    from app.services.backup import dump_sql

    restore_env = None
    if engine.dialect.name == "postgresql" and not os.environ.get("SMARTPARK_PG_DUMP"):
        from app.release_tool import _postgres_tool

        tool = (find_pg_dump or _postgres_tool)("pg_dump", "SMARTPARK_PG_DUMP")
        if tool:
            restore_env = True
            os.environ["SMARTPARK_PG_DUMP"] = str(tool)
    try:
        with Session(engine) as db:
            body = dump_sql(db)
    finally:
        if restore_env:
            os.environ.pop("SMARTPARK_PG_DUMP", None)
    if not body:
        raise RuntimeError("The backup came back empty; nothing was changed.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out = out_dir / f"{stamp}-{label}.sql"
    partial = out.with_suffix(".sql.partial")
    partial.write_bytes(body)
    os.replace(partial, out)
    return out
