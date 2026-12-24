"""The PostgreSQL server that comes with Zirp, for a Site Server.

``zirpctl`` runs this (elevated) while a version is activated:

    python -m app.postgres_bundle install --bin "<...>\\postgresql\\18.6\\bin"
    python -m app.postgres_bundle remove       (uninstall: the service only, never the data)
    python -m app.postgres_bundle status

What it promises:

* It only ever touches its own server: its own Windows service, its own data
  folder (``%ProgramData%\\SmartParkEdge\\postgresql\\<major>\\data``) and a
  port nobody else uses. Another PostgreSQL on the PC is left alone.
* Data is never deleted or created again. A data folder that exists is used
  as it is; one made by another major version is refused.
* The superuser password is generated here, goes to the SecretStore before the
  server exists and reaches ``initdb`` through a file that only this account
  can read. It is never printed, logged or put on a command line.
* The server listens on this computer only, until somebody runs "Allow Edge
  Nodes to reach the database".
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

SUPERUSER = "postgres"
SUPERUSER_REF = "database:bundled-superuser"
ZIRP_LOGIN_REF = "database:bundled-zirp-login"   # until the wizard has saved the site's own reference
SERVICE_PREFIX = "postgresql-zirp-"
SERVICE_ACCOUNT = r"NT AUTHORITY\NetworkService"
FIRST_PORT, LAST_PORT = 5432, 5442
MARK = "# --- Zirp (written once by app.postgres_bundle) ---"

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class BundleError(RuntimeError):
    """Something a technician can act on, in plain words."""


def _run(args: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
    # Output goes to a file, not a pipe: a server started here keeps its
    # handles, and reading a pipe would wait for as long as that server runs.
    with tempfile.TemporaryFile() as out:
        done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, check=False,
                              timeout=kwargs.pop("timeout", 180), **kwargs)
        out.seek(0)
        return subprocess.CompletedProcess(args, done.returncode, out.read().decode("utf-8", "replace"), "")


# ------------------------------------------------------------------- state

def _data_root() -> Path:
    from app.config import settings

    return Path(settings.data_dir)


def state_file(root: Path | None = None) -> Path:
    return Path(root or _data_root()) / "install" / "postgres.json"


def managed(root: Path | None = None) -> dict[str, Any]:
    """The server Zirp set up here: service, port, version, bin_dir, data_dir. {} when there is none."""
    try:
        data = json.loads(state_file(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("service") and data.get("port") else {}


def _save_state(root: Path, state: dict[str, Any]) -> None:
    path = state_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------- parts

def binary_version(bin_dir: Path, run: Runner = _run) -> str:
    exe = Path(bin_dir) / "postgres.exe"
    if not exe.is_file():
        raise BundleError(f"The PostgreSQL that comes with Zirp is incomplete ({exe} is missing). Run the installer again.")
    done = run([str(exe), "--version"], timeout=30)
    match = re.search(r"(\d+\.\d+)", done.stdout or "")
    if done.returncode != 0 or not match:
        raise BundleError(
            "The PostgreSQL that comes with Zirp could not start. The Microsoft Visual C++ runtime may be missing: "
            "restart the computer and run the installer again."
        )
    return match.group(1)


def port_free(port: int) -> bool:
    """Nobody listens there. Connecting finds servers a bind check on Windows can miss."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                if probe.connect_ex((host, port)) == 0:
                    return False
        except OSError:
            continue
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
            probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    return True


def choose_port(free: Callable[[int], bool] = port_free) -> int:
    for port in range(FIRST_PORT, LAST_PORT + 1):
        if free(port):
            return port
    raise BundleError(f"Ports {FIRST_PORT} to {LAST_PORT} are all in use, so the site database has no port to use.")


def _configured_port(data_dir: Path) -> int:
    from app.postgres_assistant import read_conf_setting

    value = read_conf_setting((data_dir / "postgresql.conf").read_text(encoding="utf-8", errors="replace"), "port")
    return int(value) if value.isdigit() else FIRST_PORT


def _current_user() -> str:
    return "\\".join(p for p in (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME")) if p)


def _icacls(run: Runner, path: Path, *args: str) -> None:
    done = run(["icacls.exe", str(path), *args, "/Q"])
    if done.returncode != 0:
        raise BundleError(f"Windows refused to protect the database folder {path}.")


def create_cluster(bin_dir: Path, data_dir: Path, *, port: int, password: str, run: Runner = _run) -> None:
    """A new, empty database server in ``data_dir``. All or nothing."""
    data_dir = Path(data_dir)
    if data_dir.exists() and any(data_dir.iterdir()):
        raise BundleError(f"{data_dir} is not empty and holds no database. Nothing was changed: move its contents away first.")
    # Made beside the final folder and renamed when complete: a power cut
    # leaves a "new-..." folder, never half a database under the real name.
    data_dir.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="new-", dir=data_dir.parent))
    pwfile = work / "pw"
    fresh = work / "data"
    try:
        # initdb gives up its administrator rights, so the account itself needs access while it runs.
        user = _current_user()
        _icacls(run, work, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
                *([f"{user}:(OI)(CI)F"] if user else []))
        pwfile.write_text(password, encoding="ascii")
        done = run([
            str(Path(bin_dir) / "initdb.exe"), "-D", str(fresh), "-U", SUPERUSER, f"--pwfile={pwfile}", "-A", "scram-sha-256",
            "-E", "UTF8", "--locale=C", "--locale-provider=builtin", "--builtin-locale=C.UTF-8", "--data-checksums",
        ], timeout=300)
        if done.returncode != 0:
            raise BundleError(f"Creating the site database failed: {(done.stdout or '').strip()[-600:]}")
        with (fresh / "postgresql.conf").open("a", encoding="utf-8", newline="\n") as conf:
            conf.write(
                f"\n{MARK}\n"
                "listen_addresses = 'localhost'\n"
                f"port = {int(port)}\n"
                "password_encryption = 'scram-sha-256'\n"
                # One log file per weekday, each overwritten a week later: the disk cannot fill up.
                "logging_collector = on\n"
                "log_directory = 'log'\n"
                "log_filename = 'postgresql-%a.log'\n"
                "log_truncate_on_rotation = on\n"
                "log_rotation_age = 1d\n"
                "log_rotation_size = 0\n"
            )
        if data_dir.exists():
            data_dir.rmdir()   # empty, checked above
        os.replace(fresh, data_dir)
    finally:
        pwfile.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)


def protect(data_dir: Path, run: Runner = _run) -> None:
    """SYSTEM, Administrators and the service account only."""
    _icacls(run, data_dir, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
            "*S-1-5-20:(OI)(CI)F")
    # Everything inside takes the folder's own list, and nothing else.
    _icacls(run, data_dir / "*", "/reset", "/T", "/C")


# ----------------------------------------------------------------- service

def _service_state(name: str, run: Runner) -> str:
    done = run(["sc.exe", "query", name], timeout=30)
    match = re.search(r"STATE\s*:\s*\d+\s+(\w+)", done.stdout or "")
    return match.group(1) if match else ""


def _wait_state(name: str, wanted: str, run: Runner, seconds: float, sleep: Callable[[float], None]) -> bool:
    for _ in range(max(1, int(seconds * 2))):
        if _service_state(name, run) == wanted:
            return True
        sleep(0.5)
    return False


def stop_service(name: str, run: Runner = _run, sleep: Callable[[float], None] = time.sleep) -> None:
    if _service_state(name, run) in {"", "STOPPED"}:
        return
    run(["sc.exe", "stop", name], timeout=60)
    if not _wait_state(name, "STOPPED", run, 60, sleep):
        raise BundleError(f"The database service {name} did not stop. Restart the computer and run the installer again.")


def register_service(bin_dir: Path, data_dir: Path, name: str, run: Runner = _run) -> None:
    done = run([str(Path(bin_dir) / "pg_ctl.exe"), "register", "-N", name, "-D", str(data_dir), "-U", SERVICE_ACCOUNT, "-S", "auto", "-w"])
    if done.returncode != 0:
        raise BundleError(f"Windows did not accept the database service {name}: {(done.stdout or '').strip()[-300:]}")
    run(["sc.exe", "description", name, "The site database that came with Zirp."])
    run(["sc.exe", "failure", name, "reset=", "86400", "actions=", "restart/5000/restart/15000/restart/60000"])


def unregister_service(bin_dir: Path, name: str, run: Runner = _run) -> None:
    done = run([str(Path(bin_dir) / "pg_ctl.exe"), "unregister", "-N", name])
    if done.returncode != 0:
        run(["sc.exe", "delete", name])


def start_service(name: str, port: int, run: Runner = _run, sleep: Callable[[float], None] = time.sleep) -> None:
    run(["sc.exe", "start", name], timeout=60)
    if not _wait_state(name, "RUNNING", run, 60, sleep):
        raise BundleError(f"The database service {name} did not start. Its log is in the 'log' folder of the database, or in Windows' Event Viewer.")
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            sleep(0.5)
    raise BundleError(f"The database service {name} runs, but nothing answers on port {port}.")


# ----------------------------------------------------------------- install

def install(bin_dir: Path, *, root: Path | None = None, run: Runner = _run, free: Callable[[int], bool] = port_free,
            start: Callable[..., None] = start_service, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Set up, repair or update (same major version) the bundled server. Safe to run again."""
    from app.infrastructure.secrets import resolve_secret, store_secret
    from app.postgres_assistant import generate_password

    root = Path(root or _data_root())
    bin_dir = Path(bin_dir)
    version = binary_version(bin_dir, run)
    major = version.split(".")[0]
    before = managed(root)
    if before and str(before.get("version", "")).split(".")[0] != major:
        raise BundleError(
            f"The site database was made by PostgreSQL {before['version']} and this installer brings {version}. It needs a "
            "planned move with a backup; nothing was changed."
        )
    data_dir = Path(before["data_dir"]) if before else root / "postgresql" / major / "data"
    name = SERVICE_PREFIX + major
    exists = (data_dir / "PG_VERSION").is_file()
    if before and not exists:
        raise BundleError(f"The site database folder {data_dir} is missing. Nothing was changed: put it back, or restore a backup.")
    created = False
    if exists:
        made_by = (data_dir / "PG_VERSION").read_text(encoding="ascii").strip()
        if made_by != major:
            raise BundleError(f"{data_dir} was made by PostgreSQL {made_by}, not {major}. Nothing was changed.")
        port = _configured_port(data_dir)
    else:
        port = choose_port(free)
        password = resolve_secret(SUPERUSER_REF) or generate_password()
        store_secret(password, kind="database", ref=SUPERUSER_REF)
        create_cluster(bin_dir, data_dir, port=port, password=password, run=run)
        created = True

    state = {"service": name, "port": port, "version": version, "bin_dir": str(bin_dir), "data_dir": str(data_dir)}
    running = _service_state(name, run)
    old_bin = Path(before.get("bin_dir") or bin_dir)
    if running == "RUNNING" and before == state:
        return {**state, "created": False, "changed": False}
    if running:
        stop_service(name, run, sleep)
        unregister_service(old_bin if (old_bin / "pg_ctl.exe").is_file() else bin_dir, name, run)
    try:
        protect(data_dir, run)
        register_service(bin_dir, data_dir, name, run)
        _save_state(root, state)
        start(name, port, run, sleep)
    except BundleError:
        # An update that does not start: the version that ran a minute ago goes back.
        if running and before and old_bin != bin_dir and (old_bin / "pg_ctl.exe").is_file():
            if _service_state(name, run):
                stop_service(name, run, sleep)
                unregister_service(bin_dir, name, run)
            register_service(old_bin, data_dir, name, run)
            _save_state(root, before)
            start(name, port, run, sleep)
        raise
    return {**state, "created": created, "changed": True}


def remove(*, root: Path | None = None, run: Runner = _run, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Take the Windows service away. The data folder and its password stay for a later installation."""
    state = managed(root)
    if not state or not _service_state(state["service"], run):
        return False
    stop_service(state["service"], run, sleep)
    unregister_service(Path(state["bin_dir"]), state["service"], run)
    return True


def selftest(bin_dir: Path) -> str:
    """A real server from these program files, in a temporary folder on a spare port, asked one question and thrown away."""
    import psycopg

    version = binary_version(bin_dir)
    with tempfile.TemporaryDirectory(prefix="zirp-pg-", ignore_cleanup_errors=True) as tmp:
        data = Path(tmp) / "data"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        password = os.urandom(16).hex()
        create_cluster(bin_dir, data, port=port, password=password)
        pg_ctl = str(Path(bin_dir) / "pg_ctl.exe")
        done = _run([pg_ctl, "-D", str(data), "-w", "-t", "60", "start"])
        try:
            if done.returncode != 0:
                raise BundleError(f"The server did not start: {done.stdout.strip()[-400:]}")
            with psycopg.connect(host="127.0.0.1", port=port, user=SUPERUSER, password=password, dbname="postgres", connect_timeout=10) as db:
                db.execute("SELECT lower('A')").fetchone()
        finally:
            _run([pg_ctl, "-D", str(data), "-m", "immediate", "-w", "stop"])
    return version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.postgres_bundle")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("install").add_argument("--bin", required=True)
    sub.add_parser("selftest").add_argument("--bin", required=True)
    sub.add_parser("remove")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            done = install(Path(args.bin))
            what = "created" if done["created"] else "updated" if done["changed"] else "already running"
            print(f"Site database: PostgreSQL {done['version']}, service {done['service']}, port {done['port']} ({what}).")
        elif args.command == "selftest":
            print(f"PostgreSQL {selftest(Path(args.bin))} starts and answers.")
        elif args.command == "remove":
            print("Database service removed; the data is kept." if remove() else "No database service of Zirp's own.")
        else:
            print(json.dumps(managed()))
    except BundleError as exc:
        print(str(exc))
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"The site database could not be set up: {type(exc).__name__}: {str(exc)[:300]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
