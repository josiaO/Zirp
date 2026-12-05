"""The desktop must hold steady over days of polling, not only over a demo.

Field report (2 Dec 2026): after 22 hours the operator desktop held 3.2 GB
and 571,000 Windows handles, almost all semaphores, and the Overview still
showed the previous night's last plate.
"""
from __future__ import annotations

import gc
import os
import threading
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop import common, main  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _run_until(predicate, timeout_ms=5000):
    loop = QEventLoop()
    timer = QTimer(); timer.setInterval(10)
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    QTimer.singleShot(timeout_ms, loop.quit)
    timer.start(); loop.exec(); timer.stop()


def _drain():
    for _ in range(5):
        QCoreApplication.sendPostedEvents(None, 0)  # runs deleteLater
        _APP.processEvents()
        gc.collect()


def test_finished_workers_are_freed_with_their_thread_records():
    def log_a_line():
        # Logging calls threading.current_thread(), which registered a
        # _DummyThread for every Qt thread and never removed it.
        threading.current_thread()
        return 1

    before = sum(isinstance(t, threading._DummyThread) for t in threading._active.values())
    alive = weakref.WeakSet()
    kept = []
    for _ in range(20):
        worker = common.Worker(log_a_line)
        # The pattern every page uses: a lambda holding the worker on its own signal.
        kept.append(worker)
        worker.finished.connect(lambda w=worker: kept.remove(w) if w in kept else None)
        alive.add(worker)
        worker.start()
        del worker
        _run_until(lambda: not kept)
    _drain()

    assert len(alive) == 0
    after = sum(isinstance(t, threading._DummyThread) for t in threading._active.values())
    assert after <= before


def test_a_waited_worker_can_opt_out_of_deleting_itself():
    worker = common.Worker(lambda: 1, auto_delete=False)
    worker.start()
    worker.wait(2000)
    _drain()
    assert worker.isFinished()  # still a live Qt object


class _Api:
    modules = {"profile": "PARKING_PRO", "enabled": [], "onboarding_completed": True}

    def __init__(self):
        self.requests = []

    def can(self, permission):
        return True

    def get(self, path, **kwargs):
        self.requests.append(path)
        return {"entries_today": len(self.requests), "lanes": []}

    def runtime_client(self):
        return self


def test_overview_reloads_on_its_own_and_when_shown(monkeypatch):
    api = _Api()
    for module in (main, common):
        monkeypatch.setattr(module, "api", api)
    monkeypatch.setattr(main, "DASHBOARD_REFRESH_MS", 50)
    page = main.Dashboard()
    page.show()
    _run_until(lambda: api.requests.count("/dashboard") >= 3, timeout_ms=5000)
    assert api.requests.count("/dashboard") >= 3
    # Backup status is not fetched on every 15-second refresh.
    assert api.requests.count("/backup") <= 1
    page.close()


def test_overview_does_not_poll_while_hidden(monkeypatch):
    api = _Api()
    for module in (main, common):
        monkeypatch.setattr(module, "api", api)
    monkeypatch.setattr(main, "DASHBOARD_REFRESH_MS", 30)
    page = main.Dashboard()
    _run_until(lambda: False, timeout_ms=300)
    assert api.requests.count("/dashboard") <= 1  # only the first load
    page.close()
