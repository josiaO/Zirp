"""Write the site database to a file, and read such a file back.

PostgreSQL uses ``pg_dump -Fc -f FILE``: the dump goes straight to the disk,
compressed, whatever the size of the database. SQLite (development and demo)
writes an SQL script. Nothing here holds a whole database in memory.

Files written by earlier versions are plain SQL. ``script_from`` turns either
kind into SQL, so both can be restored in the same single transaction.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy.orm import Session

ARCHIVE_SUFFIX = ".dump"     # pg_dump custom format
SCRIPT_SUFFIX = ".sql"
BACKUP_SUFFIXES = (ARCHIVE_SUFFIX, SCRIPT_SUFFIX)
ARCHIVE_MAGIC = b"PGDMP"
DUMP_TIMEOUT = 2 * 3600      # the nightly task gets as long
TOOL_SETTINGS = {"pg_dump": "SMARTPARK_PG_DUMP", "psql": "SMARTPARK_PSQL", "pg_restore": "SMARTPARK_PG_RESTORE"}


def find_tool(name: str) -> str | None:
    """A PostgreSQL program: explicit setting, PATH, the one that came with Zirp, then the newest local install."""
    explicit = os.environ.get(TOOL_SETTINGS.get(name, ""))
    if explicit:
        return explicit
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        from app.postgres_bundle import managed

        own = Path(str(managed().get("bin_dir") or "")) / f"{name}.exe"
        if own.is_file():
            return str(own)   # the site's own server came with these
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
        candidates = list(base.glob(f"*/bin/{name}.exe"))
        candidates.sort(key=lambda p: int(p.parts[-3]) if p.parts[-3].isdigit() else 0, reverse=True)
        if candidates:
            return str(candidates[0])
    return None


def need_tool(name: str) -> str:
    tool = find_tool(name)
    if not tool:
        raise RuntimeError(f"{name} was not found. Install the PostgreSQL command-line tools on this computer, "
                           f"or set {TOOL_SETTINGS.get(name, name)}.")
    return tool


def dump_suffix(bind: Any) -> str:
    return ARCHIVE_SUFFIX if bind.dialect.name == "postgresql" else SCRIPT_SUFFIX


def is_archive(path: Path) -> bool:
    with open(path, "rb") as handle:
        return handle.read(len(ARCHIVE_MAGIC)) == ARCHIVE_MAGIC


def backup_files(folder: Path) -> list[Path]:
    """Finished backups in a folder, newest first."""
    found = []
    try:
        for path in Path(folder).iterdir():
            if path.suffix in BACKUP_SUFFIXES and path.is_file():
                found.append((path.stat().st_mtime, path))
    except OSError:
        return []
    return [path for _when, path in sorted(found, reverse=True)]


def run_pg(command: list[str], url: Any = None, *, timeout: float = DUMP_TIMEOUT) -> None:
    """Run a PostgreSQL program; RuntimeError with its own words when it fails.

    The password goes through the environment of that one process, never on the
    command line, where every user of the computer could read it.
    """
    env = os.environ.copy()
    if url is not None and url.password:
        env["PGPASSWORD"] = str(url.password)
    name = Path(command[0]).stem
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              check=False, env=env, timeout=timeout)
    except OSError as exc:
        raise RuntimeError(f"Could not start {name}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{name} did not finish within {int(timeout // 60)} minutes") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()[-800:]
        raise RuntimeError(f"{name} failed ({done.returncode}): {detail}")


def connection_args(url: Any) -> list[str]:
    return ["--host", str(url.host or "127.0.0.1"), "--port", str(url.port or 5432), "--username", str(url.username or "")]


def _dump_postgres(url: Any, target: Path) -> None:
    run_pg([need_tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges", "--no-password",
            "--file", str(target), *connection_args(url), str(url.database or "smartpark")], url)
    if not is_archive(target):
        raise RuntimeError("pg_dump returned an empty backup")


def _dump_sqlite(db: Session, target: Path) -> None:
    conn = db.connection().connection
    raw = getattr(conn, "driver_connection", None) or getattr(conn, "dbapi_connection", None) or conn
    if not hasattr(raw, "backup"):
        raise RuntimeError("SQLite backup is unavailable")
    copy = target.with_name(target.name + ".copy")
    try:
        snapshot = sqlite3.connect(copy)
        try:
            # sqlite backup() takes a consistent snapshot and includes WAL
            # content; copying the .db file directly would not.
            raw.backup(snapshot)
            with open(target, "w", encoding="utf-8", newline="\n") as out:
                for line in snapshot.iterdump():
                    out.write(line + "\n")
        finally:
            snapshot.close()
    finally:
        copy.unlink(missing_ok=True)


def dump_to_file(db: Session, out: Path) -> Path:
    """Write a consistent backup. ``out`` appears only when it is complete.

    The file's extension is set to match its format; the path that was written
    is returned.
    """
    bind = db.get_bind()
    if bind.dialect.name not in ("postgresql", "sqlite"):
        raise RuntimeError(f"Unsupported database backup engine: {bind.dialect.name}")
    out = Path(out)
    if out.suffix != dump_suffix(bind):
        out = out.with_suffix(dump_suffix(bind)) if out.suffix in BACKUP_SUFFIXES else out.with_name(out.name + dump_suffix(bind))
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(out.name + ".partial")
    try:
        if bind.dialect.name == "postgresql":
            _dump_postgres(bind.url, partial)
        else:
            _dump_sqlite(db, partial)
        with open(partial, "rb+") as handle:
            os.fsync(handle.fileno())     # a power cut must not leave a named but empty backup
        os.replace(partial, out)
    finally:
        partial.unlink(missing_ok=True)
    return out


@contextmanager
def script_from(src: Path) -> Iterator[Path]:
    """The backup as an SQL script. A damaged archive fails here, before any database is touched."""
    src = Path(src)
    if not is_archive(src):
        yield src
        return
    script = src.with_name(src.name + ".restoring")    # beside the backup: the same people may read it
    try:
        run_pg([need_tool("pg_restore"), "--no-owner", "--no-privileges", "--file", str(script), str(src)])
        yield script
    finally:
        script.unlink(missing_ok=True)


def load_script(url: Any, script: Path) -> None:
    """Replace what is in a PostgreSQL database with an SQL script, in one transaction.

    --single-transaction wraps every -c and -f: the schema reset and the load
    commit together or not at all. A script that fails half way leaves the
    database exactly as it was, not empty.
    """
    run_pg([need_tool("psql"), "--quiet", "--no-psqlrc", "--no-password", "-v", "ON_ERROR_STOP=1", *connection_args(url),
            "--dbname", str(url.database), "--single-transaction",
            "-c", "DROP SCHEMA public CASCADE; CREATE SCHEMA public;", "-f", str(script)], url)
