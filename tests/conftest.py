"""Shared test setup."""

import os

import pytest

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
    import tempfile

    _empty_env = os.path.join(tempfile.mkdtemp(prefix="zirp-tests-"), "zirp.env")
    open(_empty_env, "w").close()
    os.environ["SMARTPARK_ENV_FILE"] = _empty_env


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
def _collect_qt_garbage_on_main_thread():
    """Free Qt wrappers on the thread that created them.

    Desktop tests leave PySide6 objects behind. If Python's cyclic GC happens
    to run on a TestClient worker thread, Shiboken queues their deletion for
    the main thread, and running that queue later crashed the interpreter
    (SIGSEGV in BindingManager::runDeletionInMainThread, seen intermittently
    in test_simulation). Collecting on the main thread after each module
    keeps Qt garbage from reaching a later module's worker threads (per test
    tripled the suite's run time).
    """
    yield
    import sys

    if "PySide6" in sys.modules:
        import gc

        gc.collect()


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
