"""What a page, list or panel says about itself, once for the whole desktop.

A panel is in exactly one state: loading, refreshing, ready, empty, nothing
matches, not set up, error, old, not allowed. ``StatePanel`` holds a page's
content and shows the state in its place, or above it when there is still good
data to look at. ``say`` and ``problem`` replace pop-ups for results and errors.
"""

from __future__ import annotations

import re
import time
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QDialog, QFormLayout, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSizePolicy, QStackedWidget, QTableWidget, QToolButton, QVBoxLayout, QWidget,
)

from . import connection
from .api import ApiError, SiteServerUnreachable, api, friendly_error
from .i18n import tr
from .theme import state_colour

LOADING, REFRESHING, READY, EMPTY, NO_MATCH, SETUP, ERROR, OLD, NOT_ALLOWED = (
    "loading", "refreshing", "ready", "empty", "no_match", "setup", "error", "old", "not_allowed")

# ---- words that are safe on a screen ---------------------------------------

_SECRETS = (
    (re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@"), r"\1"),                                    # rtsp://user:password@camera
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+"), r"\1 …"),
    (re.compile(r"(?i)([\"']?\b[\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key|credential)[\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"), r"\1…"),
)


def safe_text(text, limit: int = 600) -> str:
    """No passwords, no keys and no program listing, whatever a failure carried with it."""
    text = str(text or "")
    if "Traceback (most recent call last)" in text:
        text = text.split("Traceback (most recent call last)")[0].strip()
    for pattern, instead in _SECRETS:
        text = pattern.sub(instead, text)
    return text.strip()[:limit]


def explain(exc) -> str:
    """One sentence for the person at the screen."""
    if isinstance(exc, str):
        return safe_text(exc)
    if isinstance(exc, (KeyError, TypeError, AttributeError, IndexError, ValueError)) and not isinstance(exc, ApiError):
        return "The answer from the Site Server could not be read. This app and the Site Server may be different versions."
    return safe_text(friendly_error(exc))


def support_text(exc, what: str = "") -> str:
    """For "Show details" and "Copy for support": enough to find the cause, nothing secret."""
    lines = [f"{what}".strip(), explain(exc)]
    if isinstance(exc, SiteServerUnreachable):
        lines.append("No answer in time" if exc.timed_out else "No connection")
    elif isinstance(exc, ApiError):
        lines.append(f"HTTP {exc.status_code}" + (f", {exc.code}" if exc.code else ""))
    elif isinstance(exc, BaseException):
        lines.append(type(exc).__name__)
    lines.append(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z}")
    return "\n".join(line for line in lines if line)


# ---- small parts --------------------------------------------------------------

class FreshnessLabel(QLabel):
    """"Updated 14:03:22", then "Data is 3 min old" in amber and later in red."""

    def __init__(self, amber: float = 60, red: float = 300, *, now=time.monotonic):
        super().__init__("")
        self.setObjectName("muted")
        self.amber, self.red, self._now = amber, red, now
        self._at = None
        self._clock = ""
        self.level = ""
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.tick)

    def updated(self) -> None:
        self._at = self._now()
        self._clock = datetime.now().strftime("%H:%M:%S")
        self._timer.start()
        self.tick()

    def age(self) -> float | None:
        return None if self._at is None else self._now() - self._at

    def tick(self) -> None:
        age = self.age()
        if age is None:
            return
        level = "bad" if age >= self.red else "warning" if age >= self.amber else ""
        if level != self.level:
            self.level = level
            self.setStyleSheet(f"color:{state_colour(level)};font-weight:700" if level else "")
        self.setText(f"Updated {self._clock}" if not level else f"Data is {age_words(age)} old")


def age_words(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return tr("{} s").format(seconds)
    if seconds < 5400:
        return tr("{} min").format(round(seconds / 60))
    if seconds < 129600:
        return tr("{} h").format(round(seconds / 3600))
    return tr("{} days").format(round(seconds / 86400))


class ErrorBox(QFrame):
    """What went wrong, what to do next, and the details for support. Never blocks the window."""

    COLOURS = {"error": "bad", "warning": "warning", "ok": "good"}

    def __init__(self, parent=None, *, closable: bool = False):
        super().__init__(parent)
        self.setObjectName("noticeBox")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.level, self._retry, self._support = "", None, ""
        body = QVBoxLayout(self)
        body.setContentsMargins(12, 8, 8, 8)
        body.setSpacing(4)
        row = QHBoxLayout()
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.text, 1)
        self.retry_btn = QPushButton("Try again")
        self.retry_btn.clicked.connect(self._try)
        self.details_btn = QPushButton("Show details")
        self.details_btn.setObjectName("secondary")
        self.details_btn.setCheckable(True)
        self.details_btn.toggled.connect(self._details)
        self.copy_btn = QPushButton("Copy for support")
        self.copy_btn.setObjectName("secondary")
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self._support))
        self.close_btn = QToolButton()
        self.close_btn.setText("×")
        self.close_btn.setAccessibleName("Close this message")
        self.close_btn.clicked.connect(self.clear)
        for button in (self.retry_btn, self.details_btn, self.copy_btn, self.close_btn):
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        self.close_btn.setVisible(closable)
        self._closable = closable
        body.addLayout(row)
        self.details = QLabel("")
        self.details.setObjectName("muted")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.details)
        self._fade = QTimer(self)
        self._fade.setSingleShot(True)
        self._fade.timeout.connect(self.clear)
        self.clear()

    def show_message(self, text: str, level: str = "error", *, exc=None, retry=None, title: str = "", seconds: float = 0) -> None:
        text = safe_text(text)
        self.level, self._retry = level, retry
        self._support = support_text(exc, title) if exc is not None else ""
        colour = state_colour(self.COLOURS[level])
        self.setStyleSheet(f"#noticeBox{{border:1px solid {colour};border-left:5px solid {colour};border-radius:6px}}")
        shown = tr(text)
        self.text.setText(f"{tr(title)}: {shown}" if title and not shown.startswith(tr(title)) else shown)
        self.setAccessibleName(self.text.text())
        self.retry_btn.setVisible(retry is not None)
        self.details_btn.setChecked(False)
        self.details_btn.setVisible(bool(self._support))
        self.copy_btn.setVisible(False)
        self.details.setText(self._support)
        self.details.setVisible(False)
        self._fade.stop()
        if seconds:
            self._fade.start(int(seconds * 1000))
        self.show()

    def clear(self) -> None:
        self._fade.stop()
        self.level = ""
        self.text.setText("")
        self.hide()

    def _details(self, on: bool) -> None:
        self.details.setVisible(on)
        self.copy_btn.setVisible(on)
        self.details_btn.setText("Hide details" if on else "Show details")

    def _try(self) -> None:
        if self._retry is not None:
            self._retry()


class ConnectionBanner(QFrame):
    """The one line over the whole window about the Site Server and this sign-in."""

    def __init__(self, on_sign_in):
        super().__init__()
        self.setObjectName("linkBanner")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 6, 8, 6)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setAccessibleName("Server link status")
        row.addWidget(self.label, 1)
        self.sign_in_btn = QPushButton("Sign in")
        self.sign_in_btn.clicked.connect(on_sign_in)
        self.sign_in_btn.hide()
        row.addWidget(self.sign_in_btn)
        self.hide()

    def setText(self, text) -> None:  # noqa: N802 - used like a label
        self.label.setText(text)

    def text(self) -> str:
        return self.label.text()


# ---- results and errors without a pop-up ---------------------------------------

def _notice_place(owner) -> ErrorBox | None:
    """The message line of the owner's window: made once, at the top."""
    if not isinstance(owner, QWidget):
        return None
    window = QWidget.window(owner)              # a page may keep the main window under the same name
    box = getattr(window, "notice_box", None)
    if box is not None:
        return box
    layout = QWidget.layout(window)
    if not isinstance(layout, (QBoxLayout, QFormLayout)):
        return None
    box = ErrorBox(window, closable=True)
    if isinstance(layout, QFormLayout):
        layout.insertRow(0, box)
    else:
        layout.insertWidget(0, box)
    window.notice_box = box
    return box


def say(owner, title: str, text: str) -> None:
    """A result, or what to do first. Goes away by itself."""
    _notify(owner, title, text, "ok", seconds=max(6, len(str(text)) / 12))


def problem(owner, title: str, text: str, exc=None) -> None:
    """Something did not work. Stays until it is closed or something else happens."""
    _notify(owner, title, text, "error", exc=exc)


def hint(owner, title: str, text: str) -> None:
    """What to do first ("Select a gate first."). Goes away by itself."""
    _notify(owner, title, text, "warning", seconds=max(6, len(str(text)) / 12))


def warn(owner, title: str, text: str) -> None:
    """Something the person must read before going on. Stays until it is closed."""
    _notify(owner, title, text, "warning")


def forget(owner) -> None:
    """A new step begins: what was said about the last one goes."""
    if isinstance(owner, QWidget):
        box = getattr(QWidget.window(owner), "notice_box", None)
        if box is not None:
            box.clear()


def _notify(owner, title, text, level, **how) -> None:
    box = _notice_place(owner)
    if box is not None:
        box.show_message(text, level, title=title, **how)
        return
    # No window to write in (a start-up question, for instance): a message is never lost.
    show = QMessageBox.information if level == "ok" else QMessageBox.warning
    show(owner if isinstance(owner, QWidget) else None, tr(title), tr(safe_text(text)))


def confirm(owner, title: str, text: str, *, enter_is_yes: bool = False) -> bool:
    """A real question before something that cannot be taken back. Enter and Esc both mean No,
    unless it is the everyday step a cashier does hundreds of times (``enter_is_yes``)."""
    buttons = QMessageBox.StandardButton
    return QMessageBox.question(owner if isinstance(owner, QWidget) else None, tr(title), tr(text),
                                buttons.Yes | buttons.No, buttons.Yes if enter_is_yes else buttons.No) == buttons.Yes


def report(owner, title: str, text: str) -> QDialog:
    """A longer answer the person asked for (a camera search, a test), beside the window, not over it."""
    box = QDialog(owner if isinstance(owner, QWidget) else None)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.setWindowTitle(tr(title))
    box.setMinimumSize(460, 260)
    body = QVBoxLayout(box)
    words = QPlainTextEdit(tr(safe_text(text, limit=4000)))
    words.setReadOnly(True)
    body.addWidget(words)
    close = QPushButton("Close")
    close.clicked.connect(box.close)
    body.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
    box.show()
    return box


# ---- a page's content and its state -----------------------------------------------

class StatePanel(QWidget):
    """Holds ``content`` and says what state it is in."""

    def __init__(self, content: QWidget, *, what: str = "", freshness: FreshnessLabel | None = None, loading: str = "Loading…",
                 form: bool = False):
        """``form``: something is typed here. It never turns old by itself and is never read again over what was typed."""
        super().__init__()
        self.form, self._again = form, None
        self.what, self.loading_text, self.content = what, loading, content
        self.state, self.has_data = "", False
        self.freshness = freshness
        self._dim = None
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self.error = ErrorBox()
        body.addWidget(self.error)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.stack.addWidget(content)
        self.notice = QWidget()
        place = QVBoxLayout(self.notice)
        place.addSpacing(80)            # not in the middle: a long page's middle is below the window
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedSize(180, 6)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action = QPushButton("")
        self._on_action = None
        self.action.clicked.connect(lambda: self._on_action and self._on_action())
        place.addWidget(self.busy, 0, Qt.AlignmentFlag.AlignHCenter)
        place.addWidget(self.message)
        place.addWidget(self.action, 0, Qt.AlignmentFlag.AlignHCenter)
        place.addStretch(1)
        self.stack.addWidget(self.notice)
        watch = connection.current()
        if watch is not None:
            watch.changed.connect(self._line_changed)

    # ---- one read, with every state around it ----
    def read(self, owner, work, done, again, **more) -> None:
        """``done(result)`` fills the content; it may choose a state itself (nothing there, not set up). ``again`` is the retry."""
        from . import common

        self._again = again
        self.show_loading()

        def arrived(result):
            before = self.state
            done(result)
            if self.state == before:
                self.show_ready()

        more.setdefault("busy_text", "Loading…")
        common.run_task(owner, work, arrived, on_error=lambda message, exc: self.show_error(exc or message, again), **more)

    def show_rows(self, rows, empty: str, action: tuple | None = None, *, clear=None) -> None:
        """A list: its rows, or why there are none."""
        if rows:
            self.show_ready()
        elif clear is not None:
            self.show_no_match(clear)
        else:
            self.show_empty(empty, action)

    # ---- the states ----
    def show_loading(self) -> None:
        """First time: a progress line. Later: the old content stays."""
        if self.has_data:
            self._set(REFRESHING)
            if self.freshness is not None:
                self.freshness.setText("Updating…")
            return
        self.error.clear()
        self._say(LOADING, self.loading_text, busy=True)

    def show_ready(self) -> None:
        self.has_data = True
        self.error.clear()
        self._fresh()
        self.stack.setCurrentWidget(self.content)
        self._set(READY)

    def show_empty(self, message: str, action: tuple | None = None) -> None:
        """Nothing there yet: why, and one thing to do about it."""
        self._nothing(EMPTY, message, action)

    def show_no_match(self, clear=None) -> None:
        self._nothing(NO_MATCH, "Nothing matches these filters.", ("Clear filters", clear) if clear else None)

    def show_setup(self, message: str, action: tuple | None = None) -> None:
        self._nothing(SETUP, message, action)

    def show_error(self, exc, retry=None) -> None:
        if getattr(exc, "status_code", None) == 403:
            self.show_not_allowed(getattr(exc, "detail", ""))
            return
        self.error.show_message(explain(exc), "error", title=self.what, exc=exc, retry=retry)
        if self.has_data:
            if self.freshness is not None:
                self.freshness.tick()
        else:
            self.stack.hide()
        self._set(ERROR)

    def show_not_allowed(self, reason: str = "") -> None:
        self.error.clear()
        self.has_data = False
        self._say(NOT_ALLOWED, "Your account may not see this. Ask an administrator if you need it."
                  + (f"\n{safe_text(reason)}" if reason and "permission" not in reason.lower() else ""))

    def finished_loading(self) -> None:
        """The read was dropped (another list was chosen): never leave "Updating…" standing."""
        if self.state == REFRESHING:
            self._set(READY)
            if self.freshness is not None:
                self.freshness.tick()

    # ---- inside ----
    def _fresh(self) -> None:
        if self.freshness is not None:
            self.freshness.updated()

    def _nothing(self, state: str, message: str, action) -> None:
        self.error.clear()
        self.has_data = True            # "nothing" is an answer: the next read is a refresh
        self._fresh()
        self._say(state, message, action=action)

    def _say(self, state: str, message: str, *, action=None, busy=False) -> None:
        self.busy.setVisible(busy)
        self.message.setText(message)
        self._on_action = action[1] if action else None
        self.action.setVisible(bool(action))
        if action:
            self.action.setText(action[0])
        self.stack.setCurrentWidget(self.notice)
        self._set(state)

    def _set(self, state: str) -> None:
        self.state = state
        self.stack.setVisible(state != ERROR or self.has_data)
        self._grey(state in (ERROR, OLD) and self.stack.currentWidget() is self.content)

    def _grey(self, on: bool) -> None:
        """Last good data after a failure: still readable, plainly not current."""
        tables = [self.content] if isinstance(self.content, QTableWidget) else self.content.findChildren(QTableWidget)
        for place in [table.viewport() for table in tables] or [self.content]:
            if on and place.graphicsEffect() is None:
                effect = QGraphicsOpacityEffect(place)
                effect.setOpacity(0.5)
                effect.setProperty("oldData", True)
                place.setGraphicsEffect(effect)
            elif not on and place.graphicsEffect() is not None and place.graphicsEffect().property("oldData"):
                place.setGraphicsEffect(None)

    def _line_changed(self, state: str) -> None:
        if state == connection.CONNECTED:
            if self._again is not None and self.state in (OLD, ERROR):
                QTimer.singleShot(0, self._line_back)       # after the window has read its open page again
            return
        # The window's banner says why; the page only stops looking current.
        if self.form:
            return
        if state != connection.CONNECTED and self.has_data and self.state in (READY, REFRESHING):
            self._set(OLD)
            if self.freshness is not None:
                self.freshness.tick()


    def _line_back(self) -> None:
        if self.state in (OLD, ERROR) and self.isVisible() and not (self.form and self.has_data):
            self._again()


def framed(owner: QWidget, what: str, **more) -> QVBoxLayout:
    """The layout for *owner*'s content, inside a panel (``owner.panel``) that says its state. A form, unless told otherwise."""
    more.setdefault("form", True)
    owner.panel = StatePanel(QWidget(), what=what, **more)
    outer = QVBoxLayout(owner)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addWidget(owner.panel)
    return QVBoxLayout(owner.panel.content)


def ask_and_save(owner, dialog: QDialog, send, done, **more) -> None:
    """Save what a dialog asks for. Refused or not answered: the dialog comes back with the reason and everything that was typed."""
    from . import common

    if not dialog.exec():
        return
    payload = dialog.payload()

    def failed(message, exc):
        if not hasattr(dialog, "refusal"):
            dialog.refusal = ErrorBox(dialog)
            place = dialog.layout()
            place.insertRow(0, dialog.refusal) if isinstance(place, QFormLayout) else place.insertWidget(0, dialog.refusal)
        if isinstance(exc, SiteServerUnreachable) and exc.timed_out:
            message = "Not known if it was saved: no answer in time. Look at the list before you save it a second time."
        dialog.refusal.show_message(message, exc=exc)
        ask_and_save(owner, dialog, send, done, **more)

    more.setdefault("busy_text", "Saving…")
    common.run_task(owner, lambda: send(payload), done, on_error=failed, **more)


# ---- what an account may do --------------------------------------------------------

def may(widget: QWidget, *permissions: str, hide: bool = False, client=None) -> bool:
    """Decide before the click: hidden, or greyed with the reason on hover."""
    allowed = any((client or api).can(name) for name in permissions)
    if hide:
        widget.setVisible(allowed)
    elif not allowed:
        widget.setEnabled(False)
        widget.setToolTip("Your account may not do this. Ask an administrator if you need it.")
    return allowed


def view_only(label_place: QBoxLayout, allowed: bool) -> QLabel:
    """"View only" beside the buttons of a page this account can read and not change."""
    label = QLabel("View only")
    label.setObjectName("muted")
    label.setToolTip("Your account can look at this page and not change it.")
    label.setVisible(not allowed)
    label_place.addWidget(label)
    return label
