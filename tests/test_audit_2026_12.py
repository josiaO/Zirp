"""Regressions from the December 2026 desktop/installer audit."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.database_config import POSTGRESQL, DatabaseConfig
from app.deployment import CONFIGURED, EDGE_NODE, SITE_SERVER, DeploymentConfig

REPO = Path(__file__).resolve().parents[1]


def _deployment(**kwargs) -> DeploymentConfig:
    return DeploymentConfig(**kwargs)


@pytest.fixture
def no_explicit_database(monkeypatch):
    monkeypatch.delenv("SMARTPARK_DATABASE_URL", raising=False)


def test_admin_commands_use_the_site_postgresql_database(monkeypatch, no_explicit_database):
    """reset-admin used to fall back to a local SQLite file on a PostgreSQL site."""
    import app.cli as cli
    import app.database_config as database_config
    import app.deployment as deployment

    db = DatabaseConfig(engine=POSTGRESQL, postgres_host="192.0.2.10", postgres_database="zirp", postgres_username="zirp")
    monkeypatch.setattr(deployment, "load_deployment_config",
                        lambda: _deployment(configured=True, state=CONFIGURED, role=SITE_SERVER, database=db))
    applied = []
    monkeypatch.setattr(database_config, "apply_runtime_database_config", lambda config: applied.append(config) or "url")

    cli._use_site_database()

    assert applied == [db]


def test_admin_commands_refuse_an_unconfigured_computer(monkeypatch, no_explicit_database):
    import app.cli as cli
    import app.deployment as deployment

    monkeypatch.setattr(deployment, "load_deployment_config", lambda: _deployment())
    with pytest.raises(SystemExit, match="setup wizard"):
        cli._use_site_database()


def test_admin_commands_refuse_an_edge_node(monkeypatch, no_explicit_database):
    import app.cli as cli
    import app.deployment as deployment

    monkeypatch.setattr(deployment, "load_deployment_config",
                        lambda: _deployment(configured=True, state=CONFIGURED, role=EDGE_NODE))
    with pytest.raises(SystemExit, match="Site Server"):
        cli._use_site_database()


def test_explicit_database_url_still_wins_for_development(monkeypatch):
    import app.cli as cli
    import app.deployment as deployment

    monkeypatch.setenv("SMARTPARK_DATABASE_URL", "sqlite:///dev.db")
    monkeypatch.setattr(deployment, "load_deployment_config",
                        lambda: pytest.fail("deployment.json must not be read when a URL is set"))
    cli._use_site_database()


def test_edge_node_database_diagnoses_point_at_the_one_step_helper():
    from app.postgres_assistant import SITE_SERVER_LAN_HELPER, diagnose_connection_error, unreachable_diagnosis

    remote = DatabaseConfig(engine=POSTGRESQL, postgres_host="192.0.2.10", postgres_database="zirp", postgres_username="zirp")
    for kind in ("REFUSED", "TIMEOUT", "UNREACHABLE"):
        assert SITE_SERVER_LAN_HELPER in unreachable_diagnosis(remote, kind)["remediation"]
    hba = diagnose_connection_error('no pg_hba.conf entry for host "192.0.2.21"', remote, client_address="192.0.2.21")
    assert "host zirp zirp 192.0.2.21/32 scram-sha-256" in hba["remediation"]
    assert SITE_SERVER_LAN_HELPER in hba["remediation"]


def test_cashier_sign_in_failure_is_not_blamed_on_processing_node_rules():
    """A wrong 10-character staff password was answered with Edge Node rules."""
    source = (REPO / "app" / "desktop" / "main" / "10_auth.py").read_text(encoding="utf-8")
    branch = source.split("def _login_failed", 1)[1].split("elif isinstance(e, SiteServerUnreachable)", 1)[0]
    assert "elif edge_node_login:" in branch
    assert "elif len(self.pwd.text()) < 12" not in branch
    assert "python -m app.cli" not in branch   # no developer commands for cashiers


def test_media_cleanup_runs_off_the_event_loop():
    source = (REPO / "app" / "api" / "runtime_parts" / "01_bootstrap.py").read_text(encoding="utf-8")
    loop = source.split("async def _diagnostic_heartbeat_loop", 1)[1].split("\ndef ", 1)[0]
    assert "await asyncio.to_thread(_prune)" in loop
    # Claimed before running, so a failing cleanup is not retried every 30 s.
    assert loop.index("last_media_prune = time.monotonic()") < loop.index("await asyncio.to_thread(_prune)")


def test_zirpctl_rotates_service_logs_while_running_and_backs_up_nightly():
    script = (REPO / "packaging" / "installer" / "bin" / "zirpctl.ps1").read_text(encoding="utf-8")
    assert "AppRotateOnline 1" in script
    assert "AppRotateOnline 0" not in script
    assert 'backup -Label nightly -Daily' in script
    assert '"reset-admin" { Invoke-ResetAdmin }' in script
    assert '"postgres-lan" { Invoke-PostgresLan }' in script
    # The admin password printed by reset-admin must never be transcribed to a log.
    reset = script.split("function Invoke-ResetAdmin", 1)[1].split("\nfunction ", 1)[0]
    assert reset.index("Stop-Transcript") < reset.index("app.cli reset-admin")


def test_installer_role_parameter_matches_whole_keys_only():
    iss = (REPO / "packaging" / "installer" / "Zirp.iss").read_text(encoding="utf-8")
    assert "Pos(',' + FromCmd + ',', ',' + RoleKeys + ',')" in iss


# --- H1: site secrets readable by every Windows user ------------------------------------------

@pytest.mark.parametrize("role,elevated,needed", [
    ("COMBINED", False, True), ("SERVER", False, True), ("EDGE", False, True),
    ("COMBINED", True, False),                       # already an administrator
    ("OPERATOR", False, False), ("KIOSK", False, False),   # no site secrets, users are not admins
    ("", False, False),                              # development checkout, no installer role
])
def test_setup_wizard_is_elevated_only_where_site_secrets_live(role, elevated, needed):
    from app.desktop.elevation import setup_needs_elevation

    assert setup_needs_elevation(role, elevated=elevated) is needed


def test_elevated_setup_command_line_round_trips():
    from app.desktop.elevation import _quote, parse_setup_arguments, setup_arguments

    args = setup_arguments("edge_node")
    assert args[:3] == ["-m", "app.desktop.launch", "--setup"]
    assert parse_setup_arguments(args[2:]) == (True, "EDGE_NODE")
    assert parse_setup_arguments(["--setup"]) == (True, "")
    assert parse_setup_arguments([]) == (False, "")
    assert _quote(r"C:\Program Files\x") == r'"C:\Program Files\x"'


def test_every_wizard_launch_goes_through_the_elevation_helper():
    source = (REPO / "app" / "desktop" / "main" / "99_entrypoint.py").read_text(encoding="utf-8")
    main = source.split("\ndef main():", 1)[1]
    assert "SetupWizard(" not in main
    assert main.count("_run_setup_wizard(") == 4
    launch = (REPO / "app" / "desktop" / "launch.py").read_text(encoding="utf-8")
    # The elevated copy must not wait for the instance lock its parent holds.
    assert launch.index("setup_only, role_lock = parse_setup_arguments") < launch.index('acquire_instance_lock("desktop")')


def test_desktop_starts_when_zirp_env_is_protected(monkeypatch, tmp_path):
    import builtins

    import app.config as config

    monkeypatch.delenv("SMARTPARK_ENV_FILE", raising=False)
    monkeypatch.setattr(config, "default_data_dir", lambda: tmp_path)
    protected = tmp_path / "config" / "zirp.env"
    protected.parent.mkdir()
    protected.write_text("SMARTPARK_CLICKPESA_API_KEY=not-for-cashiers\n", encoding="utf-8")
    real_open = builtins.open

    def deny(path, *args, **kwargs):
        if Path(path) == protected:
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny)
    location = config.env_file_location()
    assert location.name == config.UNREADABLE_ENV_FILE_NAME
    assert not location.exists()          # pydantic-settings then simply reads no file
    monkeypatch.setattr(builtins, "open", real_open)
    assert config.env_file_location() == protected


def test_env_tool_explains_a_protected_settings_file(monkeypatch, tmp_path):
    import app.config as config
    import app.env_tool as env_tool

    monkeypatch.setattr(config, "env_file_location", lambda: tmp_path / config.UNREADABLE_ENV_FILE_NAME)
    with pytest.raises(PermissionError, match="administrator"):
        env_tool.env_file_path()


def test_zirpctl_locks_secrets_on_service_roles_and_unlocks_elsewhere():
    script = (REPO / "packaging" / "installer" / "bin" / "zirpctl.ps1").read_text(encoding="utf-8")
    body = script.split("function Protect-SiteSecrets", 1)[1].split("\nfunction ", 1)[0]
    assert '$lock = $R -and (Get-RoleInfo $R).Services' in body
    assert '/setowner "*S-1-5-32-544"' in body
    assert '/inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"' in body
    assert "/reset /T" in body                      # kiosk / operator: inherited permissions back
    activate = script.split("function Invoke-Activate", 1)[1].split("\nfunction ", 1)[0]
    rollback = script.split("function Invoke-Rollback", 1)[1].split("\nfunction ", 1)[0]
    assert "Protect-SiteSecrets $R" in activate and "Protect-SiteSecrets $R" in rollback


# --- H3: synchronous database work on the event loop ------------------------------------------

# Async functions still allowed to open a Session on the main event loop. Each
# one handles a car that is there now: it saves the capture and its evidence
# (recognition side) before the barrier decision, which itself runs on the lane
# decision loop (app/services/decision_loop.py); ``lifespan`` runs once at start-up.
# Functions decorated ``@runs_on_decision_loop`` run there and are not counted.
# Polling and housekeeping loops must read in a worker thread (``run_db`` /
# ``asyncio.to_thread``). Shrink this list; do not grow it.
_EVENT_LOOP_SESSION_ALLOWED = {
    ("app/api/runtime_parts/01_bootstrap.py", "lifespan"),
    ("app/api/runtime_parts/04_media.py", "_read_presence_now"),
    ("app/api/runtime_parts/04_media.py", "_run_presence_alpr_background"),
    ("app/api/runtime_parts/05_background_tasks.py", "_outbox_loop"),
    ("app/api/runtime_parts/05_background_tasks.py", "_onvif_capture"),
    ("app/api/runtime_parts/05_background_tasks.py", "_restore_hvx_sessions"),
    ("app/api/runtime_parts/05_background_tasks.py", "_maybe_local_ipcam_alpr"),
    ("app/api/runtime_parts/05_recognition_ingest.py", "_read_fallback_frame"),
    ("app/api/runtime_parts/05_recognition_ingest.py", "_process_native_capture"),
    ("app/api/runtime_parts/05_recognition_ingest.py", "_drain_camera_events"),
    ("app/api/runtime_parts/05_recognition_ingest.py", "_maybe_watch_local_alpr"),
}
_SESSION_OPENERS = {"short_session", "SessionLocal"}


def _async_functions_opening_sessions() -> set[tuple[str, str]]:
    import ast

    found: set[tuple[str, str]] = set()
    for path in sorted((REPO / "app").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(REPO).as_posix()

        def walk(node, owner):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                    walk(child, None)                 # a sync helper: runs where it is called
                elif isinstance(child, ast.AsyncFunctionDef):
                    decorators = {getattr(d, "id", None) or getattr(d, "attr", None) for d in child.decorator_list}
                    on_decision_loop = bool(decorators & {"runs_on_decision_loop", "_runs_on_decision_loop"})
                    walk(child, None if on_decision_loop else child.name)
                else:
                    if owner and isinstance(child, ast.Call):
                        func = child.func
                        name = getattr(func, "id", None) or getattr(func, "attr", None)
                        if name in _SESSION_OPENERS:
                            found.add((relative, owner))
                    walk(child, owner)

        walk(tree, None)
    return found


def test_polling_loops_read_the_database_off_the_event_loop():
    found = _async_functions_opening_sessions()
    added = sorted(found - _EVENT_LOOP_SESSION_ALLOWED)
    assert not added, (
        "These async functions open a database session on the event loop. On an Edge Node the "
        "database is across the network: read in a worker thread (run_db / asyncio.to_thread). "
        f"{added}"
    )
    # Fixed ones stay fixed: remove an entry from the list when its last session goes.
    assert not sorted(_EVENT_LOOP_SESSION_ALLOWED - found)


def test_camera_event_configuration_is_read_in_a_thread():
    source = (REPO / "app" / "api" / "runtime_parts" / "05_background_tasks.py").read_text(encoding="utf-8")
    loop = source.split("async def _camera_event_loop", 1)[1].split("\nasync def ", 1)[0]
    assert "await run_db(_camera_event_config)" in loop
    worker = (REPO / "app" / "recognition_worker" / "00_context.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(_read_configuration)" in worker


# --- H3 (continued): barrier decisions run on the lane decision loop -----------------------------

def test_every_lane_decision_entry_point_runs_on_the_decision_loop():
    from app.application import live_parking
    from app.application.entry_lane import EntryLaneController
    from app.application.exit_lane import ExitLaneController

    for fn in (live_parking.handle_live_entry, live_parking.handle_live_exit, live_parking.handle_operator_entry,
               EntryLaneController.submit, EntryLaneController.confirm_receipt_taken,
               EntryLaneController.operator_admit_without_receipt, EntryLaneController.retry_gate,
               EntryLaneController.vehicle_left, ExitLaneController.submit_plate, ExitLaneController.submit_qr,
               ExitLaneController.vehicle_passed):
        assert getattr(fn, "__runs_on_decision_loop__", False), fn.__qualname__


def test_a_slow_decision_does_not_stall_the_main_loop():
    import asyncio
    import threading
    import time

    from app.services import decision_loop

    main_thread = threading.get_ident()

    async def slow_decision():
        time.sleep(0.6)                        # a synchronous database wait
        return threading.get_ident()

    async def scenario():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.02)

        tick_task = asyncio.create_task(ticker())
        ran_on = await decision_loop.decide(slow_decision())
        tick_task.cancel()
        return ran_on, ticks

    ran_on, ticks = asyncio.run(scenario())
    assert ran_on != main_thread
    assert ticks >= 10                         # the main loop kept running meanwhile


def test_decision_errors_and_nested_calls():
    import asyncio

    from app.services.decision_loop import decide, on_decision_thread, runs_on_decision_loop

    @runs_on_decision_loop
    async def inner():
        return on_decision_thread()

    @runs_on_decision_loop
    async def outer():
        return await inner()                   # no second hop

    async def failing():
        raise ValueError("no such visit")

    assert asyncio.run(outer()) is True
    with pytest.raises(ValueError, match="no such visit"):
        asyncio.run(decide(failing()))


def test_cancelled_caller_waits_until_the_decision_has_stopped():
    import asyncio
    import time

    from app.services import decision_loop

    state = {"finished": False}

    async def decision():
        try:
            await asyncio.sleep(5)
        finally:
            time.sleep(0.2)                    # still using the shared Session
            state["finished"] = True

    async def scenario():
        task = asyncio.create_task(decision_loop.decide(decision()))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return state["finished"]

    assert asyncio.run(scenario()) is True


def test_capture_path_reads_decision_inputs_in_a_thread():
    source = (REPO / "app" / "api" / "runtime_parts" / "05_scope.py").read_text(encoding="utf-8")
    body = source.split("async def _persist_capture_event", 1)[1].split("\nasync def ", 1)[0].split("\ndef ", 1)[0]
    for call in ("asyncio.to_thread(_active_and_previous", "asyncio.to_thread(_decision_inputs",
                 "asyncio.to_thread(_note_session_camera"):
        assert call in body, call
    import re

    assert re.search(r"asyncio\.to_thread\(\s*persist_event,", body)
    for blocking in ("lookup_entitlement(db", "active_for_plate(db", "db.get(Gate", "is_enabled(\"parking.sessions\", db)"):
        assert blocking not in body, blocking
