"""The "Setup checklist" page: is this site ready, and what is still to do.

The Site Server decides every state (app/services/setup_checklist.py). This
page shows it, opens the right page for each part, and walks a person through
a barrier test: lane closed first, then the command, then what they saw.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from app.desktop.api import api
from app.desktop.common import run_task
from app.desktop.integrations import STATES, words
from app.desktop.states import problem

REASON = "Barrier test from the setup checklist"
SIDES = {"ENTRY": "entry", "EXIT": "exit"}
# row -> (button, page, settings tab, section of Integrations)
WAYS = {
    "cameras": ("Open cameras", "cameras", "", ""),
    "barriers": ("Open gates", "gates", "", ""),
    "printer": ("Choose a printer", "settings", "Parking rules", ""),
    "kiosks": ("Add a kiosk", "users", "", ""),
    "payments": ("Set up", "settings", "Integrations", "payments-setup"),
    "alerts": ("Set up", "settings", "Integrations", "alerts"),
    "backup": ("Save a backup", "reports", "", ""),
}


class LaneClosed(QDialog):
    """The barrier moves only after somebody has said that the lane is closed."""

    def __init__(self, parent, name: str):
        super().__init__(parent)
        self.setWindowTitle("Barrier test")
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        title = QLabel(f"The barrier at {name} will move."); title.setObjectName("brand"); title.setWordWrap(True); box.addWidget(title)
        box.addWidget(words("Close the lane first, with a cone or a person. Nobody and no car may be under the barrier or its arm. "
                            "Stand where you can see it."))
        box.addWidget(words("The test is recorded as a manual opening, with your name.", muted=True))
        self.closed = QCheckBox("The lane is closed and nobody is under the barrier"); box.addWidget(self.closed)
        buttons = QDialogButtonBox()
        self.open = buttons.addButton("Open the barrier now", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        cancel.setDefault(True); self.open.setAutoDefault(False); self.open.setEnabled(False)
        self.closed.toggled.connect(self.open.setEnabled)
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        box.addWidget(buttons)


class ChecklistPage(QWidget):
    def __init__(self, go: Callable[[str, str, str], bool] | None = None):
        super().__init__()
        self.go = go or (lambda *_way: False)
        self._loaded = False
        self.rows: dict[str, QFrame] = {}
        self.tests: dict[tuple[int, str], QPushButton] = {}
        self.ways: dict[str, QPushButton] = {}
        page = QVBoxLayout(self)
        head = QHBoxLayout()
        self.summary = words("Checking…"); self.summary.setObjectName("brand"); head.addWidget(self.summary, 1)
        self.again = QPushButton("Check again"); self.again.setObjectName("secondary"); self.again.clicked.connect(self.load); head.addWidget(self.again)
        page.addLayout(head)
        self.status = words(); page.addWidget(self.status)
        self.box = QVBoxLayout(); self.box.setSpacing(8); page.addLayout(self.box); page.addStretch(1)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(api, "base_url"):          # back from another page: show what changed there
            self.load()

    def load(self):
        run_task(self, lambda: api.get("/setup/checklist", timeout=30), self.show_rows, buttons=self.again, busy_text="Checking…",
                 on_error=lambda message, _e: self.status.setText(message))

    def show_rows(self, data: dict | None):
        data = data or {}
        for row in self.rows.values():
            self.box.removeWidget(row); row.hide(); row.deleteLater()
        self.rows, self.tests, self.ways = {}, {}, {}
        for row in data.get("rows") or []:
            card = QFrame(); card.setObjectName("card")
            lines = QVBoxLayout(card)
            top = QHBoxLayout(); lines.addLayout(top)
            title = QLabel(row["title"]); title.setObjectName("brand"); title.setMinimumWidth(150); top.addWidget(title)
            state = QLabel(STATES.get(row["state"], row["state"])); state.setMinimumWidth(130)
            state.setAccessibleName(f"{row['title']}: {row['state']}"); top.addWidget(state)
            top.addWidget(words(row["text"]), 1)
            if row["id"] == "printer" and row.get("can_test"):
                test = QPushButton("Print a test ticket"); test.setObjectName("secondary")
                test.clicked.connect(lambda _=False, b=test: self.print_test(b)); top.addWidget(test)
            way = WAYS.get(row["id"])
            if way:
                button = QPushButton(way[0]); button.setObjectName("secondary"); button.setAccessibleName(f"{row['title']}: {way[0]}")
                button.clicked.connect(lambda _=False, w=way: self.open_way(w)); top.addWidget(button)
                self.ways[row["id"]] = button
            for item in row.get("items") or []:
                lines.addLayout(self._barrier(item, bool(row.get("can_test"))))
            self.rows[row["id"]] = card
            self.box.addWidget(card)
        todo = int(data.get("todo") or 0)
        self.summary.setText("Everything Zirp can check is in order." if not todo else
                             "1 thing needs attention." if todo == 1 else f"{todo} things need attention.")

    def _barrier(self, item: dict, can_test: bool) -> QHBoxLayout:
        name = f"{item['gate']}, {SIDES.get(item['side'], item['side'])}"
        line = QHBoxLayout(); line.setContentsMargins(20, 0, 0, 0)
        label = QLabel(name); label.setMinimumWidth(130); line.addWidget(label)
        state = QLabel(STATES.get(item["state"], item["state"])); state.setMinimumWidth(130); line.addWidget(state)
        line.addWidget(words(item["text"], muted=True), 1)
        if api.can("gates.open"):
            test = QPushButton("Test this barrier…"); test.setObjectName("secondary"); test.setAccessibleName(f"Test the barrier at {name}")
            test.setEnabled(can_test)
            test.clicked.connect(lambda _=False: self.test_barrier(item, name, test)); line.addWidget(test)
            self.tests[(item["gate_id"], item["side"])] = test
        return line

    def open_way(self, way: tuple[str, str, str, str]):
        if not self.go(*way[1:]):
            self.status.setText("Your account does not have that page. Ask an administrator.")

    def print_test(self, button: QPushButton):
        run_task(self, lambda: api.post("/printers/test", {}, timeout=20),
                 lambda result: self.status.setText(str((result or {}).get("message") or "Test ticket sent.")),
                 buttons=button, busy_text="Printing…", on_error=lambda message, _e: self.status.setText(message))

    # ---------------------------------------------------------- barrier test

    def test_barrier(self, item: dict, name: str, button: QPushButton):
        if LaneClosed(self, name).exec() != QDialog.DialogCode.Accepted:
            return
        self.status.setText(f"Opening the barrier at {name}…")
        payload = {"reason": REASON, "side": item["side"], "action": "open"}

        def failed(message, _exc):
            self.status.setText(f"{name}: {message}")
            problem(self, "Barrier test", message)

        # The computer that owns the hardware sends it, as on the Gates page.
        run_task(self, lambda: api.runtime_client().post(f"/gates/{item['gate_id']}/open", payload, timeout=20),
                 lambda result: self.ask_what_happened(item, name, result or {}), buttons=button, busy_text="Opening…", on_error=failed)

    def ask_what_happened(self, item: dict, name: str, result: dict):
        if result.get("simulated"):
            self.status.setText(f"{name}: this is a simulated gate, so no barrier moved.")
            return
        yes = QMessageBox.StandardButton.Yes; no = QMessageBox.StandardButton.No; unsure = QMessageBox.StandardButton.Cancel
        answer = QMessageBox.question(self, "Barrier test", f"Did the barrier at {name} open?\n\nCancel if you could not see it.",
                                      yes | no | unsure, unsure)
        if answer not in (yes, no):
            self.status.setText(f"{name}: not recorded. Test it again when you can see it.")
            return
        moved = answer == yes

        def saved(_r):
            self.status.setText(f"{name}: " + ("saved. Check that the barrier is down again before you open the lane; "
                                               "you can close it under Gates." if moved else
                                               "saved as not working. Check its power, the cable and the controller, then test again."))
            self.load()

        run_task(self, lambda: api.post("/setup/checklist/barrier", {"gate_id": item["gate_id"], "side": item["side"], "moved": moved}),
                 saved, on_error=lambda message, _e: self.status.setText(message))
