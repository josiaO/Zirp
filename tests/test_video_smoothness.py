"""Live video keeps moving while cars are detected (SERVER01, 7 Dec 2026).

The Site Service received 3-4 frames a second instead of 10 because its event
loop froze for up to 1.2 s, and gate 1's picture stalled for up to 0.9 s when
cars arrived. None of these fixes change what detection or recognition do.
"""
from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "tools" / "hvx_sdk_host", ROOT / "tests" / "fakes"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import fake_hvx_sdk  # noqa: E402,F401
import hvx_host  # noqa: E402

from app import recognition_worker  # noqa: E402
from app.services import loop_monitor  # noqa: E402


def test_a_fresh_ownership_answer_is_worked_out_off_the_event_loop():
    loop_thread = []
    asked_on = []

    def owns(camera_id):
        asked_on.append(threading.get_ident())
        return camera_id == 5

    async def ask():
        loop_thread.append(threading.get_ident())
        return await recognition_worker.worker_owns_software_reads_async(5)

    with patch.object(recognition_worker, "_owns_cache", {}), \
         patch.object(recognition_worker, "worker_owns_software_reads", owns):
        assert asyncio.run(ask()) is True
    assert asked_on and asked_on[0] != loop_thread[0]


def test_a_cached_ownership_answer_never_leaves_the_loop():
    def owns(camera_id):
        raise AssertionError("the one-second cache should have answered")

    cache = {7: (time.monotonic(), True)}
    with patch.object(recognition_worker, "_owns_cache", cache), \
         patch.object(recognition_worker, "worker_owns_software_reads", owns):
        assert asyncio.run(recognition_worker.worker_owns_software_reads_async(7)) is True


def test_an_ownership_failure_still_reaches_the_caller():
    # The synchronous check raised to the camera watch, which skipped the
    # tick. Turning a failure into "not owned" would start a second reader.
    def owns(camera_id):
        raise RuntimeError("database unreachable")

    with patch.object(recognition_worker, "_owns_cache", {}), \
         patch.object(recognition_worker, "worker_owns_software_reads", owns):
        with pytest.raises(RuntimeError):
            asyncio.run(recognition_worker.worker_owns_software_reads_async(9))


def test_ownership_answers_are_the_same_both_ways():
    with patch.object(recognition_worker, "_owns_cache", {}), \
         patch.object(recognition_worker, "worker_owns_software_reads", lambda camera_id: camera_id % 2 == 0):
        assert [asyncio.run(recognition_worker.worker_owns_software_reads_async(i)) for i in (1, 2)] == [False, True]


def test_the_stall_report_names_installed_app_code():
    # The installer compiles modules with relative names such as this one.
    namespace: dict = {}
    exec(compile("import sys\ndef here():\n    return sys._getframe()\n", "app/services/lane_timing.py", "exec"), namespace)
    named = loop_monitor._app_frames(namespace["here"]())
    assert named.startswith("lane_timing.py:3 here")
    exec(compile("import sys\ndef there():\n    return sys._getframe()\n", "site-packages/sqlalchemy/orm.py", "exec"), namespace)
    # A library frame is skipped; the walk goes on to the caller (this test).
    assert loop_monitor._app_frames(namespace["there"]()).startswith("test_video_smoothness.py:")


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows priority classes")
def test_the_camera_host_runs_one_step_above_normal(monkeypatch):
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    me = kernel32.GetCurrentProcess()
    before = kernel32.GetPriorityClass(me)
    try:
        monkeypatch.delenv("SMARTPARK_HVX_PRIORITY", raising=False)
        assert hvx_host.raise_host_priority() == "above_normal"
        assert kernel32.GetPriorityClass(me) == 0x8000
        monkeypatch.setenv("SMARTPARK_HVX_PRIORITY", "normal")
        assert hvx_host.raise_host_priority() == "normal"
        assert kernel32.GetPriorityClass(me) == 0x0020
        monkeypatch.setenv("SMARTPARK_HVX_PRIORITY", "high")   # never more than one step up
        assert hvx_host.raise_host_priority() == "unchanged"
        assert kernel32.GetPriorityClass(me) == 0x0020
    finally:
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetPriorityClass(me, before)
