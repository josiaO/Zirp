"""A database login of its own for each lane PC (Edge Node).

A lane PC normally uses the same PostgreSQL login as the Site Service, which
owns every table. This module makes a login per lane PC that can do what a lane
needs and no more: it reads the site's settings, writes visits, photos,
decisions and barrier commands, and cannot change users, prices, payments
already made or the tables themselves.

Nothing changes until someone asks for it, one lane PC at a time:

    Site Server   zirpctl lane-login add -Node LANE-1       makes the login, shows its password once
    lane PC       zirpctl lane-login use -User smartpark_lane_lane_1

All lane logins are members of one group role; the grants belong to the group
and are written again at each start of the Site Service (``refresh``), because
a restored backup or a new table has none. The group has no login and the site
login owns the tables, so without lane logins this module does nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text

log = logging.getLogger(__name__)

# Not readable by a lane PC. Everything else is, because the lane decides with it.
HIDDEN_TABLES = frozenset({"user_second_factors", "user_recovery_codes"})
HIDDEN_COLUMNS = {"users": ("password_hash",), "kiosk_devices": ("credential_hash",)}

# What a lane PC writes. A tuple of columns means: only those.
ANY = True
WRITES: dict[str, dict[str, Any]] = {
    # the car
    "parking_sessions": {"INSERT": ANY, "UPDATE": ANY},
    "parking_entry_claims": {"INSERT": ANY, "UPDATE": ANY, "DELETE": ANY},
    "vehicle_captures": {"INSERT": ANY, "UPDATE": ANY},
    "media_transfers": {"INSERT": ANY},
    "receipts": {"INSERT": ANY},
    # the decision and the barrier
    "access_decisions": {"INSERT": ANY, "UPDATE": ANY},
    "gate_commands": {"INSERT": ANY, "UPDATE": ANY},
    "exit_confirmations": {"INSERT": ANY},
    "manual_open_events": {"INSERT": ANY, "UPDATE": ("alert_status",)},
    "gates": {"UPDATE": ("physical_control_verified",)},
    # company and private places, visitor passes; PostgreSQL asks for UPDATE to lock a group's row while places are counted
    "vehicle_group_occupancies": {"INSERT": ANY, "UPDATE": ANY},
    "vehicle_groups": {"UPDATE": ("updated_at",)},
    "visitor_passes": {"UPDATE": ("entries_used",)},
    # messages
    "alert_deliveries": {"INSERT": ANY},
    "staff_notifications": {"INSERT": ANY},
    "notification_deliveries": {"INSERT": ANY},
    "audit_logs": {"INSERT": ANY},
    # this computer: its cameras, settings, sign-in and heartbeat. ROW_RULES says which rows
    "cameras": {"INSERT": ANY, "UPDATE": ANY, "DELETE": ANY},
    "site_settings": {"INSERT": ANY, "UPDATE": ANY, "DELETE": ANY},
    "auth_sessions": {"INSERT": ANY, "UPDATE": ("expires_at",), "DELETE": ANY},
    "nodes": {"UPDATE": ("last_seen_at", "version")},
}

# Rows a lane PC may write in tables it shares with the rest of the site.
# Which computer a login belongs to is in the setting lane_login:<login>, which no lane login may write.
LOGIN_SETTING = "lane_login:"
OWN_NODE = f"(SELECT s.value ->> 'node' FROM site_settings s WHERE s.key = '{LOGIN_SETTING}' || current_user)"
_ACCOUNT = ("SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id"
            " WHERE ur.user_id = auth_sessions.user_id AND r.name {} 'Processing Node'")
ROW_RULES: dict[str, dict[str, str]] = {
    # its own rows, each camera's reads and calibration
    "site_settings": {"*": "key LIKE 'node:%' OR key LIKE 'reads:camera:%' OR key LIKE 'capture_calibration:%'"
                           " OR key LIKE 'capture_calibration_test:%'"},
    # it signs in lane accounts, never a person; it may renew and end any sign-in it is shown
    "auth_sessions": {"insert": f"EXISTS ({_ACCOUNT.format('=')}) AND NOT EXISTS ({_ACCOUNT.format('<>')})", "*": "true"},
    # the cameras of the gates it was given
    "cameras": {"*": "EXISTS (SELECT 1 FROM node_gate_assignments a JOIN nodes n ON n.id = a.node_id"
                     f" WHERE a.gate_id = cameras.gate_id AND a.enabled AND n.node_id = {OWN_NODE})"},
    "nodes": {"*": f"node_id = {OWN_NODE}"},
}

PREVIOUS_FILE = "lane-login-previous.json"
FAILED = "This lane computer's database login may not do that. Do it on the Site Server."


class LaneLoginError(RuntimeError):
    """Said to the person at the keyboard as it is."""


# ------------------------------------------------------------------ names

def group_name(database: str) -> str:
    return f"{database}_lanes"[:63]


def login_name(database: str, node_id: str) -> str:
    """One name per lane PC; two PCs never share one, also when their names differ only in signs."""
    plain = node_id.strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")
    name = f"{database}_lane_{slug}"
    if slug != plain or len(name) > 63:
        name = f"{name[:54]}_{hashlib.sha256(plain.encode()).hexdigest()[:8]}"
    return name


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


# ------------------------------------------------------------------ grants

def _statements(tables: dict[str, list[str]], group: str) -> list[str]:
    to = _q(group)
    out = [f"GRANT USAGE ON SCHEMA public TO {to}",
           f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {to}",
           f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {to}"]
    for table, columns in sorted(tables.items()):
        if table in HIDDEN_TABLES:
            continue
        hidden = HIDDEN_COLUMNS.get(table)
        # A column grant does not take away a table grant, so REVOKE ALL above must reach the columns too.
        out.append(f"REVOKE ALL ({', '.join(map(_q, columns))}) ON {_q(table)} FROM {to}")
        shown = f" ({', '.join(_q(c) for c in columns if c not in hidden)})" if hidden else ""
        out.append(f"GRANT SELECT{shown} ON {_q(table)} TO {to}")
        for action, what in WRITES.get(table, {}).items():
            only = "" if what is ANY else f" ({', '.join(_q(c) for c in what if c in columns)})"
            out.append(f"GRANT {action}{only} ON {_q(table)} TO {to}")
    return out


def _tables(conn) -> dict[str, list[str]]:
    rows = conn.execute(text(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = c.oid WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
        " AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum")).all()
    found: dict[str, list[str]] = {}
    for table, column in rows:
        found.setdefault(table, []).append(column)
    return found


def _row_rules(conn, tables: dict[str, list[str]]) -> None:
    """Which rows a lane login may write. The owner of the tables, the Site Service, is not subject to it."""
    for table, rules in ROW_RULES.items():
        if table not in tables:
            continue
        rule, new = rules["*"], rules.get("insert", rules["*"])
        mark = hashlib.sha256(f"{rule}|{new}".encode()).hexdigest()[:8]
        wanted = {f"zirp_lane_{what}_{mark}" for what in ("select", "insert", "update", "delete")}
        have = set(conn.scalars(text("SELECT policyname FROM pg_policies WHERE schemaname = 'public' AND tablename = :t"), {"t": table}))
        on = conn.scalar(text("SELECT relrowsecurity FROM pg_class WHERE oid = to_regclass(:t)"), {"t": f"public.{table}"})
        if on and have == wanted:
            continue                       # changing a rule locks the table for a moment: only when it changed
        for name in have:
            if name.startswith("zirp_lane_"):
                conn.execute(text(f"DROP POLICY {_q(name)} ON {_q(table)}"))
        for what, body in (("select", "USING (true)"), ("insert", f"WITH CHECK ({new})"),
                           ("update", f"USING ({rule}) WITH CHECK ({rule})"), ("delete", f"USING ({rule})")):
            conn.exec_driver_sql(f"CREATE POLICY {_q(f'zirp_lane_{what}_{mark}')} ON {_q(table)} FOR {what.upper()} {body}".replace("%", "%%"))
        conn.execute(text(f"ALTER TABLE {_q(table)} ENABLE ROW LEVEL SECURITY"))


def _has_group(conn, group: str) -> bool:
    return bool(conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :g"), {"g": group}))


def refresh(engine) -> bool:
    """Give the lane group its grants again. Run as the site login, which owns the tables. False: no lane logins here."""
    if engine.dialect.name != "postgresql":
        return False
    with engine.begin() as conn:
        group = group_name(str(conn.scalar(text("SELECT current_database()"))))
        if not _has_group(conn, group):
            return False
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        tables = _tables(conn)
        for statement in _statements(tables, group):
            conn.exec_driver_sql(statement)
        for table, column in conn.execute(text(
                "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
                " WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped")).all():
            if "INSERT" not in WRITES.get(table, {}):
                continue
            sequence = conn.scalar(text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": f"public.{_q(table)}", "c": column})
            if sequence:
                conn.exec_driver_sql(f"GRANT USAGE ON SEQUENCE {sequence} TO {_q(group)}")
        _row_rules(conn, tables)
    return True


def missing_rights(conn) -> list[str]:
    """What this login may not do although a lane needs it; empty when it is ready."""
    tables, missing = _tables(conn), []
    for table, columns in tables.items():
        if table in HIDDEN_TABLES:
            continue
        hidden = HIDDEN_COLUMNS.get(table, ())
        wants = [("SELECT", None if not hidden else [c for c in columns if c not in hidden])]
        wants += [(action, None if what is ANY else [c for c in what if c in columns]) for action, what in WRITES.get(table, {}).items()]
        for action, only in wants:
            if only is None:
                ok = conn.scalar(text("SELECT has_table_privilege(:t, :a)"), {"t": f"public.{_q(table)}", "a": action})
            else:
                ok = all(conn.scalar(text("SELECT has_column_privilege(:t, :c, :a)"),
                                     {"t": f"public.{_q(table)}", "c": c, "a": action}) for c in only)
            if not ok:
                missing.append(f"{action} {table}")
    return missing


_IS_LANE = text("SELECT CASE WHEN g.oid IS NULL OR me.rolsuper THEN false ELSE pg_has_role(me.oid, g.oid, 'MEMBER') END"
                " FROM pg_roles me LEFT JOIN pg_roles g ON g.rolname = :g WHERE me.rolname = current_user")


def is_lane_login(db) -> bool:
    """Whether this connection (or session) uses a lane PC's own login."""
    bind = db.get_bind() if hasattr(db, "get_bind") else db
    if bind.dialect.name != "postgresql":
        return False
    return bool(db.scalar(_IS_LANE, {"g": group_name(str(bind.engine.url.database or ""))}))


# ------------------------------------------------------------------ Site Server: make, renew, remove

def _hba_rule(database: str, group: str) -> str:
    return f'host    {database}    +{group}    samenet    scram-sha-256'


def _allow_from_lan(admin, database: str, group: str) -> str:
    """The lane logins may come from the site's own subnets. Read again by PostgreSQL without a restart."""
    path = Path(admin.execute("SHOW hba_file").fetchone()[0])
    before = path.read_bytes()
    if re.search(rf"(?m)^\s*host\s+{re.escape(database)}\s+\+{re.escape(group)}\s+samenet\s", before.decode("utf-8", "replace")):
        return ""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    kept = path.with_name(f"{path.name}.bak-{stamp}")
    kept.write_bytes(before)
    added = f"\n# Zirp lane computers' own logins (zirpctl lane-login, {stamp})\n{_hba_rule(database, group)}\n"
    path.write_bytes(before.rstrip() + added.encode())
    if admin.execute("SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL").fetchone()[0]:
        path.write_bytes(before)
        raise LaneLoginError(f"{path} was left as it was: PostgreSQL does not accept the new line. Check that file first.")
    admin.execute("SELECT pg_reload_conf()")
    return f"pg_hba.conf: lane logins are allowed from the site's own network (backup {kept.name})."


def add(engine, node_id: str, *, admin_username: str, admin_password: str,
        connect: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Make the login of one lane PC, or give it a new password. The password is returned once and kept nowhere."""
    from psycopg import sql

    from sqlalchemy.orm import Session

    from app.models import SiteSetting
    from app.postgres_assistant import _psycopg_connect, generate_password, scram_sha256_verifier

    url = engine.url
    database, owner = str(url.database), str(url.username)
    with engine.connect() as conn:
        known = sorted(conn.scalars(text("SELECT node_id FROM nodes WHERE node_type = 'EDGE_NODE'")))
    if node_id not in known:
        raise LaneLoginError(f"No lane computer is called {node_id}. Pair it with the setup wizard first. Known: {', '.join(known) or 'none'}.")
    group, login, password = group_name(database), login_name(database, node_id), generate_password()
    said = []
    with (connect or _psycopg_connect)(host=url.host, port=url.port or 5432, user=admin_username, password=admin_password,
                                       dbname=database, connect_timeout=5, autocommit=True) as admin:
        if not admin.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            raise LaneLoginError(f"{admin_username} is not a PostgreSQL administrator. Use the superuser, usually postgres.")
        if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (group,)).fetchone():
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(group)))
        admin.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(sql.Identifier(database), sql.Identifier(group)))
        if admin.info.server_version < 150000:       # until PostgreSQL 14 every login may make tables
            admin.execute(sql.SQL("GRANT CREATE, USAGE ON SCHEMA public TO {}").format(sql.Identifier(owner)))
            admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        renewed = bool(admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)).fetchone())
        # The verifier, not the password: a statement can end up in the server's log.
        admin.execute(sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION INHERIT CONNECTION LIMIT 60 PASSWORD {}").format(
            sql.SQL("ALTER" if renewed else "CREATE"), sql.Identifier(login), sql.Literal(scram_sha256_verifier(password))))
        admin.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(login)))
        said.append(f"{'New password for' if renewed else 'Made'} the login {login}.")
        refresh(engine)
        with Session(engine) as db:
            db.merge(SiteSetting(key=LOGIN_SETTING + login, value={"node": node_id}))
            db.commit()
        said.append(_allow_from_lan(admin, database, group))
    return {"login": login, "password": password, "renewed": renewed, "actions": [line for line in said if line]}


def remove(engine, node_id: str, *, admin_username: str, admin_password: str, connect: Callable[..., Any] | None = None) -> str:
    """Take one lane PC's login away at once, also while it is connected."""
    from psycopg import sql

    from app.postgres_assistant import _psycopg_connect

    url = engine.url
    login = login_name(str(url.database), node_id)
    with (connect or _psycopg_connect)(host=url.host, port=url.port or 5432, user=admin_username, password=admin_password,
                                       dbname=str(url.database), connect_timeout=5, autocommit=True) as admin:
        if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)).fetchone():
            raise LaneLoginError(f"{node_id} has no login of its own.")
        admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(login)))
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (login,))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM site_settings WHERE key = :k"), {"k": LOGIN_SETTING + login})
    return login


def logins(engine) -> list[dict[str, str]]:
    """Each lane PC and the login it was given; an empty login: it still uses the site's."""
    with engine.connect() as conn:
        database = str(conn.scalar(text("SELECT current_database()")))
        have = set(conn.scalars(text("SELECT rolname FROM pg_roles")))
        nodes = list(conn.scalars(text("SELECT node_id FROM nodes WHERE node_type = 'EDGE_NODE' ORDER BY node_id")))
    return [{"node": node, "login": login_name(database, node) if login_name(database, node) in have else ""} for node in nodes]


# ------------------------------------------------------------------ lane PC: start using it, go back

def _previous_file() -> Path:
    from app.config import settings

    return Path(settings.data_dir) / PREVIOUS_FILE


def use(username: str, password: str) -> str:
    """Point this lane PC at its own login, after trying it. The old one stays stored until ``keep``."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from app.config import settings
    from app.database_config import database_url
    from app.deployment import EDGE_NODE, load_deployment_config, save_deployment_config
    from app.infrastructure.secrets import store_secret
    from app.migrations.runner import status as schema_status

    deployment = load_deployment_config()
    if not deployment.configured or deployment.role != EDGE_NODE:
        raise LaneLoginError("This is for a lane computer (Edge Node). The Site Server keeps the site login.")
    wanted = replace(deployment.database, postgres_username=username, postgres_secret_reference="")
    engine = create_engine(database_url(wanted, password=password), poolclass=NullPool, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as conn:
            if not is_lane_login(conn):
                raise LaneLoginError(f"{username} is not a lane login. Make one on the Site Server: zirpctl lane-login add -Node {settings.node_id}")
            if not conn.scalar(text("SELECT 1 FROM nodes WHERE node_id = :n"), {"n": str(settings.node_id)}):
                raise LaneLoginError(f"The Site Server does not know this computer ({settings.node_id}). Pair it with the setup wizard first.")
            missing = missing_rights(conn)
        if missing:
            raise LaneLoginError("The login may not do everything a lane needs. Restart the Site Service on the Site Server, then "
                                 f"try again. Missing: {', '.join(missing[:6])}")
        if not schema_status(engine).get("up_to_date"):
            raise LaneLoginError("The Site Server has another Zirp version. Update it first.")
    except LaneLoginError:
        raise
    except Exception as exc:
        from app.postgres_assistant import diagnose_connection_error

        found = diagnose_connection_error(str(exc), wanted)
        raise LaneLoginError(f"{found['message']} {found['remediation']}".strip()) from None
    finally:
        engine.dispose()
    old = {"username": deployment.database.postgres_username, "secret_reference": deployment.database.postgres_secret_reference}
    if old["username"] != username and not _previous_file().exists():
        _previous_file().write_text(json.dumps(old), encoding="utf-8")
    reference = store_secret(password, kind="database")
    save_deployment_config(replace(deployment, database=replace(wanted, postgres_secret_reference=reference)))
    return f"This computer now uses its own database login, {username}."


def undo() -> str:
    """Back to the login from before ``use``; only while that one is still stored."""
    from app.deployment import load_deployment_config, save_deployment_config

    try:
        old = json.loads(_previous_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LaneLoginError("There is no earlier login to go back to. Enter the site login in the setup wizard.") from None
    deployment = load_deployment_config()
    _forget(deployment.database.postgres_secret_reference, unless=old["secret_reference"])
    save_deployment_config(replace(deployment, database=replace(
        deployment.database, postgres_username=old["username"], postgres_secret_reference=old["secret_reference"])))
    _previous_file().unlink(missing_ok=True)
    return f"This computer uses the login {old['username']} again."


def keep() -> str:
    """The lane works with its own login: the site login's password leaves this computer."""
    from app.deployment import load_deployment_config

    try:
        old = json.loads(_previous_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "Nothing to clean up."
    _forget(old.get("secret_reference"), unless=load_deployment_config().database.postgres_secret_reference)
    _previous_file().unlink(missing_ok=True)
    return "The site login's password was removed from this computer."


def _forget(reference: str | None, *, unless: str) -> None:
    from app.infrastructure.secrets import secret_store

    if reference and reference != unless:
        try:
            secret_store().delete(reference)
        except Exception as exc:
            log.warning("an old database password could not be removed: %s", type(exc).__name__)


# ------------------------------------------------------------------ zirpctl lane-login

def _administrator(user: str) -> tuple[str, str]:
    from getpass import getpass

    from app.infrastructure.secrets import resolve_secret
    from app.postgres_bundle import SUPERUSER, SUPERUSER_REF, managed

    if not user and managed():
        password = resolve_secret(SUPERUSER_REF)
        if password:
            return SUPERUSER, password
    user = user or SUPERUSER
    return user, getpass(f"Password of the PostgreSQL administrator {user} (used once, not saved): ")


def main(argv: list[str] | None = None) -> int:
    import argparse
    from getpass import getpass

    parser = argparse.ArgumentParser(prog="zirpctl lane-login")
    parser.add_argument("action", choices=("list", "add", "remove", "use", "undo", "keep"))
    parser.add_argument("--node", default="")
    parser.add_argument("--user", default="")
    args = parser.parse_args(argv)
    try:
        if args.action in {"list", "add", "remove"}:
            from app.deployment import SITE_SERVER, load_deployment_config
            from app.release_tool import _configure_database, _engine

            deployment = load_deployment_config()
            if not deployment.configured or deployment.role != SITE_SERVER:
                raise LaneLoginError("Run this on the Site Server.")
            _configure_database()
            engine = _engine()
            if engine.dialect.name != "postgresql":
                raise LaneLoginError("Lane logins need PostgreSQL.")
            if args.action == "list":
                rows = logins(engine)
                for row in rows:
                    print(f"{row['node']}: {row['login'] or 'uses the site login'}")
                if not rows:
                    print("No lane computers yet.")
                return 0
            if not args.node:
                raise LaneLoginError("Name the lane computer: -Node NAME (zirpctl lane-login list shows them)")
            user, password = _administrator(args.user)
            if args.action == "remove":
                print(f"The login {remove(engine, args.node, admin_username=user, admin_password=password)} is gone.")
                return 0
            made = add(engine, args.node, admin_username=user, admin_password=password)
            print("\n".join(made["actions"]))
            print(f"\nOn {args.node}, as administrator:\n  zirpctl lane-login use -User {made['login']}\n"
                  f"Password (shown once, kept nowhere): {made['password']}")
            return 0
        if args.action == "use":
            if not args.user:
                raise LaneLoginError("Name the login: -User NAME (shown by zirpctl lane-login add on the Site Server)")
            print(use(args.user, getpass(f"Password of {args.user}: ")))
        else:
            print(undo() if args.action == "undo" else keep())
        return 0
    except LaneLoginError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
