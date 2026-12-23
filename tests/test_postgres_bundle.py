"""The PostgreSQL that comes with Zirp: created once, never overwritten, and other servers are left alone.

Windows services are replaced by a small stand-in. The last test makes a real
server in a temporary folder on a spare port, where PostgreSQL's program files
are present; it registers no service.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path

import pytest

from app import postgres_bundle as pb
from app.infrastructure import secrets as secret_backend


@pytest.fixture(autouse=True)
def store():
    memory = secret_backend.MemorySecretStore()
    secret_backend.set_secret_store(memory)
    yield memory
    secret_backend.set_secret_store(None)


class Windows:
    """sc.exe, icacls.exe and PostgreSQL's own tools."""

    def __init__(self, broken_bin: str = ""):
        self.calls: list[list[str]] = []
        self.service: dict | None = None
        self.password = ""
        self.broken_bin = broken_bin

    def __call__(self, args, **_kwargs):
        args = [str(a) for a in args]
        self.calls.append(args)
        tool = Path(args[0]).name
        code, out = 0, ""
        if tool == "postgres.exe":
            out = f"postgres (PostgreSQL) {Path(args[0]).parents[1].name}"
        elif tool == "initdb.exe":
            data = Path(args[args.index("-D") + 1])
            self.password = Path(next(a for a in args if a.startswith("--pwfile=")).split("=", 1)[1]).read_text()
            data.mkdir()
            (data / "PG_VERSION").write_text("18\n")
            (data / "postgresql.conf").write_text("#port = 5432\n#listen_addresses = 'localhost'\n")
        elif tool == "pg_ctl.exe" and args[1] == "register":
            self.service = {"bin": str(Path(args[0]).parent), "state": "STOPPED"}
        elif tool == "pg_ctl.exe" and args[1] == "unregister":
            self.service = None
        elif tool == "sc.exe":
            if args[1] == "query":
                out = f"        STATE              : 4  {self.service['state']}" if self.service else "FAILED 1060"
            elif args[1] == "stop":
                self.service["state"] = "STOPPED"
            elif args[1] == "start" and self.service["bin"] != self.broken_bin:
                self.service["state"] = "RUNNING"
        return subprocess.CompletedProcess(args, code, out, "")


def binaries(tmp_path: Path, version: str = "18.6") -> Path:
    folder = tmp_path / "postgresql" / version / "bin"
    folder.mkdir(parents=True)
    for name in ("postgres.exe", "pg_ctl.exe", "initdb.exe"):
        (folder / name).write_bytes(b"")
    return folder


def started(name, port, run, sleep):
    run(["sc.exe", "start", name])
    if run.service["state"] != "RUNNING":
        raise pb.BundleError("did not start")


def go(bin_dir, root, windows, free=lambda _port: True):
    return pb.install(bin_dir, root=root, run=windows, free=free, start=started, sleep=lambda _s: None)


def test_first_installation(tmp_path, store):
    windows, root = Windows(), tmp_path / "site"
    done = go(binaries(tmp_path), root, windows)
    assert (done["service"], done["port"], done["created"]) == ("postgresql-zirp-18", 5432, True)
    assert windows.service["state"] == "RUNNING"
    password = store.get(pb.SUPERUSER_REF)
    assert len(password) >= 24 and windows.password == password
    # Not on any command line, in the saved facts, or left in a file.
    assert not any(password in part for call in windows.calls for part in call)
    assert not [p for p in root.rglob("*") if p.is_file() and password in p.read_text(errors="replace")]
    assert not list((root / "postgresql" / "18").glob("new-*"))
    conf = (root / "postgresql" / "18" / "data" / "postgresql.conf").read_text()
    assert "\nlisten_addresses = 'localhost'\n" in conf and "\nport = 5432\n" in conf
    assert pb.managed(root)["data_dir"].endswith("data")


def test_a_port_in_use_belongs_to_somebody_else(tmp_path):
    done = go(binaries(tmp_path), tmp_path / "site", Windows(), free=lambda port: port >= 5434)
    assert done["port"] == 5434
    with pytest.raises(pb.BundleError, match="all in use"):
        pb.choose_port(lambda _port: False)


def test_a_listening_port_is_seen_as_used():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        assert not pb.port_free(server.getsockname()[1])


def test_running_it_again_changes_nothing(tmp_path, store):
    windows, root, folder = Windows(), tmp_path / "site", binaries(tmp_path)
    go(folder, root, windows)
    password, windows.calls = store.get(pb.SUPERUSER_REF), []
    assert go(folder, root, windows)["changed"] is False
    assert {Path(c[0]).name for c in windows.calls} == {"postgres.exe", "sc.exe"}
    assert store.get(pb.SUPERUSER_REF) == password


def test_an_update_keeps_the_data_and_a_bad_one_goes_back(tmp_path):
    windows, root = Windows(), tmp_path / "site"
    old = binaries(tmp_path, "18.6")
    go(old, root, windows)
    keep = root / "postgresql" / "18" / "data" / "keep"
    keep.write_text("x")
    new = binaries(tmp_path, "18.7")
    assert go(new, root, windows)["version"] == "18.7"
    assert keep.exists() and windows.service == {"bin": str(new), "state": "RUNNING"}

    bad = binaries(tmp_path, "18.8")
    windows.broken_bin = str(bad)
    with pytest.raises(pb.BundleError, match="did not start"):
        go(bad, root, windows)
    assert windows.service == {"bin": str(new), "state": "RUNNING"} and pb.managed(root)["version"] == "18.7"


def test_uninstall_keeps_the_data_and_the_next_installation_uses_it(tmp_path):
    windows, root, folder = Windows(), tmp_path / "site", binaries(tmp_path)
    go(folder, root, windows, free=lambda port: port == 5433)
    assert pb.remove(root=root, run=windows, sleep=lambda _s: None) is True
    assert windows.service is None and pb.remove(root=root, run=windows) is False
    windows.calls = []
    done = go(folder, root, windows)
    assert (done["created"], done["port"]) == (False, 5433)
    assert "initdb.exe" not in {Path(c[0]).name for c in windows.calls}


def test_data_that_does_not_fit_is_refused_untouched(tmp_path):
    root, folder = tmp_path / "site", binaries(tmp_path)
    data = root / "postgresql" / "18" / "data"
    data.mkdir(parents=True)
    (data / "somebody.txt").write_text("x")
    with pytest.raises(pb.BundleError, match="not empty"):
        go(folder, root, Windows())
    (data / "PG_VERSION").write_text("16")
    with pytest.raises(pb.BundleError, match="made by PostgreSQL 16"):
        go(folder, root, Windows())
    assert (data / "somebody.txt").exists()


def test_another_major_version_or_lost_data_stops(tmp_path):
    windows, root, folder = Windows(), tmp_path / "site", binaries(tmp_path)
    go(folder, root, windows)
    with pytest.raises(pb.BundleError, match="planned move"):
        go(binaries(tmp_path, "19.1"), root, windows)
    (root / "postgresql" / "18" / "data").rename(tmp_path / "away")
    with pytest.raises(pb.BundleError, match="missing"):
        go(folder, root, windows)
    assert not (root / "postgresql" / "18" / "data").exists()


def test_failed_creation_leaves_nothing_behind(tmp_path):
    class Full(Windows):
        def __call__(self, args, **kwargs):
            done = super().__call__(args, **kwargs)
            return subprocess.CompletedProcess(args, 1, "No space left on device", "") if "initdb" in str(args[0]) else done

    windows, root = Full(), tmp_path / "site"
    with pytest.raises(pb.BundleError, match="No space left"):
        go(binaries(tmp_path), root, windows)
    assert windows.service is None and not pb.managed(root) and not list((root / "postgresql" / "18").iterdir())


def _program_files() -> Path | None:
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL" / "18" / "bin"
    return base if (base / "initdb.exe").is_file() else None


@pytest.mark.skipif(_program_files() is None, reason="PostgreSQL 18's program files are not on this computer")
def test_a_real_server_accepts_the_zirp_login(tmp_path):
    """initdb, the settings, the first start and the login, for real. No service is registered."""
    from app.database_config import DatabaseConfig, preflight
    from app.postgres_assistant import provision

    folder, data = _program_files(), tmp_path / "pg" / "data"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    pb.create_cluster(folder, data, port=port, password="made-up-Password-1")
    assert not list(data.parent.glob("new-*"))
    pg_ctl = str(folder / "pg_ctl.exe")
    done = pb._run([pg_ctl, "-D", str(data), "-w", "-t", "60", "start"])
    assert done.returncode == 0, done.stdout
    try:
        target = DatabaseConfig(engine="POSTGRESQL", postgres_host="127.0.0.1", postgres_port=port,
                                postgres_database="zirp", postgres_username="zirp")
        result = provision(target, admin_username=pb.SUPERUSER, admin_password="made-up-Password-1", app_password="made-up-Password-2")
        assert result.created_login and result.created_database and not result.warnings
        checked = preflight(target, initialize=True, password="made-up-Password-2")
        assert checked["ok"], checked
        with pytest.raises(Exception, match="authentication failed"):
            provision(target, admin_username=pb.SUPERUSER, admin_password="wrong", app_password="x")
    finally:
        pb._run([pg_ctl, "-D", str(data), "-m", "immediate", "-w", "stop"])
    assert json.dumps(pb.managed(tmp_path)) == "{}"


def test_the_build_check_uses_a_real_server():
    folder = _program_files()
    if folder is None:
        pytest.skip("PostgreSQL 18's program files are not on this computer")
    assert pb.selftest(folder).startswith("18.")


# ------------------------------------------------------------- setup wizard

@pytest.fixture()
def wizard(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.deployment import SITE_SERVER, DeploymentConfig
    from app.desktop.setup import SetupWizard

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(pb, "managed", lambda *_a: {"service": "postgresql-zirp-18", "port": 5433, "version": "18.6",
                                                    "bin_dir": "C:/pg/18.6/bin", "data_dir": "C:/pg/data"})
    monkeypatch.setattr("app.postgres_assistant._registry_installations", lambda: [])
    monkeypatch.setattr("app.postgres_assistant._service_statuses",
                        lambda: {"postgresql-zirp-18": "RUNNING", "postgresql-x64-17": "RUNNING"})
    page = SetupWizard(DeploymentConfig(), role_locked=SITE_SERVER)
    monkeypatch.setattr(page, "_test_database", lambda: True)
    page.initializePage(page.database_id)
    return page


def test_wizard_uses_zirps_own_server_without_typing(wizard, store, monkeypatch):
    assert wizard.pg_port.text() == "5433"
    assert wizard.pg_assistant_box.isHidden() and not wizard.pg_bundled_status.isHidden()
    seen, shown = {}, []

    def provision(target, **kwargs):
        from app.postgres_assistant import ProvisionResult

        # Saved first: a setup that stops right here finds the password again.
        assert store.get(pb.ZIRP_LOGIN_REF) == kwargs["app_password"]
        seen.update(kwargs, port=target.postgres_port)
        return ProvisionResult(created_login=not shown)

    monkeypatch.setattr("app.postgres_assistant.provision", provision)
    monkeypatch.setattr("app.desktop.setup_parts.QMessageBox.information", lambda *a, **k: shown.append(a[2]))
    # Nothing to use: says so, and creates nothing.
    assert wizard._validate_database_page() is False and "administrator" in wizard.db_status.text()
    store.put(pb.SUPERUSER_REF, "made-up-super")
    assert wizard._validate_database_page() is True
    assert (seen["admin_username"], seen["admin_password"], seen["port"]) == ("postgres", "made-up-super", 5433)
    first = wizard.pg_password.text()
    assert first == store.get(pb.ZIRP_LOGIN_REF) and first in shown[0] and "made-up-super" not in shown[0]
    # A second try uses the same password and does not show it again.
    wizard.pg_password.clear()
    assert wizard._validate_database_page() is True and wizard.pg_password.text() == first and len(shown) == 1


def test_wizard_keeps_a_database_that_was_already_chosen(wizard):
    from app.database_config import DatabaseConfig
    from app.deployment import SITE_SERVER, DeploymentConfig
    from app.desktop.setup import SetupWizard

    saved = DatabaseConfig(engine="POSTGRESQL", postgres_port=5433, postgres_secret_reference="database:abcdef")
    page = SetupWizard(DeploymentConfig(configured=True, database=saved), role_locked=SITE_SERVER)
    assert page._bundled_database() == {}
    wizard.pg_host.setText("192.0.2.10")   # somebody typed another server
    assert wizard._bundled_database() == {}


def test_backups_use_the_tools_of_the_sites_own_server(monkeypatch, tmp_path):
    from app import release_tool

    (tmp_path / "pg_dump.exe").write_bytes(b"")
    monkeypatch.delenv("SMARTPARK_PG_DUMP", raising=False)
    monkeypatch.setattr(release_tool.shutil, "which", lambda _name: None)
    monkeypatch.setattr(pb, "managed", lambda *_a: {"bin_dir": str(tmp_path)})
    if os.name == "nt":
        assert release_tool._postgres_tool("pg_dump", "SMARTPARK_PG_DUMP") == str(tmp_path / "pg_dump.exe")


# ----------------------------------------------------------------- zirpctl

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = ("Get-RoleInfo", "Get-SitePostgres", "Get-BundledPostgres", "Install-BundledPostgres", "Get-ZirpProcesses")


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_zirpctl_leaves_other_databases_alone_and_never_kills_its_own(tmp_path):
    """The real functions, with Windows' services and the Python tool replaced."""
    (tmp_path / "pg" / "18.6").mkdir(parents=True)
    (tmp_path / "pg" / "18.6" / ".complete").write_text("18.6")
    (tmp_path / "pg" / "18.5").mkdir()
    (tmp_path / "pg" / "18.7").mkdir()   # a copy that was cut short
    script = tmp_path / "t.ps1"
    script.write_text(
        f"$src = '{ROOT / 'packaging' / 'installer' / 'bin' / 'zirpctl.ps1'}'\n"
        "$ast = [Management.Automation.Language.Parser]::ParseFile($src, [ref]$null, [ref]$null)\n"
        f"$names = '{','.join(FUNCTIONS)}'.Split(',')\n"
        "$ast.FindAll({ param($a) $a -is [Management.Automation.Language.FunctionDefinitionAst] -and $names -contains $a.Name }, $true) |"
        " ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }\n"
        f"$Root = '{tmp_path}'; $PgRoot = '{tmp_path}\\pg'; $DataDir = '{tmp_path}\\data'; $PgStateFile = '{tmp_path}\\data\\postgres.json'\n"
        "New-Item -ItemType Directory $DataDir | Out-Null\n"
        "$Warnings = New-Object System.Collections.Generic.List[string]; $script:services = @(); $script:calls = @(); $script:code = 0\n"
        "function Get-Service { param($Name, $ErrorAction) $script:services | Where-Object { $_.Name -like $Name } }\n"
        "function Protect-SiteSecrets { }\n"
        "function Add-History { }\n"
        "function Invoke-PostgresBundle($v, $a) { $script:calls += ($a -join ' '); @{ Code = $script:code; Output = 'said' } }\n"
        "function Get-CimInstance { param($c, $ErrorAction) @([pscustomobject]@{ ExecutablePath = \"$Root\\a.exe\" },"
        " [pscustomobject]@{ ExecutablePath = \"$PgRoot\\18.6\\bin\\postgres.exe\" }) }\n"
        "function Show($t) { [Console]::Out.WriteLine('R ' + $t) }\n"
        "Install-BundledPostgres 'v' 'EDGE' 6>$null; Show \"edge $($calls.Count)\"\n"
        "$services = @([pscustomobject]@{ Name = 'postgresql-x64-17' }); Install-BundledPostgres 'v' 'SERVER' 6>$null; Show \"other $($calls.Count)\"\n"
        "$services = @(); Set-Content \"$DataDir\\deployment.json\" '{}'; Install-BundledPostgres 'v' 'SERVER' 6>$null; Show \"configured $($calls.Count)\"\n"
        "Remove-Item \"$DataDir\\deployment.json\"; $code = 1; Install-BundledPostgres 'v' 'SERVER' 6>$null;"
        " Show \"failed $($calls.Count) $($Warnings.Count) $(Test-Path $PgRoot\\18.5)\"\n"
        "$code = 0; Install-BundledPostgres 'v' 'SERVER' 6>$null; Show \"new $($calls[-1]) $(Test-Path $PgRoot\\18.5) $(Test-Path $PgRoot\\18.6)\"\n"
        "Set-Content $PgStateFile '{\"service\": \"postgresql-zirp-18\"}'\n"
        "$services = @([pscustomobject]@{ Name = 'postgresql-zzz' }, [pscustomobject]@{ Name = 'postgresql-zirp-18' }); Show \"site $((Get-SitePostgres).Name)\"\n"
        "Show \"kill $((Get-ZirpProcesses | ForEach-Object { Split-Path -Leaf $_.ExecutablePath }) -join ',')\"\n",
        encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=60, check=False)
    rows = [line[2:] for line in done.stdout.splitlines() if line.startswith("R ")]
    assert rows == ["edge 0", "other 0", "configured 0", "failed 1 1 True",
                    f"new install --bin {tmp_path}\\pg\\18.6\\bin False True", "site postgresql-zirp-18", "kill a.exe"], done.stdout + done.stderr
