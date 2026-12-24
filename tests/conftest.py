"""Shared test setup."""

import atexit
import os
import shutil
import tempfile

import pytest

# Everything the app writes (database, photos, secrets, logs) goes to a folder
# made for this run. A development PC can also be a site PC: a plain `pytest`
# must not open its database or read its deployment.json. Set before any app
# module is imported, and inherited by the processes that tests start.
_DATA = tempfile.mkdtemp(prefix="zirp-tests-")
atexit.register(shutil.rmtree, _DATA, ignore_errors=True)
for _name in ("PROGRAMDATA", "LOCALAPPDATA", "XDG_DATA_HOME"):
    os.environ[_name] = _DATA
os.environ.pop("SMARTPARK_DATABASE_URL", None)

# The latency trace is on by default in the product. Tests that check it build
# their own TraceWriter in a temporary folder; everything else must not write
# trace files into the developer's log folders.
os.environ.setdefault("SMARTPARK_LATENCY_TRACE", "0")
os.environ.setdefault("SMARTPARK_LOOP_BOARD_ENABLED", "false")  # never bind the live board port (UDP 8000)
# On by default in the product: tests that need it switch it on in a folder of their own, so that
# no test creates the kiosk certificate in this PC's real data folder.
os.environ.setdefault("SMARTPARK_KIOSK_TLS_PORT", "0")

# Never read this PC's installed settings (%ProgramData%\SmartParkEdge\config\
# zirp.env): on a site PC it sets things like SMARTPARK_ALPR_COUNTRY and the
# live database, and tests then behave differently from a clean checkout.
if not os.environ.get("SMARTPARK_ENV_FILE"):
    _empty_env = os.path.join(_DATA, "zirp.env")
    open(_empty_env, "w").close()
    os.environ["SMARTPARK_ENV_FILE"] = _empty_env


@pytest.fixture(autouse=True, scope="session")
def _this_runs_own_database():
    """The app's own database file has its tables before the first test.

    Some requests look into it; those tests passed only when an earlier test,
    or an earlier run in the same folder, had started the whole app.
    """
    from app.db import ensure_schema

    ensure_schema()


@pytest.fixture(autouse=True, scope="module")
def _not_set_up_yet():
    """Starting the app saves its deployment.json; the next module begins on a PC without one."""
    from app.deployment import config_path

    yield
    config_path().unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def _reset_lane_stays():
    """Repeated-capture stays live in memory per camera; never leak between tests."""
    from app.services import lane_stay

    lane_stay.reset()
    yield
    lane_stay.reset()


@pytest.fixture(autouse=True)
def _reset_login_throttle():
    """Sign-in failures in one test must not lock accounts in the next."""
    from app.services import login_throttle, step_up

    login_throttle.reset()
    step_up.reset()
    yield
    login_throttle.reset()
    step_up.reset()


@pytest.fixture(autouse=True)
def _reset_public_rate_limits():
    """Process-wide request budgets must not leak between tests."""
    from app.services import payment_prompt_guard
    from app.services.public_ingress import reset_rate_limiter

    reset_rate_limiter()
    payment_prompt_guard.reset()
    yield
    reset_rate_limiter()
    payment_prompt_guard.reset()


@pytest.fixture(autouse=True, scope="module")
def _collect_qt_garbage_on_main_thread(request):
    """Free Qt objects on the thread that created them, and in a safe order.

    Desktop tests leave PySide6 objects behind. Two things crashed the
    interpreter: Python's automatic collection starting on a TestClient worker
    thread (Shiboken then queues the deletion, and running that queue ended in
    a SIGSEGV), and collecting a page while its worker thread still ran. So no
    automatic collection during a module, and tests/qt_cleanup.py after it
    (per test tripled the suite's run time).
    """
    import gc
    import sys

    if "PySide6" in sys.modules:
        gc.disable()
    try:
        yield
        if "PySide6" in sys.modules:
            from tests import qt_cleanup

            stuck = qt_cleanup.release()
            if stuck:
                pytest.fail(f"{request.node.name} left desktop threads running: {', '.join(stuck)}")
    finally:
        gc.enable()


_LIVE_PORTS = {8760, 8765}      # the Site Service and the camera host, which can move barriers


@pytest.fixture(autouse=True)
def _never_the_live_services(monkeypatch):
    """No test connects to a Zirp that is really running on this PC.

    A development PC can also be a site PC. A test once sent a request to the
    real camera host on 127.0.0.1:8765; it was refused there, but a test must
    never depend on that. Covers plain sockets and Windows' asyncio.
    """
    import asyncio
    import socket

    def refuse(address):
        if isinstance(address, tuple) and len(address) >= 2 and address[1] in _LIVE_PORTS:
            raise ConnectionRefusedError(f"tests may not connect to a live Zirp service ({address[0]}:{address[1]})")

    class GuardedSocket(socket.socket):
        def connect(self, address):
            refuse(address)
            return super().connect(address)

        def connect_ex(self, address):
            refuse(address)
            return super().connect_ex(address)

    monkeypatch.setattr(socket, "socket", GuardedSocket)
    loops = [asyncio.selector_events.BaseSelectorEventLoop]
    if hasattr(asyncio, "proactor_events"):
        loops.append(asyncio.proactor_events.BaseProactorEventLoop)
    for loop in loops:
        original = loop.sock_connect

        async def sock_connect(self, sock, address, _original=original):
            refuse(address)
            return await _original(self, sock, address)

        monkeypatch.setattr(loop, "sock_connect", sock_connect)


@pytest.fixture(autouse=True)
def _no_windows_services_here(monkeypatch):
    """To every test, this PC has no Zirp service and no scheduled task.

    On a site PC the launcher tests found the real ones and went on to start
    them. ``sc.exe`` and ``schtasks.exe`` answer "not installed" instead; a
    test that needs a service replaces the function or ``subprocess.run``.
    """
    import subprocess

    class GuardedPopen(subprocess.Popen):
        def __init__(self, args, *more, **kwargs):
            program = args if isinstance(args, str) else (args[0] if args else "")
            name = os.path.basename(str(program).split(" ")[0]).lower()
            if name in {"sc", "sc.exe", "schtasks", "schtasks.exe"} and "showsid" not in args:   # showsid only calculates
                args = ["cmd.exe", "/d", "/c", "exit 1060"]
            super().__init__(args, *more, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)


@pytest.fixture(autouse=True)
def _secrets_never_touch_the_site():
    r"""Keep test credentials out of the real secret store.

    Without this, every Camera(password_secret=...) a test made wrote a DPAPI
    file into C:\ProgramData\SmartParkEdge\secrets on the site PC (about 150
    per full run; 4,700 files had piled up on SITE-PC01). Tests that need a
    specific store still install their own with set_secret_store().
    """
    from app.infrastructure.secrets import MemorySecretStore, set_secret_store

    set_secret_store(MemorySecretStore())
    yield
    set_secret_store(None)


@pytest.fixture(autouse=True)
def _fresh_read_counts(monkeypatch):
    """Every test starts with no car read yet, in memory, never the site's Redis."""
    from app.services import read_budget
    from app.services.shared_cache import SharedCache

    monkeypatch.setattr(read_budget, "cache", SharedCache(url=""))
    # Settings -> Recognition values: zirp.env defaults only, never the PC's
    # own database. tests/test_runtime_settings.py turns the reader back on.
    from app.services import runtime_settings

    monkeypatch.setattr(runtime_settings, "_read_stored", lambda: ({}, None))
    runtime_settings.invalidate()
    yield
    runtime_settings.invalidate()
