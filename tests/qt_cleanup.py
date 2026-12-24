"""Free the Qt objects a test module leaves behind, in an order that cannot crash.

A bare ``gc.collect()`` destroyed them in any order and whatever they were
doing. A page whose worker thread still runs then takes the whole interpreter
down (Windows: exit code 0xC0000409, Linux: SIGSEGV or SIGABRT), sometimes
only when Python exits. So: end the threads, let Qt delete each window with
its children, and only then collect what is left in Python.
"""

from __future__ import annotations

import gc
import sys
import threading
import time

_kept: list = []            # threads that would not end: destroying one of these is the crash


def release(wait_seconds: float = 30.0) -> list[str]:
    """Clean up on the main thread; returns the names of threads that would not end."""
    if "PySide6.QtCore" not in sys.modules or threading.current_thread() is not threading.main_thread():
        return []
    from PySide6.QtCore import QCoreApplication, QEvent, QThread

    app = QCoreApplication.instance()
    if app is None:
        gc.collect()
        return []
    stuck = _end_threads(QThread, wait_seconds)
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is not None and isinstance(app, widgets.QApplication):
        for window in widgets.QApplication.topLevelWidgets():
            window.deleteLater()
        window = None                               # or this name keeps the last one alive
    # Only the deletions: running every waiting event would fire the pages' timers and start new work.
    for _ in range(5):                              # a page held by its worker's callbacks takes a few rounds
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        if not gc.collect():
            break
    return stuck


def _end_threads(QThread, wait_seconds: float) -> list[str]:
    from shiboken6 import isValid

    # type(), not isinstance(): asking a mock or a lazy proxy for its class can run its code.
    # Only the app's own kinds of thread; a plain QThread is Qt's view of a thread it did not start.
    threads = [item for item in gc.get_objects()
               if type(item) is not QThread and issubclass(type(item), QThread) and isValid(item)]
    running = [item for item in threads if item.isRunning()]
    for thread in running:
        stop = getattr(thread, "stop", None)        # the live view's streams
        if callable(stop):
            stop()
        thread.requestInterruption()
        thread.quit()
    until = time.monotonic() + wait_seconds
    stuck = []
    for thread in running:
        if isValid(thread) and not thread.wait(max(1, int((until - time.monotonic()) * 1000))):
            _kept.append(thread)
            stuck.append(f"{type(thread).__name__} {getattr(thread, 'fn', '')}".strip())
    for thread in threads:
        if isValid(thread) and not thread.isRunning():
            thread.deleteLater()                    # its signals hold the page's callbacks, and so the page
    return stuck
