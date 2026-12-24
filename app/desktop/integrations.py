"""The parts of Settings -> Integrations that are more than a list of settings.

Status cards, the table of alert recipients, and the guide that puts the
payment pages on the internet. The Site Server decides everything; this only
shows it (app/services/integrations_overview.py, public_access.py).
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, QTime
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget,
    QTimeEdit, QVBoxLayout, QWidget,
)

from app.desktop.api import api
from app.desktop.common import run_task, show_status
from app.desktop.fold_help import add_help, with_help
from app.desktop.settings_help import HELP
from app.services.recipient_check import checked_address

STATES = {"ready": "✓ Ready", "attention": "! Needs attention", "off": "– Not used"}
CHANNELS = (("sms", "SMS"), ("email", "E-mail"), ("webhook", "Webhook"))
EXAMPLES = {"sms": "+255700000000", "email": "manager@example.com", "webhook": "https://"}
MARKS = {True: "✓", False: "○"}


def words(text: str = "", *, muted: bool = False) -> QLabel:
    label = QLabel(text); label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if muted:
        label.setObjectName("muted")
    return label


def copy_button(text: Callable[[], str], name: str) -> QPushButton:
    button = QPushButton("Copy"); button.setObjectName("secondary"); button.setAccessibleName(f"Copy: {name}")

    def copy():
        QGuiApplication.clipboard().setText(text())
        show_status(button, "Copied.")

    button.clicked.connect(copy)
    return button


class CopyLine(QWidget):
    """An address with a Copy button, or a sentence about why there is none."""

    def __init__(self, name: str, none: str):
        super().__init__()
        self.none = none
        row = QHBoxLayout(self); row.setContentsMargins(0, 0, 0, 0)
        self.address = QLineEdit(); self.address.setReadOnly(True); self.address.setAccessibleName(name); self.address.setMinimumWidth(320)
        self.copy = copy_button(self.address.text, name)
        row.addWidget(self.address, 1); row.addWidget(self.copy)
        self.show_address("")

    def show_address(self, address: str):
        self.address.setText(address); self.address.setPlaceholderText(self.none)
        self.copy.setEnabled(bool(address))


class MoneyBadge(QLabel):
    """Live or test, always on screen: nobody should have to look for it."""
    COLOURS = {"live": ("#b42318", "#ffffff"), "test": ("#f5c451", "#1b1b1b"), "off": ("#5b6472", "#ffffff")}

    def __init__(self):
        super().__init__("Mobile money: …")
        self.setAccessibleName("Mobile money mode")
        self.show_badge(None)

    def show_badge(self, badge: dict | None):
        badge = badge or {}
        back, front = self.COLOURS.get(badge.get("id"), self.COLOURS["off"])
        self.setText(f"Mobile money: {badge.get('label') or '…'}")
        self.setStyleSheet(f"background:{back}; color:{front}; border-radius:9px; padding:3px 10px; font-weight:700;")


class Overview(QWidget):
    """One card for each connection, with its state and a way in."""
    SECTIONS = {"payments": "payments-setup"}           # card -> section, where the names differ

    def __init__(self, open_section: Callable[[str], None], on_badge: Callable[[dict], None]):
        super().__init__()
        self.open_section, self.on_badge = open_section, on_badge
        self._loaded = False
        self.cards: dict[str, QFrame] = {}
        box = QVBoxLayout(self)
        box.addWidget(words("What Zirp is connected to. Parking, cash and the gates work without any of it.", muted=True))
        self.grid = QGridLayout(); self.grid.setSpacing(12); box.addLayout(self.grid)
        self.status = words(); box.addWidget(self.status); box.addStretch(1)

    def showEvent(self, event):
        super().showEvent(event)
        if self._loaded:                     # back from another section: show what changed there
            self.load()

    def load(self):
        self._loaded = True
        run_task(self, lambda: api.get("/settings/integrations"), self.show_cards,
                 on_error=lambda message, _e: self.status.setText(message))

    def show_cards(self, data: dict | None):
        for card in self.cards.values():
            self.grid.removeWidget(card); card.hide(); card.deleteLater()
        self.cards = {}
        for index, row in enumerate((data or {}).get("cards") or []):
            card = QFrame(); card.setObjectName("card")
            lines = QVBoxLayout(card)
            title = QLabel(row["title"]); title.setObjectName("brand"); lines.addWidget(title)
            state = QLabel(STATES.get(row["state"], row["state"])); state.setAccessibleName(f"{row['title']}: {row['state']}"); lines.addWidget(state)
            if row.get("badge"):
                badge = MoneyBadge(); badge.show_badge(row["badge"]); badge.setText(row["badge"]["label"]); badge.setWordWrap(True)
                lines.addWidget(badge); self.on_badge(row["badge"])
            lines.addWidget(words(row["text"], muted=True)); lines.addStretch(1)
            button = QPushButton("Set up"); button.setObjectName("secondary"); button.setAccessibleName(f"Set up {row['title']}")
            button.clicked.connect(lambda _=False, key=row["id"]: self.open_section(self.SECTIONS.get(key, key)))
            lines.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            self.cards[row["id"]] = card
            self.grid.addWidget(card, index // 2, index % 2)
        self.status.setText("")


class RecipientTable(QWidget):
    """Who receives alerts: one row each, checked while typing, with its own test."""
    COLUMNS = ("Use", "Send by", "Address", "Name", "", "")

    def __init__(self, send_test: Callable[[dict, QPushButton], None], *, channels=CHANNELS, test: str = "Send test", use: str = "Send alerts to this recipient"):
        super().__init__()
        self.send_test, self.channels, self.test_label, self.use = send_test, channels, test, use
        box = QVBoxLayout(self); box.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(self.COLUMNS)); self.table.setHorizontalHeaderLabels(list(self.COLUMNS))
        self.table.setAccessibleName("Recipients"); self.table.verticalHeader().hide()
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        head = self.table.horizontalHeader(); head.setMinimumSectionSize(40)
        for column in (0, 1, 4, 5):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed); self.table.setColumnWidth(column, 60)
        for column in (2, 3):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(200)
        self.table.setColumnHidden(1, len(channels) == 1)
        box.addWidget(self.table)
        self.problem = words(); self.problem.setAccessibleName("Recipients to correct"); self.problem.hide(); box.addWidget(self.problem)
        self.add = QPushButton("Add recipient"); self.add.setObjectName("secondary")
        self.add.clicked.connect(lambda: self.add_row({"channel": self.channels[0][0]}, focus=True))
        box.addWidget(self.add, 0, Qt.AlignmentFlag.AlignLeft)

    def add_row(self, row: dict, *, focus: bool = False):
        at = self.table.rowCount(); self.table.insertRow(at)
        use = QCheckBox("On"); use.setChecked(row.get("enabled", True)); use.setAccessibleName(self.use)
        channel = QComboBox()
        for value, label in self.channels:
            channel.addItem(label, value)
        channel.setCurrentIndex(max(0, channel.findData(row.get("channel") or "sms"))); channel.setAccessibleName("Send by")
        to = QLineEdit(str(row.get("to") or "")); to.setAccessibleName("Address")
        name = QLineEdit(str(row.get("name") or "")); name.setAccessibleName("Name"); name.setMaxLength(80); name.setPlaceholderText("Who it is")
        test = QPushButton(self.test_label); test.setObjectName("secondary")
        remove = QPushButton("Remove"); remove.setObjectName("secondary")
        for column, widget in enumerate((use, channel, to, name, test, remove)):
            self.table.setCellWidget(at, column, widget)
            if column not in (2, 3):             # Qt sizes columns by their items, not by widgets
                self.table.setColumnWidth(column, max(self.table.columnWidth(column), widget.sizeHint().width() + 12))
        self.table.resizeRowToContents(at)
        to.textChanged.connect(lambda _t: self.check())
        channel.currentIndexChanged.connect(lambda _i: self.check())
        test.clicked.connect(lambda: self._test(test))
        remove.clicked.connect(lambda: self._remove(remove))
        self.check()
        if focus:
            to.setFocus()

    def _row_of(self, widget: QWidget) -> int:
        return next(row for row in range(self.table.rowCount())
                    if widget in (self.table.cellWidget(row, 4), self.table.cellWidget(row, 5)))

    def _remove(self, button: QPushButton):
        self.table.removeRow(self._row_of(button)); self.check()

    def _test(self, button: QPushButton):
        row = self._row_of(button)
        if not self.fault(row):
            self.send_test(self.row(row), button)

    def row(self, at: int) -> dict[str, Any]:
        cell = self.table.cellWidget
        return {"channel": cell(at, 1).currentData(), "to": cell(at, 2).text().strip(), "name": cell(at, 3).text().strip(),
                "enabled": cell(at, 0).isChecked()}

    def rows(self) -> list[dict[str, Any]]:
        return [self.row(at) for at in range(self.table.rowCount())]

    def show_rows(self, rows: list[dict] | None):
        self.table.setRowCount(0)
        for row in rows or []:
            self.add_row(row)
        self.check()

    def fault(self, at: int) -> str:
        row = self.row(at)
        if not row["to"]:
            return "the address is empty"
        try:
            found = checked_address(row["channel"], row["to"])
        except ValueError as exc:
            return str(exc)
        for other in range(at):
            before = self.row(other)
            try:
                if before["channel"] == row["channel"] and checked_address(before["channel"], before["to"]) == found:
                    return f"the same as recipient {other + 1}"
            except ValueError:
                continue
        return ""

    def check(self) -> bool:
        """Mark what is wrong next to where it is. True when every row can be saved."""
        faults = []
        for at in range(self.table.rowCount()):
            fault = self.fault(at)
            to = self.table.cellWidget(at, 2)
            to.setPlaceholderText(EXAMPLES[self.row(at)["channel"]])
            to.setStyleSheet("border:1px solid #d92d20;" if fault else ""); to.setToolTip(fault); to.setAccessibleDescription(fault)
            self.table.cellWidget(at, 4).setEnabled(not fault)
            if fault:
                faults.append(f"Recipient {at + 1}: {fault}")
        self.problem.setText("\n".join(faults)); self.problem.setVisible(bool(faults))
        return not faults


class OwnerDigest(QWidget):
    """The summary e-mail for owners: who gets it, when, and a sample to look at (app/services/digest.py)."""
    DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

    def __init__(self):
        super().__init__()
        box = QVBoxLayout(self)
        box.addWidget(words("A short e-mail with the money, the cash, the cars and what needs attention. It has no plates and no photos. "
                            "It is about finished days: the daily one about the day before, the weekly one about the seven days before.", muted=True))
        self.problem = words(); self.problem.setAccessibleName("Owner digest: to do first"); self.problem.hide(); box.addWidget(self.problem)
        self.daily = QCheckBox("Every day"); self.weekly = QCheckBox("Every week")
        for switch in (self.daily, self.weekly):
            box.addWidget(with_help(switch, switch.text(), HELP["digest"]))
        form = QFormLayout()
        self.time = QTimeEdit(); self.time.setDisplayFormat("HH:mm")
        self.weekday = QComboBox()
        for number, name in enumerate(self.DAYS):
            self.weekday.addItem(name, number)
        self.link = QLineEdit(); self.link.setMinimumWidth(320)
        for editor in (self.time, self.weekday):           # scrolling the page must not change them
            editor.setFocusPolicy(Qt.FocusPolicy.StrongFocus); editor.wheelEvent = lambda event: event.ignore()
        form.addRow("Send at", self.time); form.addRow("Day of the weekly one", self.weekday); form.addRow("Address of the back office", self.link)
        add_help(form, HELP["digest"]); box.addLayout(form)
        box.addWidget(with_help(QLabel("Digest recipients"), "Digest recipients", HELP["digest"]))
        self.recipients = RecipientTable(self.sample, channels=(("email", "E-mail"),), test="Send a sample now", use="Send the digest to this recipient")
        box.addWidget(self.recipients)
        self.save_button = QPushButton("Save digest"); self.save_button.clicked.connect(self.save)
        box.addWidget(self.save_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.status = words(); box.addWidget(self.status)
        self.facts = words(muted=True); box.addWidget(self.facts); box.addStretch(1)

    def load(self):
        run_task(self, lambda: api.get("/settings/digest"), self.show_data, on_error=lambda message, _e: self.status.setText(message))

    def show_data(self, data: dict | None):
        data = data or {}
        self.daily.setChecked(bool(data.get("daily"))); self.weekly.setChecked(bool(data.get("weekly")))
        self.time.setTime(QTime.fromString(str(data.get("time") or "07:00"), "HH:mm"))
        self.weekday.setCurrentIndex(max(0, self.weekday.findData(data.get("weekday") or 0)))
        self.link.setText(data.get("link") or ""); self.link.setPlaceholderText(data.get("default_link") or "")
        self.recipients.show_rows(data.get("recipients"))
        self.problem.setText(data.get("problem") or ""); self.problem.setVisible(bool(data.get("problem")))
        following = data.get("next") or {}
        self.facts.setText("\n".join([*(f"Next {kind} one: {following[kind]}" for kind in ("daily", "weekly") if following.get(kind)),
                                      str(data.get("last") or "")]))

    def save(self):
        if not self.recipients.check():
            self.status.setText("Correct the marked recipients first."); return
        change = {"daily": self.daily.isChecked(), "weekly": self.weekly.isChecked(), "time": self.time.time().toString("HH:mm"),
                  "weekday": self.weekday.currentData(), "link": self.link.text().strip(),
                  "recipients": [{key: row[key] for key in ("to", "name", "enabled")} for row in self.recipients.rows()]}
        self.status.setText("Saving…")

        def done(data):
            self.show_data(data); self.status.setText("Owner digest saved."); show_status(self, "Owner digest saved.")

        run_task(self, lambda: api.patch("/settings/digest", change), done, buttons=self.save_button, busy_text="Saving…",
                 on_error=lambda message, _e: self.status.setText(message))

    def sample(self, recipient: dict, button: QPushButton):
        from app.desktop.control_center import provider_test_text

        self.status.setText(f"Sending a sample to {recipient['to']}…")
        run_task(self, lambda: api.post("/settings/digest/sample", {"to": recipient["to"]}, timeout=60),
                 lambda result: self.status.setText(provider_test_text(result)), buttons=button, busy_text="Sending…",
                 on_error=lambda message, _e: self.status.setText(message))


def check_text(result: dict | None) -> str:
    """The result of the internet check, line by line."""
    if not result:
        return ""
    marks = {True: "✓", False: "✗", None: "?"}
    return "\n".join(f"{marks[row['ok']]} {row['name']}: {row['text']}" for row in result.get("rows") or [])


class InternetAccess(QWidget):
    """The public address of the payment pages: guide, lock and check."""

    def __init__(self, on_address: Callable[[str], None]):
        super().__init__()
        self.on_address = on_address
        box = QVBoxLayout(self)
        box.addWidget(words("Lets drivers pay with their phone and lets ClickPesa report payments. Only the payment pages are published. "
                            "Without it, cash and the kiosks work as usual.", muted=True))
        form = QFormLayout()
        line = QHBoxLayout(); self.address = QLineEdit(); self.address.setPlaceholderText("https://pay.yourdomain.com")
        self.address.setAccessibleName("Public address"); self.address.setMinimumWidth(320)
        self.save_button = QPushButton("Save address"); self.save_button.clicked.connect(self.save)
        line.addWidget(self.address, 1); line.addWidget(self.save_button)
        self.callback = CopyLine("ClickPesa callback address", "Save a public address first")
        form.addRow("Public address", line); form.addRow("ClickPesa callback address", self.callback)
        add_help(form, HELP["access"]); box.addLayout(form)
        row = QHBoxLayout()
        self.lock_button = QPushButton("Allow only the payment pages"); self.lock_button.setObjectName("secondary"); self.lock_button.clicked.connect(self.lock)
        self.check_button = QPushButton("Check from the internet"); self.check_button.setObjectName("secondary"); self.check_button.clicked.connect(self.check)
        row.addWidget(self.lock_button); row.addWidget(self.check_button); row.addStretch(1); box.addLayout(row)
        self.status = words(); box.addWidget(self.status)
        self.steps = words(); box.addWidget(self.steps)
        self.recipes = QVBoxLayout(); self.recipes.setSpacing(6); box.addLayout(self.recipes)
        self.paths = words(muted=True); box.addWidget(self.paths); box.addStretch(1)

    def load(self):
        run_task(self, lambda: api.get("/settings/public-access"), self.show_data, on_error=lambda message, _e: self.status.setText(message))

    def show_data(self, data: dict | None):
        data = data or {}
        self.address.setText(data.get("address") or ""); self.address.setEnabled(not data.get("address_in_file"))
        self.save_button.setEnabled(not data.get("address_in_file"))
        self.callback.show_address(data.get("callback_url") or "")
        usable = bool(data.get("address")) and not data.get("problem")
        self.lock_button.setEnabled(usable and not data.get("locked"))
        self.lock_button.setText("Only the payment pages are allowed" if data.get("locked") else "Allow only the payment pages")
        self.check_button.setEnabled(usable)
        lines = [data["problem"]] if data.get("address") and data.get("problem") else []
        if data.get("address_in_file"):
            lines.append("The address is set in this server's zirp.env file. Change it there, or remove it to use this screen.")
        self.status.setText("\n".join([*lines, check_text(data.get("last_check"))]).strip())
        self.steps.setText("\n".join(f"{MARKS.get(step['done'], '•')} {number}. {step['text']}"
                                     for number, step in enumerate(data.get("steps") or [], 1)))
        while self.recipes.count():
            old = self.recipes.takeAt(0).widget()
            if old:
                old.hide(); old.deleteLater()
        for recipe in data.get("recipes") or []:
            card = QFrame(); card.setObjectName("card"); lines_box = QVBoxLayout(card)
            title = QLabel(recipe["title"]); title.setObjectName("brand"); lines_box.addWidget(title)
            lines_box.addWidget(words(recipe["text"]))
            row = QHBoxLayout(); text = words(recipe["copy"]); text.setStyleSheet("font-family:Consolas,monospace;")
            row.addWidget(text, 1); row.addWidget(copy_button(lambda value=recipe["copy"]: value, recipe["title"]), 0, Qt.AlignmentFlag.AlignTop)
            lines_box.addLayout(row); self.recipes.addWidget(card)
        paths = data.get("public_paths") or []
        self.paths.setText("What the public name can reach, and nothing else:\n" + "\n".join(paths) if paths else "")

    def save(self):
        address = self.address.text().strip().rstrip("/")
        self.status.setText("Saving…")

        def work():
            api.patch("/settings/site", {"public_base_url": address})
            return api.get("/settings/public-access")

        def done(data):
            self.show_data(data); self.on_address(address); show_status(self, "Public address saved.")

        run_task(self, work, done, buttons=self.save_button, busy_text="Saving…", on_error=lambda message, _e: self.status.setText(message))

    def lock(self):
        self.status.setText("Saving…")
        run_task(self, lambda: api.post("/settings/public-access/lock", {}), self.show_data, buttons=self.lock_button, busy_text="Saving…",
                 on_error=lambda message, _e: self.status.setText(message))

    def check(self):
        self.status.setText("Asking the public address for this server…")
        run_task(self, lambda: api.post("/settings/public-access/check", {}, timeout=60), self.show_data, buttons=self.check_button,
                 busy_text="Checking…", on_error=lambda message, _e: self.status.setText(message))
