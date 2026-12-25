"""Shared desktop tasks and formatting; no camera lifecycle ownership."""
from __future__ import annotations

import logging

from PySide6.QtCore import QCoreApplication, QThread, Signal, Slot
from PySide6.QtGui import QGuiApplication
from app.branding import PRODUCT_NAME
from . import connection, states
from .api import api, friendly_error
from .presentation import prepare_page
from .site_format import money_label  # noqa: F401 - pages take it from here

log = logging.getLogger("smartpark.desktop")


def action_label(name: str, shortcut: str) -> str:
    return f"{name} ({shortcut})"


def available_screen():
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return None
    return screen.availableGeometry()


def fit_window_to_screen(window, preferred=(1120, 720), min_size=(720, 480)):
    prepare_page(window, window.windowTitle())
    avail = available_screen()
    if avail is None:
        window.resize(*preferred)
        return False
    margin = 24
    max_w = max(320, avail.width() - margin)
    max_h = max(240, avail.height() - margin)
    width = min(preferred[0], max_w)
    height = min(preferred[1], max_h)
    window.setMaximumSize(max_w, max_h)
    window.setMinimumSize(min(min_size[0], max_w), min(min_size[1], max_h))
    window.resize(width, height)
    window.move(avail.x() + (avail.width() - width) // 2, avail.y() + (avail.height() - height) // 2)
    return width >= max_w * 0.92 or height >= max_h * 0.92


def is_technician():
    return api.can("hardware.view")


def deployment_kind():
    profile = str((api.modules or {}).get("profile") or "")
    enabled = set((api.modules or {}).get("enabled") or [])
    if profile == "LPR_ONLY":
        return "lpr"
    if profile == "SECURITY":
        return "security"
    if profile == "ACCESS_CONTROL":
        return "access"
    if profile in {"PARKING_LITE", "PARKING_PRO", "ENTERPRISE"}:
        return "parking"
    if "parking.sessions" in enabled or "payments.core" in enabled:
        return "parking"
    if "security.watchlists" in enabled or "security.alerts" in enabled:
        return "security"
    if "access.gates" in enabled:
        return "access"
    if "recognition.alpr" in enabled:
        return "lpr"
    return "parking"


def source_label(source):
    text = str(source or "").lower()
    if not text or text == "—":
        return "—"
    if "operator" in text:
        return "Operator"
    if "hybrid" in text or "fusion" in text:
        return f"Camera + {PRODUCT_NAME}"
    if "fast" in text or "local" in text:
        return f"{PRODUCT_NAME} AI"
    if "native" in text or "camera" in text or "sdk" in text:
        return "Camera"
    return str(source) if is_technician() else "Recognition"


def method_label(method):
    text = str(method or "").lower()
    if not text:
        return "—"
    if "cash" in text:
        return "Cash"
    if "card" in text:
        return "Card"
    if "mobile" in text or "mpesa" in text or "m-pesa" in text or "wallet" in text:
        return "Mobile Money"
    return str(method) if is_technician() else "Other"


class Worker(QThread):
    """Run one blocking call (network, database, file) off the UI thread.

    ``failed`` carries a plain sentence: "Can't reach the Site Server…" when
    there was no answer, "The Site Server refused: …" when it said no.
    ``error`` is the original exception for callers that branch on it.
    """
    done=Signal(object)
    failed=Signal(str)
    def __init__(self, fn, *, auto_delete=True):
        super().__init__(); self.fn=fn; self.error=None
        # Callers connect lambdas holding the worker to its own signals; Qt
        # keeps those, so Python never frees a finished worker. Deleting the
        # Qt object drops them. A caller that waits on the worker after it
        # finishes passes auto_delete=False.
        if auto_delete:
            self.finished.connect(self._retire)
    @Slot()
    def _retire(self):
        """Delete this worker, after every ``finished`` callback is queued.

        ``finished`` is sent from the worker's thread. Connected straight to
        deleteLater, this thread could delete the worker while the signal was
        still going out, and callbacks connected later never ran (about 1 in
        800). A poll that clears its "busy" flag there then stopped for good:
        Live Gates lost its calibration lines until the next sign-in. Once
        the thread has ended, all callbacks are queued ahead of the deletion.
        """
        self.wait()
        self.deleteLater()
    def run(self):
        try: self.done.emit(self.fn())
        except Exception as e:
            self.error=e
            self.failed.emit(friendly_error(e))
        finally:
            forget_foreign_thread()


def worker_running(worker) -> bool:
    """True while ``worker`` is still running; False once it finished or was deleted.

    A Worker deletes itself when it finishes (see above). The "forget it on
    finish" lambda callers connect does not always run first: on SERVER01
    (5 Dec 2026) the next poll asked a deleted worker ``isRunning()`` and the
    desktop closed with "Internal C++ object (Worker) already deleted".
    """
    if worker is None:
        return False
    try:
        from shiboken6 import isValid

        return bool(isValid(worker) and worker.isRunning())
    except (RuntimeError, ImportError, AttributeError):
        return False


def wait_worker(worker, wait_ms: int) -> None:
    """Wait for ``worker`` to finish, if it still exists and runs."""
    if worker_running(worker):
        try:
            worker.wait(wait_ms)
        except RuntimeError:
            pass


def forget_foreign_thread():
    """Drop Python's record of this Qt thread before it exits.

    Python 3.11 registers a ``threading._DummyThread`` the first time a thread
    it did not start calls ``threading.current_thread()`` (every log line
    does) and never removes it. Each record owns a lock, which on Windows is
    a kernel semaphore. One new QThread per desktop request leaked about 16
    semaphores a second: 571,000 handles and 3.2 GB after 22 hours.
    """
    import threading

    ident = threading.get_ident()
    if isinstance(threading._active.get(ident), threading._DummyThread):
        with threading._active_limbo_lock:
            threading._active.pop(ident, None)


# Tests drive page methods without a running Qt event loop. With this set,
# run_task calls the work and its callbacks inline, in order.
TASKS_INLINE = False

_live_tasks: set = set()


def _set_busy(widgets, busy, busy_text):
    for widget in widgets:
        if widget is None:
            continue
        try:
            if busy:
                if not getattr(widget, "_busy", False):       # asked twice: keep the button's own words
                    widget._idle_text = widget.text() if hasattr(widget, "text") else None
                widget._busy = True
                widget.setEnabled(False)
                if busy_text and hasattr(widget, "setText"):
                    widget.setText(busy_text)
            else:
                widget._busy = False
                widget.setEnabled(True)
                idle = getattr(widget, "_idle_text", None)
                if idle is not None and hasattr(widget, "setText"):
                    widget.setText(idle)
        except RuntimeError:
            pass  # widget already deleted (page closed while working)


def show_status(owner, text, ms=8000):
    """Show a short result in the main window's status bar, if there is one."""
    # Settings and Camera calibration keep the main window in ``self.window``,
    # which hides QWidget.window(). Calling it raised "'MainWindow' object is
    # not callable" after every save there and closed the desktop app, so
    # the setting was saved but the app crashed before it could say so.
    window = getattr(owner, "window", None)
    try:
        if callable(window) and not hasattr(window, "statusBar"):
            window = window()
    except RuntimeError:
        return
    bar = getattr(window, "statusBar", None)
    if callable(bar):
        try:
            bar().showMessage(str(text), ms)
        except RuntimeError:
            pass


def ask_password(owner, message):
    """The password typed again, or None when the person cancels."""
    from PySide6.QtWidgets import QInputDialog, QLineEdit, QWidget

    parent = owner if isinstance(owner, QWidget) else None
    text, ok = QInputDialog.getText(parent, "Confirm it is you", message, QLineEdit.EchoMode.Password)
    return text if ok and text else None


def run_task(owner, fn, on_done=None, *, buttons=(), busy_text="Working…", title="",
             on_error=None, status=None):
    """Do ``fn`` off the UI thread with visible feedback.

    While it runs the given buttons are disabled and show ``busy_text`` and
    the status bar says ``status``; afterwards the buttons come back,
    ``on_done(result)`` runs on the UI thread, and any failure is shown in
    plain words in the window itself (``on_error(message, exc)`` overrides that).

    When the server wants the password again (a protected change), it is asked
    for here and ``fn`` runs once more; the server did nothing the first time.
    """
    buttons = tuple(b for b in (buttons if isinstance(buttons, (list, tuple)) else (buttons,)) if b is not None)

    def finish_ok(result):
        _set_busy(buttons, False, None)
        if on_done is not None:
            on_done(result)

    def finish_error(message, exc):
        _set_busy(buttons, False, None)
        client = getattr(exc, "client", None)
        if client is not None and getattr(exc, "code", "") in {"reauth_required", "wrong_password"}:
            password = ask_password(owner, message)
            if password is not None:
                start(lambda: (client.confirm_password(password), fn())[1])
                return
            message = "Nothing was changed: the password was not confirmed."
        if on_error is not None:
            on_error(message, exc)
            return
        watch = connection.current()
        if getattr(exc, "status_code", None) == 401 and watch is not None and watch.ended:
            return                  # the window is already asking for the sign-in
        states.problem(owner, title or PRODUCT_NAME, message, exc)

    def start(work):
        if buttons or status:
            states.forget(owner)
        _set_busy(buttons, True, busy_text)
        if TASKS_INLINE:
            try:
                result = work()
            except Exception as exc:
                finish_error(friendly_error(exc), exc)
                return None
            finish_ok(result)
            return None
        if status:
            show_status(owner, status)
        worker = Worker(work)
        worker.done.connect(finish_ok)
        worker.failed.connect(lambda message, w=worker: finish_error(message, getattr(w, "error", None)))
        _live_tasks.add(worker)
        worker.finished.connect(lambda w=worker: _live_tasks.discard(w))
        worker.start()
        return worker

    return start(fn)


_retired_threads = set()
_shutdown_connected = False


def _finish_retired_threads():
    for thread in list(_retired_threads):
        thread.stop()
        thread.wait(14000)
        if not thread.isRunning():
            _retired_threads.discard(thread)


def _stop_thread(thread, wait_ms=0):
    """Retain stopping readers until they exit, without freezing or terminating Qt."""
    global _shutdown_connected
    if thread is None:
        return
    try:
        thread.stop()
    except Exception:
        log.warning("A video reader did not take the request to stop; it is left to end by itself.", exc_info=True)
    if thread.isRunning() and not thread.wait(wait_ms):
        _retired_threads.add(thread)
        thread.finished.connect(lambda: _retired_threads.discard(thread))
        application = QCoreApplication.instance()
        if application is not None and not _shutdown_connected:
            application.aboutToQuit.connect(_finish_retired_threads)
            _shutdown_connected = True
        if not thread.isRunning():
            _retired_threads.discard(thread)
