"""A poll must not ask a deleted Worker whether it is running.

SERVER01, 5 Dec 2026: Workers delete themselves when they finish. The next
kiosk-help poll called isRunning() on one that was already deleted and the
operator desktop closed with "Internal C++ object (Worker) already deleted".
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")


def test_a_deleted_worker_is_not_running_and_waiting_on_it_is_safe():
    import shiboken6

    from app.desktop.common import Worker, wait_worker, worker_running

    worker = Worker(lambda: None)
    assert worker_running(worker) is False            # never started
    shiboken6.delete(worker)
    assert worker_running(worker) is False            # deleted: no RuntimeError
    wait_worker(worker, 10)
    assert worker_running(None) is False
