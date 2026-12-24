"""The signed-in person's own sign-in: a new password, and two-step sign-in with a phone."""

from __future__ import annotations

import base64

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

from app.desktop.api import api
from app.desktop.common import run_task
from app.desktop.states import StatePanel, say

CODE_WANTED = {"second_factor_required", "second_factor_wrong"}


def ask_code(parent, message: str) -> str:
    """The code from the phone (or a recovery code); empty when the person cancels."""
    text, ok = QInputDialog.getText(parent, "Two-step sign-in", message)
    return text.strip() if ok else ""


class ChangePasswordDialog(QDialog):
    """Current password, new one twice. *required*: the password was given to them and works only once."""

    def __init__(self, parent=None, *, client=None, required: bool = False, current: str = ""):
        super().__init__(parent)
        self.client = client or api
        self.setWindowTitle("Choose a new password")
        self.setMinimumWidth(400)
        box = QVBoxLayout(self)
        intro = QLabel(("The password you used was only for signing in once. " if required else "")
                       + "Choose one with at least 10 characters. Three or four unrelated words are easy to remember.")
        intro.setWordWrap(True)
        box.addWidget(intro)
        form = QFormLayout()
        self.current, self.new, self.again = QLineEdit(current), QLineEdit(), QLineEdit()
        for label, field in (("Current password", self.current), ("New password", self.new), ("New password again", self.again)):
            field.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow(label, field)
        box.addLayout(form)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        self.save = QPushButton("Save password")
        self.save.setDefault(True)
        self.save.clicked.connect(self._save)
        box.addWidget(self.save)
        (self.new if current else self.current).setFocus()

    def _save(self):
        if self.new.text() != self.again.text():
            self.status.setText("The two new passwords are not the same.")
            return
        body = {"current": self.current.text(), "new": self.new.text()}
        run_task(self, lambda: self.client.post("/auth/password", body), lambda _r: self.accept(),
                 buttons=self.save, busy_text="Saving…", on_error=lambda message, _e: self.status.setText(message))


class RecoveryCodesDialog(QDialog):
    def __init__(self, codes: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Recovery codes")
        self.setMinimumWidth(400)
        box = QVBoxLayout(self)
        intro = QLabel("Two-step sign-in is on. If the phone is lost, each of these codes works once in its place. "
                       "Write them down and keep them away from this computer: they are not shown again.")
        intro.setWordWrap(True)
        box.addWidget(intro)
        self.codes = QPlainTextEdit("\n".join(codes))
        self.codes.setReadOnly(True)
        self.codes.setMinimumHeight(210)
        box.addWidget(self.codes)
        row = QHBoxLayout()
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.codes.toPlainText()))
        done = QPushButton("I have written them down")
        done.clicked.connect(self.accept)
        row.addWidget(copy)
        row.addStretch()
        row.addWidget(done)
        box.addLayout(row)


class EnrolDialog(QDialog):
    """The QR code for the authenticator app, and the first code it shows."""

    def __init__(self, started: dict, parent=None, *, client=None):
        super().__init__(parent)
        self.client = client or api
        self.recovery_codes: list[str] = []
        self.setWindowTitle("Turn on two-step sign-in")
        self.setMinimumWidth(400)
        box = QVBoxLayout(self)
        intro = QLabel("1. Scan this with an authenticator app (Google Authenticator, Microsoft Authenticator, Aegis…).\n"
                       "2. Type the 6-digit code the app shows.")
        intro.setWordWrap(True)
        box.addWidget(intro)
        picture = QPixmap()
        picture.loadFromData(base64.b64decode(started.get("qr_png") or ""))
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not picture.isNull():
            self.qr.setPixmap(picture.scaled(260, 260, Qt.AspectRatioMode.KeepAspectRatio))
        box.addWidget(self.qr)
        by_hand = QLabel(f"Can't scan? Type this key in the app: {started['secret']}")
        by_hand.setWordWrap(True)
        by_hand.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(by_hand)
        self.code = QLineEdit()
        self.code.setPlaceholderText("6-digit code")
        box.addWidget(self.code)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        self.turn_on = QPushButton("Turn on")
        self.turn_on.setDefault(True)
        self.turn_on.clicked.connect(self._enable)
        box.addWidget(self.turn_on)
        self.code.setFocus()

    def _enable(self):
        body = {"code": self.code.text()}

        def done(answer):
            self.recovery_codes = list(answer["recovery_codes"])
            self.accept()

        run_task(self, lambda: self.client.post("/auth/second-factor/enable", body), done,
                 buttons=self.turn_on, busy_text="Checking…", on_error=lambda message, _e: self.status.setText(message))


class MySignInDialog(QDialog):
    """View › My sign-in."""

    def __init__(self, parent=None, *, client=None):
        super().__init__(parent)
        self.client = client or api
        self.setWindowTitle("My sign-in")
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        self.password = QPushButton("Change password…")
        self.password.clicked.connect(self.change_password)
        box.addWidget(self.password)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        self.panel = StatePanel(self.state, what="Two-step sign-in")
        box.addWidget(self.panel)
        self.toggle = QPushButton("")
        self.toggle.setVisible(False)
        self.toggle.clicked.connect(self._toggle)
        box.addWidget(self.toggle)
        self.info: dict = {}
        self.refresh()

    def refresh(self):
        self.panel.read(self, lambda: self.client.get("/auth/second-factor"), self._show, self.refresh)

    def _show(self, info):
        self.info = info
        if info["enabled"]:
            self.state.setText(f"Two-step sign-in is on. Unused recovery codes: {info['recovery_left']}.")
        elif info["available"]:
            self.state.setText("Two-step sign-in is off. When it is on, a stolen password is not enough: "
                               "signing in also needs a code from your phone.")
        else:
            self.state.setText("Two-step sign-in is for people who can change settings or users.")
        self.toggle.setText("Turn off two-step sign-in…" if info["enabled"] else "Turn on two-step sign-in…")
        self.toggle.setVisible(bool(info["enabled"] or info["available"]))

    def change_password(self):
        if ChangePasswordDialog(self, client=self.client).exec() == QDialog.DialogCode.Accepted:
            say(self, "My sign-in", "Your password was changed. Other computers must sign in again.")

    def _toggle(self):
        if self.info.get("enabled"):
            code = ask_code(self, "To turn it off, enter the code from your phone or a recovery code.")
            if code:
                run_task(self, lambda: self.client.post("/auth/second-factor/disable", {"code": code}),
                         lambda _r: self.refresh(), buttons=self.toggle)
            return
        run_task(self, lambda: self.client.post("/auth/second-factor/start"), self._enrol, buttons=self.toggle)

    def _enrol(self, started):
        dialog = EnrolDialog(started, self, client=self.client)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            RecoveryCodesDialog(dialog.recovery_codes, self).exec()
        self.refresh()
