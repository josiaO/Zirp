"""The clean-up after each desktop test module must not be able to crash the test run."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import PySide6.QtCore  # noqa: F401  (as every desktop test module does, before its first test)

ROOT = Path(__file__).resolve().parents[1]


def _run(body: str) -> subprocess.CompletedProcess:
    """In a process of its own: what is tested here ends the interpreter when it goes wrong."""
    code = "import sys, time, threading, gc\nsys.path.insert(0, %r)\n" % str(ROOT) + textwrap.dedent("""
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
        from app.desktop.common import Worker
        from tests import qt_cleanup
        app = QApplication([])

        class Page(QWidget):
            def __init__(self, seconds=0.0):
                super().__init__()
                self.me = self                      # pages hold themselves through their lambdas
                self.label = QLabel("x", self)
                QVBoxLayout(self).addWidget(self.label)
                if seconds:
                    self.worker = Worker(lambda: time.sleep(seconds))
                    self.worker.finished.connect(lambda: self.update())
                    self.worker.start()
    """) + textwrap.dedent(body)
    return subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                          capture_output=True, text=True, timeout=120)


def test_a_page_with_a_running_worker_is_freed_without_a_crash():
    out = _run("""
        for _ in range(3):
            Page(0.5)
        assert qt_cleanup.release() == []
        assert not app.topLevelWidgets()
        assert not [o for o in gc.get_objects() if type(o) is Page]
    """)
    assert out.returncode == 0, (out.returncode, out.stderr[-1500:])


def test_cleaning_up_does_not_run_the_pages_timers():
    out = _run("""
        fired = []
        page = Page()
        timer = QTimer(page); timer.timeout.connect(lambda: fired.append(1)); timer.start(0)
        time.sleep(0.05)
        qt_cleanup.release()
        assert not fired
    """)
    assert out.returncode == 0, (out.returncode, out.stderr[-1500:])


def test_a_thread_that_does_not_end_is_named_and_kept():
    out = _run("""
        page = Page(1.5)
        names = qt_cleanup.release(wait_seconds=0.1)
        assert len(names) == 1 and names[0].startswith("Worker"), names
        del page
        gc.collect()                                # would end the interpreter if the thread were not kept
        assert qt_cleanup.release() == []
    """)
    assert out.returncode == 0, (out.returncode, out.stderr[-1500:])


def test_no_automatic_collection_while_a_module_runs():
    """It could start on a request's worker thread and free a window there."""
    import gc

    assert "PySide6" in sys.modules and not gc.isenabled()
