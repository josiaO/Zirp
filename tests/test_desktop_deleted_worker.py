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


def test_every_finished_callback_runs_before_the_worker_is_deleted():
    """The delete used to overtake callbacks still being sent from the thread.

    A direct callback that takes a moment holds the signal half-way, which is
    where the race was; the callback connected after it was then lost.
    """
    import os
    import time

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from app.desktop.common import Worker

    app = QApplication.instance() or QApplication([])
    ran = []
    worker = Worker(lambda: None)
    worker.finished.connect(lambda: time.sleep(0.2), Qt.ConnectionType.DirectConnection)
    worker.finished.connect(lambda: ran.append("busy flag cleared"))
    worker.start()
    deadline = time.monotonic() + 3
    while isValid(worker) and time.monotonic() < deadline:
        app.processEvents()
    app.processEvents()
    assert ran == ["busy flag cleared"]
    assert not isValid(worker)                       # still deleted, no leak
