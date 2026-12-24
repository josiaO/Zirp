"""Daily close: count your cash; a supervisor sees who has not counted, approves and corrects.

The rules are the server's (app/services/cash_close.py). This page never says
what is expected of somebody before they have counted.
"""

from __future__ import annotations

from PySide6.QtCore import QDate
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.desktop import i18n
from app.desktop.api import api
from app.desktop.common import money_label, run_task
from app.desktop.presentation import configure_table, label_for
from app.desktop.theme import state_colour

STATES = {"approved": ("Approved", "good"), "waiting": ("Waiting for approval", "warning"), "corrected": ("Corrected", "")}
tr = i18n.tr


def read_amount(text: str) -> str | None:
    """"12,500" or "12 500.50" as the server takes it; None for anything that is not an amount."""
    text = "".join(str(text).split()).replace(",", "")
    whole, dot, cents = text.partition(".")
    good = whole.isascii() and whole.isdigit() and len(whole) <= 10 and (not dot or (cents.isascii() and cents.isdigit() and len(cents) <= 2))
    return text if good else None


def difference_text(value: float, currency: str) -> str:
    if not value:
        return tr("No difference")
    return tr("{} short" if value < 0 else "{} over").format(money_label(abs(value), currency))


class CountDialog(QDialog):
    """An amount and, where the server asks for one, a reason."""

    def __init__(self, title: str, text: str, reason: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        box = QVBoxLayout(self)
        words = QLabel(text); words.setWordWrap(True); box.addWidget(words)
        form = QFormLayout()
        self.amount = QLineEdit(); self.amount.setAccessibleName("Counted amount")
        self.reason = QLineEdit(); self.reason.setMaxLength(400); self.reason.setAccessibleName(reason)
        form.addRow("Counted amount", self.amount); form.addRow(reason, self.reason)
        box.addLayout(form)
        self.problem = QLabel(""); self.problem.setWordWrap(True); self.problem.setStyleSheet(f"color:{state_colour('bad')}"); box.addWidget(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save); buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.setMinimumWidth(420)

    def _save(self):
        if read_amount(self.amount.text()) is None:
            self.problem.setText("Enter the counted amount as a number, for example 125,000.")
        elif len(self.reason.text().strip()) < 5:
            self.problem.setText("Write a reason of at least a few words.")
        else:
            self.accept()


class DailyClose(QWidget):
    def __init__(self):
        super().__init__()
        self.report: dict = {}
        self.rows: list[dict] = []
        self._loaded = False
        box = QVBoxLayout(self); box.setSpacing(10)
        title = QLabel("Daily close"); title.setStyleSheet("font-size:24px;font-weight:700"); box.addWidget(title)

        # My own cash.
        self.mine = QFrame(); self.mine.setObjectName("card")
        own = QVBoxLayout(self.mine); own.setContentsMargins(12, 10, 12, 12)
        heading = QLabel("Your cash"); heading.setStyleSheet("font-weight:700"); own.addWidget(heading)
        self.mine_text = QLabel(""); self.mine_text.setWordWrap(True); own.addWidget(self.mine_text)
        line = QHBoxLayout()
        self.amount = QLineEdit(); self.amount.setFixedWidth(160); self.amount.setAccessibleName("Counted amount")
        self.note = QLineEdit(); self.note.setMaxLength(400); self.note.setPlaceholderText("Note (optional)"); self.note.setAccessibleName("Note (optional)")
        self.save = QPushButton("Save my count"); self.save.clicked.connect(self._count_mine); self.amount.returnPressed.connect(self._count_mine)
        line.addWidget(label_for("Counted amount", self.amount)); line.addWidget(self.amount); line.addWidget(self.note, 1); line.addWidget(self.save)
        self.mine_line = QWidget(); self.mine_line.setLayout(line); line.setContentsMargins(0, 0, 0, 0); own.addWidget(self.mine_line)
        self.result = QLabel(""); self.result.setWordWrap(True); self.result.setVisible(False); own.addWidget(self.result)
        box.addWidget(self.mine)

        # Who took cash and has not counted it.
        self.open_box = QWidget(); others = QVBoxLayout(self.open_box); others.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout(); heading = QLabel("Not counted yet"); heading.setStyleSheet("font-weight:700"); head.addWidget(heading); head.addStretch(1)
        self.count_for = QPushButton("Count for the selected one"); self.count_for.setObjectName("secondary"); self.count_for.clicked.connect(self._count_other)
        head.addWidget(self.count_for); others.addLayout(head)
        self.open_table = self._table(["Who", "Cash payments", "Since", "Expected"], "Not counted yet"); self.open_table.setMaximumHeight(190)
        self.open_table.itemSelectionChanged.connect(self._buttons); others.addWidget(self.open_table)
        box.addWidget(self.open_box)

        # The day's closes, and older ones that wait.
        head = QHBoxLayout()
        self.day = QDateEdit(QDate.currentDate()); self.day.setCalendarPopup(True); self.day.setDisplayFormat("yyyy-MM-dd")
        self.day.setMinimumWidth(self.day.fontMetrics().horizontalAdvance("2026-12-31") + 48)
        self.show_btn = QPushButton("Show"); self.show_btn.setObjectName("secondary"); self.show_btn.clicked.connect(self.refresh)
        self.approve_btn = QPushButton("Approve"); self.approve_btn.clicked.connect(self._approve)
        self.correct_btn = QPushButton("Correct…"); self.correct_btn.setObjectName("secondary"); self.correct_btn.clicked.connect(self._correct)
        head.addWidget(label_for("Day", self.day)); head.addWidget(self.day); head.addWidget(self.show_btn); head.addStretch(1)
        head.addWidget(self.correct_btn); head.addWidget(self.approve_btn); box.addLayout(head)
        self.table = self._table(["When", "Who", "Cash payments", "Expected", "Counted", "Difference", "Status", "Counted by", "Approved by", "Note"], "Daily close")
        self.table.setMinimumHeight(170); self.table.itemSelectionChanged.connect(self._buttons); box.addWidget(self.table, 1)
        self.totals = QLabel(""); self.totals.setStyleSheet("font-weight:700"); self.totals.setWordWrap(True); box.addWidget(self.totals)
        self.status = QLabel(""); self.status.setWordWrap(True); box.addWidget(self.status)
        self._buttons()

    def _table(self, heads, name):
        table = QTableWidget(0, len(heads)); table.setHorizontalHeaderLabels(heads); configure_table(table); table.setAccessibleName(name)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        return table

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()                  # others count and approve too

    # ---- loading ---------------------------------------------------------
    def refresh(self):
        day = self.day.date().toString("yyyy-MM-dd")
        # The site's day, not this computer's, until another one is chosen.
        path = "/cash-closes" + (f"?day={day}" if self._loaded else "")
        run_task(self, lambda: api.get(path), self._fill, buttons=self.show_btn, busy_text="Loading…",
                 on_error=lambda message, _e: self.status.setText(message))

    def _fill(self, data):
        self.report = data = data or {}
        currency = data.get("currency") or ""
        if not self._loaded and data.get("day"):
            self._loaded = True
            self.day.setDate(QDate.fromString(data["day"], "yyyy-MM-dd"))
        self.status.setText("")
        mine = [row for row in data.get("uncounted") or [] if row.get("own")]
        self.mine_line.setVisible(bool(mine))
        if mine:
            first = mine[0]
            text = tr("{} cash payments since {}. Count the cash and enter the amount.").format(first["payments"], first["since_label"])
            if first.get("site"):
                text = f"{first['site']}: {text}"
            self.mine_text.setText(text)
        else:
            self.mine_text.setText("You have no cash to count.")
        others = [row for row in data.get("uncounted") or [] if not row.get("own")]
        self.others = others
        self.open_box.setVisible(bool(data.get("all")))
        self.open_table.setRowCount(len(others))
        for r, row in enumerate(others):
            name = tr(row["name"]) + (f", {row['site']}" if row.get("site") else "")
            for c, value in enumerate((name, row["payments"], row["since_label"], (row.get("expected") or {}).get("label", ""))):
                self.open_table.setItem(r, c, QTableWidgetItem(str(value)))
        self.rows = [*(data.get("waiting") or []), *(data.get("closes") or [])]
        self.table.setRowCount(len(self.rows))
        for r, row in enumerate(self.rows):
            word, colour = STATES.get(row.get("status"), (str(row.get("status") or ""), ""))
            name = tr(row["name"]) + (f", {row['site']}" if row.get("site") else "")
            expected = row["expected"]["label"]
            if row["change_due"]["value"]:
                expected += " " + tr("(change given {})").format(row["change_due"]["label"])
            cells = (row["until_label"], name, row["payments"], expected, row["counted"]["label"], difference_text(row["difference"]["value"], currency),
                     tr(word), row["counted_by"], row["approved_by"], row["note"])
            for c, value in enumerate(cells):
                item = QTableWidgetItem(str(value)); item.setToolTip(str(value))
                if c == 6 and colour:
                    item.setForeground(QColor(state_colour(colour)))
                if c == 5 and row["difference"]["value"] and row.get("status") != "corrected":
                    item.setForeground(QColor(state_colour("bad")))
                self.table.setItem(r, c, item)
        for table in (self.open_table, self.table):
            table.resizeColumnsToContents()
        totals = data.get("totals") or {}
        self.totals.setText(tr("Closes this day: {}. Expected {}, counted {}. {}").format(
            totals["closes"], totals["expected"]["label"], totals["counted"]["label"], difference_text(totals["difference"]["value"], currency))
            if totals.get("closes") else tr("No closes on this day."))
        self._buttons()

    def _selected(self, table, rows):
        index = table.currentRow() if table.selectedItems() else -1
        return rows[index] if 0 <= index < len(rows) else None

    def _buttons(self):
        everyone, row = bool(self.report.get("all")), self._selected(self.table, self.rows) or {}
        for button in (self.approve_btn, self.correct_btn):
            button.setVisible(everyone)
        self.approve_btn.setEnabled(bool(row.get("may_approve"))); self.correct_btn.setEnabled(bool(row.get("may_correct")))
        self.count_for.setEnabled(self._selected(self.open_table, getattr(self, "others", [])) is not None)
        self.status.setText(row.get("refusal") or "")

    # ---- the actions -----------------------------------------------------
    def _saved(self, row):
        self.result.setVisible(True)
        self.result.setText(tr("Saved: counted {}, expected {}. {}. A supervisor has to approve it.").format(
            row["counted"]["label"], row["expected"]["label"], difference_text(row["difference"]["value"], self.report.get("currency") or "")))
        self.refresh()

    def _count_mine(self):
        mine = next((row for row in self.report.get("uncounted") or [] if row.get("own")), None)
        amount = read_amount(self.amount.text())
        if mine is None or not self.save.isEnabled():
            return
        if amount is None:
            self.result.setVisible(True); self.result.setText("Enter the counted amount as a number, for example 125,000.")
            return
        body = {"counted_amount": amount, "note": self.note.text().strip(), "site": mine.get("site_id")}

        def done(row):
            self.amount.clear(); self.note.clear(); self._saved(row)
        run_task(self, lambda: api.post("/cash-closes", body), done, buttons=self.save, busy_text="Saving…", title="Daily close")

    def _ask(self, title, text, reason):
        dialog = CountDialog(title, text, reason, self)
        return (read_amount(dialog.amount.text()), dialog.reason.text().strip()) if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _count_other(self):
        row = self._selected(self.open_table, getattr(self, "others", []))
        answer = row and self._ask("Count for somebody else", tr("Cash of {}. Another supervisor or an administrator has to approve your count.").format(tr(row["name"])),
                                   "Why you count it")
        if answer:
            body = {"who": row["who"], "site": row["site_id"], "counted_amount": answer[0], "note": answer[1]}
            run_task(self, lambda: api.post("/cash-closes", body), self._saved, buttons=self.count_for, busy_text="Saving…", title="Daily close")

    def _approve(self):
        row = self._selected(self.table, self.rows)
        if row and row.get("may_approve"):
            run_task(self, lambda: api.post(f"/cash-closes/{row['id']}/approve", {}), lambda _r: self.refresh(), buttons=self.approve_btn,
                     busy_text="Saving…", title="Daily close")

    def _correct(self):
        row = self._selected(self.table, self.rows)
        answer = row and row.get("may_correct") and self._ask(
            "Correct a count", tr("{}: counted {}, expected {}. The old count stays in the list; another person approves the new one.").format(
                tr(row["name"]), row["counted"]["label"], row["expected"]["label"]), "Reason")
        if answer:
            body = {"counted_amount": answer[0], "reason": answer[1]}
            run_task(self, lambda: api.post(f"/cash-closes/{row['id']}/correct", body), lambda _r: self.refresh(), buttons=self.correct_btn,
                     busy_text="Saving…", title="Daily close")
