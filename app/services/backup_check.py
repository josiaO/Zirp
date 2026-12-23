"""Does the newest backup really restore? Tried once a month, in a scratch database.

A PostgreSQL backup is loaded into a small private server that exists only for
the test: its own temporary folder, its own random password, a free port on
127.0.0.1. The site's server is not used at all, so the test cannot damage it,
and the site's database login needs no extra rights. An SQLite backup is loaded
into a temporary file.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from app.services.database_dump import is_archive, load_script, need_tool, script_from

SCRATCH_PREFIX = "zirp-restore-test-"
MUST_HAVE = ("alembic_version", "users", "parking_sessions", "payment_transactions")
ROOM_FACTOR = 12     # a compressed backup grows about this much as a script and as a database


class BackupCheckError(RuntimeError):
    """The backup did not pass; in plain words."""


def _program(args: list[str], *, timeout: float) -> str:
    # Output goes to a file: a server started here keeps its handles, and
    # reading a pipe would wait for as long as that server runs.
    with tempfile.TemporaryFile() as out:
        try:
            done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, check=False, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"{Path(args[0]).stem} could not run: {type(exc).__name__}") from exc
        out.seek(0)
        words = out.read().decode("utf-8", "replace").strip()
    if done.returncode != 0:
        raise RuntimeError(f"{Path(args[0]).stem} failed ({done.returncode}): {words[-400:]}")
    return words


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _own_folder(folder: Path) -> None:
    """initdb and the server give up administrator rights: the account itself needs the folder."""
    if os.name != "nt":
        return
    who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=False, timeout=30)
    found = re.search(r"S-1-[\d-]+", who.stdout or "")
    if found:
        subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r", f"*{found.group(0)}:(OI)(CI)F",
                        "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "/Q"], capture_output=True, check=False, timeout=60)


@contextmanager
def scratch_server(base: Path | None = None) -> Iterator[URL]:
    """A PostgreSQL server for one test: started, handed over as a URL, stopped and removed."""
    initdb, pg_ctl = need_tool("initdb"), need_tool("pg_ctl")
    folder = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=base))
    data, pwfile = folder / "data", folder / "pw"
    started = False
    try:
        _own_folder(folder)
        password = secrets.token_urlsafe(24)
        pwfile.write_text(password, encoding="ascii")
        _program([initdb, "-D", str(data), "-U", "scratch", f"--pwfile={pwfile}", "-A", "scram-sha-256", "-E", "UTF8",
                  "--locale=C", "--no-sync"], timeout=300)
        pwfile.unlink()
        port = _free_port()
        with open(data / "postgresql.conf", "a", encoding="utf-8") as conf:
            # Nothing here has to survive, so nothing is flushed to the disk.
            conf.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
                       "fsync = off\nfull_page_writes = off\nsynchronous_commit = off\nmax_connections = 10\n")
        started = True
        _program([pg_ctl, "-D", str(data), "-l", str(folder / "server.log"), "-w", "-t", "60", "start"], timeout=90)
        yield URL.create("postgresql+psycopg", "scratch", password, "127.0.0.1", port, "postgres")
    finally:
        if started:
            try:
                _program([pg_ctl, "-D", str(data), "-m", "immediate", "-w", "stop"], timeout=90)
            except RuntimeError:
                pass
        shutil.rmtree(folder, ignore_errors=True)


def _expected_revision(backup: Path) -> str:
    try:
        return str(json.loads(Path(f"{backup}.json").read_text(encoding="utf-8")).get("schema_revision") or "")
    except (OSError, ValueError):
        return ""


def _look(url: Any, backup: Path) -> dict[str, Any]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        tables = set(inspect(engine).get_table_names())
        missing = [name for name in MUST_HAVE if name not in tables]
        if missing:
            raise BackupCheckError(f"The restored database has no {', '.join(missing)}.")
        with engine.connect() as conn:
            revision = str(conn.scalar(text("SELECT version_num FROM alembic_version")) or "")
            users = int(conn.scalar(text("SELECT count(*) FROM users")) or 0)
            visits = int(conn.scalar(text("SELECT count(*) FROM parking_sessions")) or 0)
            payments = int(conn.scalar(text("SELECT count(*) FROM payment_transactions")) or 0)
    finally:
        engine.dispose()
    expected = _expected_revision(backup)
    if expected and revision != expected:
        raise BackupCheckError(f"The restored database is at step {revision or 'none'}, the backup was made at {expected}.")
    if not users:
        raise BackupCheckError("The restored database has no users.")
    return {"tables": len(tables), "visits": visits, "payments": payments, "schema_revision": revision}


def check_backup(backup: Path, *, scratch_dir: Path | None = None) -> dict[str, Any]:
    """Restore ``backup`` into a scratch database and look inside. BackupCheckError when it is not good."""
    backup = Path(backup)
    archive = is_archive(backup)
    with open(backup, "rb") as handle:
        postgres = archive or b"PostgreSQL database dump" in handle.read(200)
    room = shutil.disk_usage(scratch_dir or tempfile.gettempdir()).free
    need = backup.stat().st_size * (ROOM_FACTOR if archive else 3) + 200 * 1024**2
    if room < need:
        raise RuntimeError(f"Not enough free disk space to test the backup ({need // 1024**2} MB needed).")
    if postgres:
        need_tool("pg_restore")
        need_tool("psql")              # a missing program says nothing about the backup
        readable = False
        try:
            with script_from(backup) as script:
                readable = True        # a damaged file is found before a server is started
                with scratch_server(scratch_dir) as url:
                    try:
                        load_script(url, script)
                    except RuntimeError as exc:
                        raise BackupCheckError(f"The backup could not be restored: {exc}") from exc
                    return _look(url, backup)
        except BackupCheckError:
            raise
        except RuntimeError as exc:
            if readable:
                raise
            raise BackupCheckError(f"The backup could not be read: {exc}") from exc
    folder = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=scratch_dir))
    try:
        conn = sqlite3.connect(folder / "scratch.db")
        try:
            conn.executescript(backup.read_text(encoding="utf-8"))
        except (sqlite3.Error, UnicodeDecodeError) as exc:
            raise BackupCheckError(f"The backup could not be restored: {exc}") from exc
        finally:
            conn.close()
        return _look(f"sqlite:///{(folder / 'scratch.db').as_posix()}", backup)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
