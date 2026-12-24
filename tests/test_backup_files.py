"""Backups go straight to a file, and every kind Zirp ever wrote restores all or nothing."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app import release_tool
from app.services import backup, backup_check, database_dump

ROOT = Path(__file__).resolve().parents[1]
CTL = ROOT / "packaging" / "installer" / "bin" / "zirpctl.ps1"


def _fake_postgres():
    url = SimpleNamespace(host="192.0.2.10", port=5432, username="zirp", password="not-a-real-password", database="site")
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), url=url)
    return SimpleNamespace(get_bind=lambda: bind)


def _pretend_pg_dump(monkeypatch, body=b"PGDMP rest", code=0):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[command.index("--file") + 1]).write_bytes(body)
        return subprocess.CompletedProcess(command, code, b"", b"server closed the connection" if code else b"")

    monkeypatch.setenv("SMARTPARK_PG_DUMP", "pg_dump")
    monkeypatch.setattr(database_dump.subprocess, "run", run)
    return calls


# ---------------------------------------------------------------- writing

def test_pg_dump_writes_the_file_itself(monkeypatch, tmp_path):
    calls = _pretend_pg_dump(monkeypatch)
    out = database_dump.dump_to_file(_fake_postgres(), tmp_path / "nightly.sql")
    assert out == tmp_path / "nightly.dump" and database_dump.is_archive(out)
    command, kwargs = calls[0]
    assert "--format=custom" in command
    assert kwargs["stdout"] == subprocess.DEVNULL           # nothing comes back through memory
    assert kwargs["timeout"] >= 3600                        # a big site takes longer than two minutes
    assert "not-a-real-password" not in " ".join(command) and kwargs["env"]["PGPASSWORD"] == "not-a-real-password"
    assert [p.name for p in tmp_path.iterdir()] == ["nightly.dump"]


@pytest.mark.parametrize("body, code, says", [(b"PGDMP half", 1, "server closed"), (b"", 0, "empty")])
def test_a_failed_dump_leaves_no_file_and_keeps_the_old_one(monkeypatch, tmp_path, body, code, says):
    old = tmp_path / "nightly.dump"
    old.write_bytes(b"PGDMP yesterday")
    _pretend_pg_dump(monkeypatch, body, code)
    with pytest.raises(RuntimeError, match=says) as raised:
        database_dump.dump_to_file(_fake_postgres(), old)
    assert "not-a-real-password" not in str(raised.value)
    assert old.read_bytes() == b"PGDMP yesterday" and len(list(tmp_path.iterdir())) == 1


def test_sqlite_is_written_as_a_script(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'site.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE visits (id INTEGER PRIMARY KEY, plate TEXT)"))
        conn.execute(text("INSERT INTO visits (plate) VALUES ('T000TEST')"))
    with Session(engine) as db:
        out = database_dump.dump_to_file(db, tmp_path / "copies" / "one")
    engine.dispose()
    assert out.name == "one.sql" and "T000TEST" in out.read_text(encoding="utf-8")
    assert [p.name for p in out.parent.iterdir()] == ["one.sql"]


def test_a_temporary_dump_is_removed(monkeypatch):
    _pretend_pg_dump(monkeypatch)
    with backup.temporary_dump(_fake_postgres()) as dump:
        assert dump.suffix == ".dump" and dump.is_file()
    assert not dump.parent.exists()


# -------------------------------------------------------------- with a real server

def _have_server() -> bool:
    return all(database_dump.find_tool(name) for name in ("initdb", "pg_ctl", "pg_dump", "pg_restore", "psql"))


@pytest.fixture(scope="module")
def server():
    """A private throw-away server, never the one this PC may run for a site."""
    if not _have_server():
        pytest.skip("no PostgreSQL programs on this computer")
    with backup_check.scratch_server() as url:
        yield url


@pytest.fixture()
def site(server, monkeypatch):
    """A small Zirp database on the scratch server."""
    from app.db import Base
    from app.models import ParkingSession, Site, User

    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS site WITH (FORCE)"))
        conn.execute(text("CREATE DATABASE site"))
    admin.dispose()
    engine = create_engine(server.set(database="site"))
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.execute(text("CREATE TABLE alembic_version (version_num varchar(40))"))
        db.execute(text("INSERT INTO alembic_version VALUES ('0027')"))
        db.add(User(username="boss", password_hash="x"))
        db.add(Site(id=1, name="Test"))
        db.flush()
        db.add(ParkingSession(plate="T000TEST"))
        db.commit()
    monkeypatch.setattr(release_tool, "_engine", lambda: engine)
    monkeypatch.setattr("app.db.SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(release_tool, "schema_revision", lambda: "0027")
    yield engine
    engine.dispose()


def _plates(engine):
    with engine.connect() as conn:
        return sorted(conn.scalars(text("SELECT plate FROM parking_sessions")))


def _later_visit(engine):
    with engine.begin() as conn:
        conn.execute(text("UPDATE parking_sessions SET plate = 'T111TEST'"))
        conn.execute(text("CREATE TABLE from_a_newer_version (id int)"))


def test_backup_and_restore_with_a_real_server(site, tmp_path):
    made = Path(release_tool.backup(tmp_path / "before.sql")["path"])
    assert made.name == "before.dump" and Path(f"{made}.json").is_file()
    _later_visit(site)
    kept = Path(release_tool.restore(made)["kept_previous"])
    assert _plates(site) == ["T000TEST"]
    with site.connect() as conn:       # what the newer version added is gone too
        assert conn.scalar(text("SELECT to_regclass('from_a_newer_version')")) is None
    assert not list(tmp_path.glob("*.restoring"))
    release_tool.restore(kept)         # and the kept copy is itself a good backup
    assert _plates(site) == ["T111TEST"]


def test_a_plain_file_of_an_earlier_version_still_restores(site, server, tmp_path):
    old = tmp_path / "20260101-before-1.0.sql"
    database_dump.run_pg([database_dump.need_tool("pg_dump"), "--format=plain", "--no-owner", "--no-privileges",
                          "--file", str(old), *database_dump.connection_args(server), "site"], server)
    _later_visit(site)
    release_tool.restore(old)
    assert _plates(site) == ["T000TEST"]


@pytest.mark.parametrize("damage", ["cut", "script"])
def test_a_damaged_backup_changes_nothing(site, tmp_path, damage):
    made = Path(release_tool.backup(tmp_path / "x")["path"])
    if damage == "cut":
        made.write_bytes(made.read_bytes()[: made.stat().st_size // 2])
    else:
        made = tmp_path / "broken.sql"
        made.write_text("CREATE TABLE a (id int);\nSELECT nonsense FROM nowhere;\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="unchanged"):
        release_tool.restore(made)
    assert _plates(site) == ["T000TEST"]
    with pytest.raises(backup_check.BackupCheckError):
        backup_check.check_backup(made)


def test_the_restore_test_reports_what_it_found(site, tmp_path, monkeypatch, capsys):
    made = Path(release_tool.backup(tmp_path / "x")["path"])
    found = backup_check.check_backup(made, scratch_dir=tmp_path)
    assert found["visits"] == 1 and found["schema_revision"] == "0027"
    assert not list(tmp_path.glob(f"{backup_check.SCRATCH_PREFIX}*"))
    # As the nightly task does it: written down, and a bad one is reported to the caller.
    monkeypatch.setattr(release_tool, "_configure_database", lambda: None)
    ask = ["restore-test", "--in", str(made), "--if-due"]
    assert release_tool.main(ask) == 0 and "1 visits" in capsys.readouterr().out
    assert release_tool.main(ask) == 0 and "not due" in capsys.readouterr().out
    Path(f"{made}.json").write_text('{"schema_revision": "0031"}', encoding="utf-8")
    assert release_tool.main(ask[:3]) == 4 and "0031" in capsys.readouterr().out


def test_the_restore_test_of_an_sqlite_backup(tmp_path):
    good = "CREATE TABLE alembic_version (version_num text); INSERT INTO alembic_version VALUES ('1');\n" + "".join(
        f"CREATE TABLE {name} (id integer);\n" for name in ("users", "parking_sessions", "payment_transactions"))
    file = tmp_path / "a.sql"
    file.write_text(good, encoding="utf-8")
    with pytest.raises(backup_check.BackupCheckError, match="no users"):
        backup_check.check_backup(file)
    file.write_text(good + "INSERT INTO users VALUES (1);", encoding="utf-8")
    assert backup_check.check_backup(file)["visits"] == 0


def test_an_archive_is_refused_on_sqlite(tmp_path, monkeypatch):
    db = tmp_path / "site.db"
    sqlite3.connect(db).close()
    monkeypatch.setattr(release_tool, "_engine", lambda: create_engine(f"sqlite:///{db.as_posix()}"))
    archive = tmp_path / "a.dump"
    archive.write_bytes(b"PGDMP...")
    with pytest.raises(SystemExit, match="PostgreSQL backup"):
        release_tool.restore(archive)
    assert db.is_file()


# ---------------------------------------------------------------- zirpctl

windows = pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell.exe"), reason="Windows PowerShell only")
STAGE = """
$ErrorActionPreference = "Stop"
$names = "Get-ToolAnswer", "Get-BackupFiles", "Remove-OldBackups", "Backup-Database"
$ast = [System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$null)
$ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $names -contains $n.Name }, $true) |
    ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
$dir = '%s'; $BackupDir = $dir; $newTool = $true
function icacls.exe { }
function Invoke-ReleaseTool($V, $A) {
    $file = $A[2]; $said = '{"file": "x"}'
    if ($newTool) { $file = $file -replace "\\.sql$", ".dump"; $said = (@{ path = $file } | ConvertTo-Json -Compress) }
    Set-Content -LiteralPath $file "x"
    return @{ Code = 0; Output = "a warning`r`n$said" }
}
"""


@windows
def test_zirpctl_knows_both_kinds_of_backup(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    for age, name in enumerate(["5-before-2.0.dump", "4-before-2.0.sql", "3-nightly.sql", "2-nightly.dump", "1-nightly.sql"]):
        (folder / name).write_text("x")
        (folder / f"{name}.json").write_text("{}")
        os.utime(folder / name, (1_700_000_000 - age * 100,) * 2)
    for name in ("cut.dump.partial", "running.partial"):
        (folder / name).write_text("x")
    os.utime(folder / "cut.dump.partial", (1_700_000_000,) * 2)
    script = tmp_path / "t.ps1"
    script.write_text(STAGE % (CTL, folder) + """
"found " + ((Get-BackupFiles $dir "*-before-2.0" | ForEach-Object Name) -join " ")
Remove-OldBackups $dir 3
"kept " + ((Get-ChildItem $dir | Sort-Object Name | ForEach-Object Name) -join " ")
"new " + (Split-Path -Leaf (Backup-Database "v" "9-a" $dir 6>$null))
$newTool = $false
"old " + (Split-Path -Leaf (Backup-Database "v" "9-b" $dir 6>$null))
""", encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    says = dict(line.split(" ", 1) for line in done.stdout.splitlines() if " " in line)
    assert says["found"] == "5-before-2.0.dump 4-before-2.0.sql"
    assert says["kept"] == ("3-nightly.sql 3-nightly.sql.json 4-before-2.0.sql 4-before-2.0.sql.json "
                            "5-before-2.0.dump 5-before-2.0.dump.json running.partial")
    assert (says["new"], says["old"]) == ("9-a.dump", "9-b.sql")


def test_a_rollback_restores_with_the_version_that_made_the_newest_kind():
    ctl = CTL.read_text(encoding="utf-8-sig")
    rollback = ctl[ctl.index("function Invoke-Rollback"):ctl.index("function Show-Status")]
    assert '(Join-Path $Versions $active) @("restore"' in rollback
    assert '"pg_restore"' in (ROOT / "packaging" / "installer" / "build.ps1").read_text(encoding="utf-8-sig")
