"""Lock when idle: after some minutes without a key or the mouse, the window asks for the password.

Off unless chosen on this computer. The lanes run in the Site Service and never
notice; only what is on the screen is covered.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QPushButton, QVBoxLayout

from .api import api
from .common import run_task
from .i18n import tr

_ACTIVITY = {QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.Wheel, QEvent.Type.TouchBegin}


class LockDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Locked")
        self.setMinimumWidth(340)
        self.switch = False
        body = QVBoxLayout(self)
        body.addWidget(QLabel(tr("Locked. Signed in as {}.").format(api.username)))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Password")
        body.addWidget(self.password)
        self.message = QLabel("The lanes keep running.")
        self.message.setObjectName("muted")
        self.message.setWordWrap(True)
        body.addWidget(self.message)
        self.unlock_btn = QPushButton("Unlock")
        self.unlock_btn.setDefault(True)
        self.unlock_btn.clicked.connect(self.unlock)
        body.addWidget(self.unlock_btn)
        switch = QPushButton("Sign out / Switch user")
        switch.setObjectName("secondary")
        switch.clicked.connect(self._switch)
        body.addWidget(switch)

    def unlock(self) -> None:
        typed = self.password.text()
        self.password.clear()

        def failed(message, exc):
            if getattr(exc, "status_code", 0) == 401 and not getattr(exc, "code", ""):
                self._switch()          # the sign-in itself ended meanwhile: a whole one is needed
                return
            self.message.setText(message)

        run_task(self, lambda: api.confirm_password(typed), lambda _r: self.accept(), buttons=self.unlock_btn,
                 busy_text="Checking…", on_error=failed)

    def _switch(self) -> None:
        self.switch = True
        self.accept()

    def reject(self) -> None:
        """Esc and the window's cross do not unlock."""


class IdleLock(QObject):
    def __init__(self, window, minutes: int, sign_out, *, now=time.monotonic):
        super().__init__(window)
        self._window, self._sign_out, self._now = window, sign_out, now
        self.locked = False
        self._last = now()
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.check)
        self.minutes = 0
        self.set_minutes(minutes)

    def set_minutes(self, minutes: int) -> None:
        self.minutes = max(0, int(minutes))
        self._last = self._now()
        app = QApplication.instance()
        app.removeEventFilter(self)
        self._timer.stop()
        if self.minutes:
            app.installEventFilter(self)
            self._timer.start()

    def stop(self) -> None:
        self.set_minutes(0)

    def eventFilter(self, watched, event):  # noqa: N802 - Qt name
        if event.type() in _ACTIVITY:
            self._last = self._now()
        return False

    def check(self) -> None:
        if self.minutes and not self.locked and self._now() - self._last >= self.minutes * 60:
            self.lock()

    def lock(self) -> None:
        self.locked = True
        # An open form keeps what was typed: it is made invisible, not closed.
        covered = [w for w in QApplication.topLevelWidgets() if w.isVisible() and w is not self._window]
        for other in covered:
            other.setWindowOpacity(0)
        self._window.workspace_root.hide()
        dialog = LockDialog(QApplication.activeModalWidget() or self._window)
        try:
            dialog.exec()
        finally:
            self.locked = False
            self._last = self._now()
            self._window.workspace_root.show()
            for other in covered:
                other.setWindowOpacity(1)
        if dialog.switch:
            self._sign_out()
