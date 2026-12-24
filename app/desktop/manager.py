"""The Manager page: is the money right, what needs me, how is the business doing.

The same numbers as the back office's home page, from the same routes
(app/api/manager.py). This page only reads. A list never holds a plate; one
item with its plate and photo is asked for when somebody opens it, and the
Site Server writes down who looked.
"""

from __future__ import annotations

import base64
from datetime import date
from typing import Any, Callable
from urllib.parse import urlencode

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.desktop import i18n
from app.desktop.api import api
from app.desktop.charts import ChartCard, ChartData, ColumnChart, LineChart, MeterList, Series, StatTile, text_colour
from app.desktop.common import money_label, run_task
from app.desktop.connection import PageTimer
from app.desktop.daily_close import difference_text
from app.desktop.presentation import VISITOR_KINDS, configure_table
from app.desktop.states import ErrorBox, StatePanel
from app.desktop.theme import state_colour

tr = i18n.tr
REFRESH_MS = 60_000
FIRST_LINES = 5
PERIODS = (("today", "Today"), ("7d", "7 days"), ("30d", "30 days"), ("week", "This week"), ("month", "This month"))
LEVELS = {"good": ("✓", "Good", "good"), "attention": ("!", "Needs attention", "warning"), "down": ("×", "Down", "bad")}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
UNUSUAL = "More than 30% away from the usual for that weekday"
AGES = {"min": "For {} min", "h": "For {} h", "days": "For {} days"}


# ------------------------------------------------------------------ words

def number(value: Any) -> str:
    return f"{value or 0:,}"


def said(text: str) -> str:
    """A sentence of the server in this computer's language; with several sites the site's name stands before it."""
    found = tr(text)
    if found == text and ": " in text:
        site, rest = text.split(": ", 1)
        return f"{site}: {tr(rest)}"
    return found


def compared(change: dict | None, than: str, none: str = "", *, good: bool = False) -> tuple[str, str]:
    """("▲ 12% more than yesterday by now", colour). A colour only where more is better."""
    percent = (change or {}).get("percent")
    if percent is None:
        return tr(none or "Nothing to compare"), ""
    if percent == 0:
        return tr("The same as {}").format(tr(than)), ""
    text = tr("{}% more than {}" if percent > 0 else "{}% less than {}").format(f"{abs(percent):,}", tr(than))
    return f"{'▲' if percent > 0 else '▼'} {text}", ("good" if percent > 0 else "bad") if good else ""


def day(iso: str) -> str:
    when = date.fromisoformat(iso)
    return f"{when.day}/{when.month}"


def long_day(iso: str) -> str:
    return f"{tr(WEEKDAYS[date.fromisoformat(iso).weekday()])} {day(iso)}"


def stay(seconds: int | None) -> str:
    return "—" if seconds is None else f"{seconds // 3600} h {seconds % 3600 // 60} min"


def hour(value: int) -> str:
    return f"{value % 24:02d}:00"


def visitor(kind: str) -> str:
    return VISITOR_KINDS.get(kind, str(kind).replace("_", " ").capitalize())


def coloured(label: QLabel, text: str, state: str = "") -> None:
    label.setText(text)
    label.setStyleSheet(f"color:{state_colour(state)}" if state else "")
    label.setVisible(bool(text))


def heading(text: str, size: int = 0) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-weight:700" + (f";font-size:{size}px" if size else ""))
    label.setWordWrap(True)
    return label


def muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(True)
    return label


# ----------------------------------------------------------------- pieces

class Opens:
    """A tile or a line that opens something: by a click, or by Enter or Space."""

    _open: Callable[[], None] | None = None

    def opens(self, action: Callable[[], None]) -> None:
        self._open = action
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt name
        if self._open and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._open()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt name
        if self._open and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._open()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):  # noqa: N802 - Qt name
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):  # noqa: N802 - Qt name
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):  # noqa: N802 - Qt name
        super().paintEvent(event)
        if self._open and self.hasFocus():
            painter = QPainter(self)
            painter.setPen(QPen(text_colour(self), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))


class Figure(Opens, StatTile):
    """One number, what it is, and a line under it. ``kind``: the list behind it."""

    def __init__(self, caption: str, name: str, page: "ManagerPage", kind: str = "", now: bool = False, span: str = ""):
        super().__init__(tr(caption) + (" ›" if kind else ""))
        self.setAccessibleName(tr(caption))
        self.help = name
        if kind:
            self.opens(lambda: page.open_list(kind, span or ("today" if now else page.period)))

    def show_number(self, value: str, line: str = "", state: str = "") -> None:
        self.show_value(value, line)
        self.change.setStyleSheet(f"color:{state_colour(state)}" if state else "")


class Line(Opens, QFrame):
    """One thing that needs somebody: what, for how long, and who handles it."""

    def __init__(self, line: dict, action: Callable[[], None]):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 8, 5)
        words = QVBoxLayout()
        words.setSpacing(0)
        what = said(line.get("text") or "")
        amount, _space, unit = str(line.get("age") or "").partition(" ")
        age = tr(AGES[unit]).format(amount) if unit in AGES else ""
        who = tr("{} handles this").format(tr(line.get("who") or ""))
        words.addWidget(heading(what))
        words.addWidget(muted(" · ".join(part for part in (age, who) if part)))
        row.addLayout(words, 1)
        row.addWidget(QLabel("›"))
        self.setAccessibleName(what)
        self.opens(action)


class Grid(QWidget):
    """Cards side by side, as many as fit: ``least`` pixels wide each, ``most`` in a row."""

    def __init__(self, cards: list[QWidget], least: int, most: int):
        super().__init__()
        self.cards, self.least, self.most, self._columns = [], least, most, 0
        self.box = QGridLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(10)
        self.fill(cards)

    def fill(self, cards: list[QWidget]) -> None:
        for card in self.cards:
            if card not in cards:
                card.hide()
                card.setParent(None)
                card.deleteLater()
        self.cards, self._columns = list(cards), 0
        self._place()

    def _place(self) -> None:
        columns = max(1, min(self.most, (self.width() + 10) // (self.least + 10), max(1, len(self.cards))))
        if columns == self._columns:
            return
        self._columns = columns
        for card in self.cards:
            self.box.removeWidget(card)
        for index, card in enumerate(self.cards):
            # An odd card at the end takes the whole row where two stand side by side.
            last = index == len(self.cards) - 1 and index % columns == 0 and columns == 2
            self.box.addWidget(card, index // columns, index % columns, 1, 2 if last else 1)
        for column in range(self.most):
            self.box.setColumnStretch(column, 1 if column < columns else 0)

    def minimumSizeHint(self):  # noqa: N802 - Qt name
        """Never wider than one card, so that the page can become narrow again."""
        widest = max((card.minimumSizeHint().width() for card in self.cards), default=0)
        return QSize(min(widest, self.least), super().minimumSizeHint().height())

    def resizeEvent(self, event):  # noqa: N802 - Qt name
        super().resizeEvent(event)
        self._place()


def choice(options, chosen: str, action: Callable[[str], None], owner: QWidget) -> tuple[QHBoxLayout, dict[str, QPushButton]]:
    row, group, buttons = QHBoxLayout(), QButtonGroup(owner), {}
    row.setSpacing(6)
    group.setExclusive(True)
    for key, label in options:
        button = QPushButton(tr(label))
        button.setCheckable(True)
        button.setChecked(key == chosen)
        button.setAutoDefault(False)
        bold = QFont(button.font())
        bold.setBold(True)                  # as it is written once chosen
        button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(button.text()) + 34)
        button.clicked.connect(lambda _checked=False, value=key: action(value))
        group.addButton(button)
        row.addWidget(button)
        buttons[key] = button
    row.addStretch(1)
    return row, buttons


def table(heads: list[str], name: str) -> QTableWidget:
    found = QTableWidget(0, len(heads))
    found.setHorizontalHeaderLabels(heads)
    configure_table(found)
    found.setAccessibleName(name)
    return found


def meters(card: ChartCard, heads: list[str], rows: list[tuple[str, float, str, list]]) -> None:
    """rows: name, value of the bar, its text, and the other columns of the table."""
    card.chart.set_rows([(name, value, text, None) for name, value, text, _cells in rows])
    card.fill_table(heads, [[tr(name), *cells] for name, _value, _text, cells in rows])


def counted(card: ChartCard, head: str, rows: list[dict]) -> None:
    meters(card, [head, "Count"], [(row["name"], row["count"], number(row["count"]), [number(row["count"])]) for row in rows])


# ------------------------------------------------------- one item, one list

class ItemDialog(QDialog):
    """One item with its plate and photo. Asked for once for each time it is opened."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Details")
        self.asked: tuple[str, int] | None = None
        box = QVBoxLayout(self)
        top = QHBoxLayout()
        self.what = heading("", 18)
        self.plate = heading("", 22)
        self.plate.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.plate.setAccessibleName("Plate")
        top.addWidget(self.what, 1)
        top.addWidget(self.plate)
        box.addLayout(top)
        self.photo = QLabel("")
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo.setAccessibleName("Photo of the car at the gate")
        box.addWidget(self.photo)
        self.facts = table(["What", "Value"], "Details")
        box.addWidget(self.facts, 1)
        self.often = heading("Every time in the last 30 days")
        self.openings = table(["When", "Gate", "Who", "Reason"], "Every time in the last 30 days")
        box.addWidget(self.often)
        box.addWidget(self.openings, 1)
        box.addWidget(muted("That you opened this item is written in the audit log."))
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.refusal = ErrorBox(self)
        box.insertWidget(0, self.refusal)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        box.addLayout(row)
        self.resize(720, 680)

    def look(self, kind: str, item: int) -> None:
        self._clear("Loading…")
        self.asked = (kind, item)
        run_task(self, lambda: api.get(f"/manager/items/{kind}/{item}"), lambda found, key=self.asked: self._show(found, key),
                 on_error=lambda message, exc, key=self.asked: self._failed(message, exc, key))
        self.open()

    def _failed(self, message: str, exc, key: tuple[str, int]) -> None:
        if key == self.asked:
            self._clear()
            self.refusal.show_message(message, exc=exc, retry=lambda: self.look(*key))

    def _clear(self, words: str = "") -> None:
        self.refusal.clear()
        self.what.setText(words)
        self.plate.setText("")
        self.photo.clear()
        self.photo.setText("")
        self.facts.setRowCount(0)
        self.openings.setRowCount(0)
        self.often.hide()
        self.openings.hide()

    def done(self, result: int) -> None:
        self.asked = None
        self._clear()               # a plate does not stay in a hidden window
        super().done(result)

    def _show(self, item: dict, key: tuple[str, int]) -> None:
        if key != self.asked:
            return                  # closed, or another one was opened meanwhile
        self.what.setText(f"{tr(item.get('title') or '')}: {tr(item.get('what') or '')}")
        self.plate.setText(item.get("plate") or "")
        picture = QPixmap()
        kind, _comma, data = str(item.get("photo") or "").partition(",")
        if kind == "data:image/jpeg;base64" and picture.loadFromData(base64.b64decode(data)):
            self.photo.setPixmap(picture.scaled(680, 300, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self.photo.setText("There is no photo of this.")
        visit = item.get("visit") or {}
        facts = [("When", item.get("when_label")), ("Gate", item.get("gate")), ("Who", item.get("who")), ("Method", item.get("method")),
                 ("Amount", item.get("amount_label")), ("Still owed", item.get("owed_label") if item.get("owed") else None),
                 ("Status", item.get("state")), ("Reason", item.get("reason")), ("Supervisor's note", item.get("note")),
                 ("Read by the camera as", item.get("read_as")), ("Reference", item.get("reference")), ("Cars", item.get("cars")),
                 ("From", item.get("from_label")), ("Until", item.get("until_label")), ("Entered", item.get("entry_label")),
                 ("Left the site", item.get("exit_label")), ("Stayed", visit.get("stay_label")),
                 ("Fee of the visit", visit.get("amount_label") if visit.get("amount_label") != item.get("amount_label") else None)]
        fill(self.facts, [(name, value) for name, value in facts if value])
        openings = item.get("openings") or []
        fill(self.openings, [(row.get("when_label"), row.get("gate"), row.get("who"), row.get("reason")) for row in openings])
        self.often.setVisible(bool(openings))
        self.openings.setVisible(bool(openings))


def fill(place: QTableWidget, rows: list[tuple], right: tuple[int, ...] = ()) -> None:
    place.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            text = "" if value is None else str(value)
            cell = QTableWidgetItem(text)
            cell.setToolTip(text)
            if c in right:
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            place.setItem(r, c, cell)
    place.resizeColumnsToContents()
    place.horizontalHeader().setStretchLastSection(False)
    place.horizontalHeader().setStretchLastSection(True)        # and the last one takes what is left


class ListDialog(QDialog):
    """The list behind a number, 50 at a time and without plates."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.kind, self.period, self.site, self.page = "", "today", 0, 1
        self.rows: list[dict] = []
        self.asked = ""
        self.item = ItemDialog(self)
        box = QVBoxLayout(self)
        self.title = heading("", 18)
        self.explain = muted()
        box.addWidget(self.title)
        box.addWidget(self.explain)
        self.periods = QWidget()
        row, self.period_buttons = choice(PERIODS, "today", self._set_period, self)
        row.setContentsMargins(0, 0, 0, 0)
        self.periods.setLayout(row)
        box.addWidget(self.periods)
        self.table = table(["What", "When", "Gate", "Who", "More", "Amount", "Status"], "List")
        self.table.itemSelectionChanged.connect(self._buttons)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self._look())
        self.panel = StatePanel(self.table, what="List")
        box.addWidget(self.panel, 1)
        self.note = muted("Opening an item shows its plate and photo, and your name is written in the audit log.")
        box.addWidget(self.note)
        row = QHBoxLayout()
        self.back = QPushButton("‹ Back")
        self.back.clicked.connect(lambda: self._turn(-1))
        self.next = QPushButton("Next ›")
        self.next.clicked.connect(lambda: self._turn(1))
        self.where = QLabel("")
        self.open_item = QPushButton("Open the selected item")
        self.open_item.clicked.connect(self._look)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for button in (self.back, self.next, close):
            button.setObjectName("secondary")
            button.setAutoDefault(False)
        for widget in (self.back, self.where, self.next):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.open_item)
        row.addWidget(close)
        box.addLayout(row)
        may = api.can("manager.plates")
        self.open_item.setVisible(may)
        self.note.setVisible(may)
        self.resize(980, 620)

    def show_list(self, kind: str, period: str, site: int) -> None:
        self.kind, self.period, self.site, self.page = kind, period, site, 1
        self.title.setText("")
        self.explain.setText("")
        self.load()
        self.open()

    def _set_period(self, period: str) -> None:
        self.period, self.page = period, 1
        self.load()

    def _turn(self, by: int) -> None:
        self.page = max(1, self.page + by)
        self.load()

    def load(self) -> None:
        self.rows = []
        self.table.setRowCount(0)
        self._buttons()
        self.panel.has_data = False                 # another list: the old rows do not belong under this title
        self.panel.show_loading()
        path = self.asked = "/manager/items?" + urlencode(
            {"kind": self.kind, "period": self.period, "page": self.page, **({"site": self.site} if self.site else {})})
        run_task(self, lambda: api.get(path, timeout=30), lambda found: self._show(found) if path == self.asked else None,
                 on_error=lambda message, exc: self.panel.show_error(exc or message, self.load) if path == self.asked else None)

    def _show(self, found: dict) -> None:
        self.rows = found.get("rows") or []
        self.panel.show_rows(self.rows, "Nothing here for this period.")
        title = tr(found.get("title") or "")
        self.setWindowTitle(title)
        self.title.setText(f"{title}: {number(found.get('total'))}")
        self.explain.setText(tr(found.get("explain") or "") + ("" if found.get("by_period") else " " + tr("As it stands now.")))
        self.periods.setVisible(bool(found.get("by_period")))
        for key, button in self.period_buttons.items():
            button.setChecked(key == self.period)
        self.page, pages = int(found.get("page") or 1), int(found.get("pages") or 1)
        self.where.setText(tr("Page {} of {}").format(number(self.page), number(pages)))
        self.back.setEnabled(self.page > 1)
        self.next.setEnabled(self.page < pages)
        lines = []
        for row in self.rows:
            more = [tr(row["method"]) if row.get("method") else "", tr("stayed {}").format(row["stay_label"]) if row.get("stay_label") else "",
                    tr(visitor(row["visitor"])) if row.get("visitor") not in (None, "CASUAL") else "",
                    f"{tr('Cars')}: {row['cars']}" if row.get("cars") else "", tr("from {}").format(row["from_label"]) if row.get("from_label") else ""]
            state = tr("Owes {}").format(row["owed_label"]) if row.get("owed") else row.get("state")
            lines.append((row.get("what"), row.get("when_label"), row.get("gate"), row.get("who"), " · ".join(part for part in more if part),
                          row.get("amount_label"), state))
        fill(self.table, lines or [("Nothing on this list.",)], (5,))
        self._buttons()

    def _selected(self) -> dict | None:
        index = self.table.currentRow() if self.table.selectedItems() else -1
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def _buttons(self) -> None:
        self.open_item.setEnabled(self._selected() is not None)

    def _look(self) -> None:
        row = self._selected()
        if row is not None and api.can("manager.plates"):
            self.item.look(self.kind, row["id"])


# --------------------------------------------------------------- the trends

class Trends(QWidget):
    """Day by day for 30 or 90 days, and when the site is busy."""

    def __init__(self, page: "ManagerPage"):
        super().__init__()
        self.page, self.days, self.asked = page, "30", ""
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        row, self.day_buttons = choice((("30", "30 days"), ("90", "90 days")), "30", self._set_days, self)
        box.addLayout(row)
        self.figures = {
            "week_money": Figure("Money, last 7 full days", "payments", page), "month_money": Figure("Money, last 30 full days", "payments", page),
            "week_entries": Figure("Entries, last 7 full days", "entries", page),
            "month_entries": Figure("Entries, last 30 full days", "entries", page)}
        box.addWidget(Grid(list(self.figures.values()), 200, 4))
        self.cards = {
            "line": ChartCard("Money per day", LineChart()), "entries_per_day": ChartCard("Entries per day", LineChart()),
            "average_stay": ChartCard("Average stay", LineChart(), "in hours"),
            "money_per_entry": ChartCard("Money per entry", LineChart(), "casual cars, without subscriptions"),
            "busy_hours": ChartCard("Busiest hours", ColumnChart()), "busy_days": ChartCard("Busiest days", ColumnChart()),
            "inside_by_hour": ChartCard("Cars inside by hour", ColumnChart()), "visitors": ChartCard("Who parked", MeterList())}
        box.addWidget(Grid(list(self.cards.values()), 460, 2))
        box.addWidget(heading("Subscriptions", 18))
        self.accounts = {
            "income": Figure("Subscription income", "subscription_income", page),
            **{name: Figure(caption, f"subscriptions_{name}", page, "" if name == "new" else f"subscriptions_{name}", True)
               for name, caption in SUBSCRIPTIONS}}
        box.addWidget(Grid(list(self.accounts.values()), 170, 5))
        box.addStretch(1)

    def _set_days(self, days: str) -> None:
        self.days = days
        self.load()

    def load(self) -> None:
        site = self.page.site
        path = self.asked = "/manager/trends?" + urlencode({"days": self.days, **({"site": site} if site else {})})
        run_task(self, lambda: api.get(path, timeout=60), lambda found: self._show(found) if path == self.asked else None,
                 on_error=lambda message, exc: self.page.failed(message, exc) if path == self.asked else None)

    def _show(self, found: dict) -> None:
        self.page.arrived(found)
        currency, cards, busy = found.get("currency") or "", self.cards, found["busy"]
        money = lambda value: money_label(value, currency)  # noqa: E731
        for span, before in (("week", "the 7 days before"), ("month", "the 30 days before")):
            part = found[span]
            self.figures[f"{span}_money"].show_number(part["money"]["label"], *compared(part["money"].get("before"), before, good=True))
            self.figures[f"{span}_entries"].show_number(number(part["entries"]["value"]), *compared(part["entries"], before))
        days = found["labels"]
        daily(cards["line"], "Money collected", days, found["money"], money, found["unusual"])
        daily(cards["entries_per_day"], "Entries", days, found["entries"], number)
        daily(cards["average_stay"], "Average stay", days, [None if value is None else value / 3600 for value in found["average_stay"]],
              lambda value: stay(round(value * 3600)))
        daily(cards["money_per_entry"], "Money per entry", days, found["money_per_entry"], money)
        hours = [f"{value:02d}" for value in range(24)]
        spans = [f"{hour(value)} – {hour(value + 1)}" for value in range(24)]
        columns(cards["busy_hours"], "Entries", hours, busy["hours"], spans)
        peak = busy["peak_hour"]
        cards["busy_hours"].set_extra("" if peak is None else tr("Most entries between {} and {}.").format(hour(peak), hour(peak + 1)))
        names = [tr(row["name"]) for row in busy["weekdays"]]
        columns(cards["busy_days"], "Entries", [name[:3] if i18n.current() == "en" else name for name in names],
                [row["entries"] for row in busy["weekdays"]], names)
        cards["busy_days"].set_extra(tr("{} is the busiest.").format(tr(busy["peak_day"])) if busy["peak_day"] else "")
        columns(cards["inside_by_hour"], "Cars inside", hours, busy["inside_by_hour"], spans)
        full = busy["usually_full_hours"]
        cards["inside_by_hour"].set_extra(
            tr("Set “Parking spaces” under Settings, Site to see how full the site is.") if full is None
            else (tr("Of {} spaces. Usually 90% full or more at {}.").format(number(busy["capacity"]), ", ".join(map(hour, full))) if full
                  else tr("Of {} spaces. Usually never 90% full.").format(number(busy["capacity"]))))
        show_visitors(cards["visitors"], found["visitors"])
        accounts = found["subscriptions"]
        self.accounts["income"].show_number(accounts["income"]["label"])
        for name, _caption in SUBSCRIPTIONS:
            self.accounts[name].show_number(number(accounts[name]), tr("in the last 30 days") if name == "ended" else "")
        explain(self, found.get("help") or {})


SUBSCRIPTIONS = (("active", "Active subscriptions"), ("new", "New subscriptions"), ("ending", "Ending in 14 days"), ("ended", "Ended without renewal"))


def daily(card: ChartCard, name: str, days: list[str], values: list, words: Callable[[Any], str], marks: list[bool] | None = None) -> None:
    long = [long_day(iso) for iso in days]
    card.chart.set_data(ChartData([day(iso) for iso in days], [Series(name, values, 1, format=words)], long, marks or [], UNUSUAL if marks else ""))
    rows = [[long[i], "—" if value is None else words(value)] + ([tr("Yes") if marks[i] else ""] if marks else []) for i, value in enumerate(values)]
    card.fill_table(["Day", name] + (["Unusual"] if marks else []), rows)
    if marks:
        card.set_extra(tr("○ More than 30% away from the usual for that weekday. The last day is today, so far."))


def columns(card: ChartCard, name: str, labels: list[str], values: list, long: list[str]) -> None:
    card.chart.set_data(ChartData(labels, [Series(name, values, 1)], long))
    card.fill_table(["Time", name], [[long[i], f"{value:,}"] for i, value in enumerate(values)])


def show_visitors(card: ChartCard, rows: list[dict]) -> None:
    meters(card, ["Kind", "Entries"], [(visitor(row["kind"]), row["count"], number(row["count"]), [number(row["count"])]) for row in rows if row["count"]])


def explain(place: QWidget, help_texts: dict[str, str]) -> None:
    """What each number counts, as help on the number itself."""
    for tile in place.findChildren(Figure):
        tile.setToolTip(tr(help_texts.get(tile.help, "")))
    for name, card in getattr(place, "cards", {}).items():
        text = tr(help_texts.get(name, ""))
        card.setToolTip(text)
        card.title.setToolTip(text)


# ----------------------------------------------------------------- the page

class ManagerPage(QWidget):
    def __init__(self):
        super().__init__()
        self.period, self.site = "today", 0
        self.data: dict = {}
        self.asked = ""
        self.list: ListDialog | None = None
        box = QVBoxLayout(self)
        box.setSpacing(10)

        top = QHBoxLayout()
        self.sign = heading("", 22)
        self.sign.setWordWrap(False)
        self.sentence = heading("Loading…", 20)
        self.as_of = QLabel("")
        self.as_of.setObjectName("muted")
        self.reload = QPushButton("Refresh")
        self.reload.setObjectName("secondary")
        self.reload.clicked.connect(self.refresh)
        top.addWidget(self.sign)
        top.addWidget(self.sentence, 1)
        top.addWidget(self.as_of)
        top.addWidget(self.reload)
        box.addLayout(top)
        self.stale = QLabel("")
        self.stale.setWordWrap(True)
        self.stale.hide()
        box.addWidget(self.stale)

        row, self.view_buttons = choice((("now", "Overview"), ("trends", "Trends")), "now", self.show_view, self)
        self.site_box = QComboBox()
        self.site_box.setAccessibleName("Site")
        self.site_box.addItem("All sites", 0)
        self.site_box.currentIndexChanged.connect(self._set_site)
        self.site_box.hide()                 # only where there is something to choose
        row.addWidget(self.site_box)
        box.addLayout(row)
        # Shown one at a time. Not a stacked widget: that keeps the height of the taller one.
        self.overview, self.trends = self._overview(), Trends(self)
        self.trends.hide()
        views = QWidget()
        inner = QVBoxLayout(views)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.overview)
        inner.addWidget(self.trends)
        inner.addStretch(1)
        self.panel = StatePanel(views, what="Manager")
        box.addWidget(self.panel, 1)

        self._auto = PageTimer(self, REFRESH_MS, lambda: self.refresh() if self.isVisible() else None)
        self._auto.start()

    # ---- building --------------------------------------------------------
    def _overview(self) -> QWidget:
        place = QWidget()
        box = QVBoxLayout(place)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        self.needs = QFrame()
        self.needs.setObjectName("card")
        inner = QVBoxLayout(self.needs)
        inner.setContentsMargins(6, 8, 6, 8)
        inner.setSpacing(2)
        title = heading("Needs your attention")
        title.setContentsMargins(8, 0, 0, 0)
        inner.addWidget(title)
        self.lines = QVBoxLayout()
        self.lines.setSpacing(0)
        inner.addLayout(self.lines)
        self.show_all = QPushButton("")
        self.show_all.setObjectName("secondary")
        self.show_all.setCheckable(True)
        self.show_all.toggled.connect(self._show_lines)
        inner.addWidget(self.show_all, 0, Qt.AlignmentFlag.AlignLeft)
        self.needs.hide()
        box.addWidget(self.needs)

        money = QFrame()
        money.setObjectName("card")
        inner = QVBoxLayout(money)
        inner.setContentsMargins(12, 10, 12, 12)
        self.today = Figure("Money today", "today", self, "payments", True)
        self.today.value.setStyleSheet("font-size:32px;font-weight:700")
        self.usual = muted()
        self.today.layout().insertWidget(3, self.usual)
        inner.addWidget(self.today)
        self.tiles = {
            "week": Figure("This week", "week", self, "payments", span="week"), "month": Figure("This month", "month", self, "payments", span="month"),
            "at_risk": Figure("Cash at risk", "at_risk", self), "last_close": Figure("Last daily close", "last_close", self)}
        inner.addWidget(Grid(list(self.tiles.values()), 180, 2))
        self.line = ChartCard("Money, last 30 days", LineChart())
        box.addWidget(Grid([money, self.line], 460, 2))

        self.held = ChartCard("Cash not yet counted and approved", MeterList())
        self.site_cards = Grid([], 320, 3)
        box.addWidget(self.site_cards)
        box.addWidget(self.held)

        box.addWidget(heading("The business", 18))
        row, self.period_buttons = choice(PERIODS, self.period, self.set_period, self)
        box.addLayout(row)
        made = lambda name, caption, kind="", key="", now=False: self.tiles.update({name: Figure(caption, key or kind, self, kind, now)})  # noqa: E731
        made("collected", "Collected", "payments")
        made("entries", "Entries", "entries")
        made("exits", "Exits", "exits")
        made("stay", "Average stay", key="average_stay")
        made("failed", "Failed payments", "failed")
        made("reversed", "Money taken back", "reversed")
        made("subscription_income", "Subscription income", key="subscription_income")
        for name, caption in SUBSCRIPTIONS:
            made(name, caption, f"subscriptions_{name}", now=name != "new")
        made("ticket_exits", "Exits by ticket", "ticket_exits")
        business = list(self.tiles)[4:]
        box.addWidget(Grid([self.tiles[name] for name in business], 190, 6))
        self.cards = {
            "line": self.line, "at_risk": self.held,
            "gates": ChartCard("Entries and exits by gate", MeterList()), "visitors": ChartCard("Who parked", MeterList()),
            "decisions": ChartCard("Gate decisions", MeterList()), "methods": ChartCard("By payment method", MeterList()),
            "taken_by": ChartCard("By who took it", MeterList()), "money_gates": ChartCard("Money by entry gate", MeterList())}
        box.addWidget(Grid(list(self.cards.values())[2:], 460, 2))

        box.addWidget(heading("Where money could leak", 18))
        self.estimate = muted()
        box.addWidget(self.estimate)
        made("free", "Free exits", "free")
        made("manual", "Opened by hand", "manual")
        made("unpaid", "Unpaid exits", "unpaid")
        box.addWidget(Grid([self.tiles[name] for name in ("free", "manual", "unpaid")], 250, 3))
        self.cards.update({
            "by_person": ChartCard("Opened by hand, by person", MeterList()), "by_reason": ChartCard("Opened by hand, by reason", MeterList()),
            "leaks_by_hour": ChartCard("Leaks by hour of the day", ColumnChart(), "free, by hand and unpaid together"),
            "leaks_by_gate": ChartCard("Leaks by gate", MeterList(), "free, by hand, unpaid"),
            "plate_reading": ChartCard("Plates corrected by a person", MeterList())})
        self.corrections = QPushButton("Open the list")
        self.corrections.setObjectName("secondary")
        self.corrections.clicked.connect(lambda: self.open_list("corrections", self.period))
        self.cards["plate_reading"].layout().addWidget(self.corrections, 0, Qt.AlignmentFlag.AlignLeft)
        box.addWidget(Grid(list(self.cards.values())[8:], 460, 2))
        box.addStretch(1)
        return place

    # ---- choosing --------------------------------------------------------
    def show_view(self, name: str) -> None:
        self.view_buttons[name].setChecked(True)
        self.overview.setVisible(name == "now")
        self.trends.setVisible(name == "trends")
        if name == "trends":
            self.trends.load()

    def set_period(self, period: str) -> None:
        self.period = period
        self.refresh()

    def _set_site(self, _index: int) -> None:
        self.site = int(self.site_box.currentData() or 0)
        self.refresh()

    def open_list(self, kind: str, period: str) -> None:
        if self.list is None:
            self.list = ListDialog(self)
        self.list.show_list(kind, period, self.site)

    def _go(self, line: dict) -> None:
        link = line.get("link") or {}
        if link.get("page") == "items":
            self.open_list(link.get("kind") or "", "today")
            return
        card = next((card for card in self.site_cards.cards if card.property("site") == link.get("site")), None)
        place = self.parentWidget()
        while place is not None and not isinstance(place, QScrollArea):
            place = place.parentWidget()
        if card is not None and place is not None:
            place.ensureWidgetVisible(card)

    # ---- loading ---------------------------------------------------------
    def showEvent(self, event):  # noqa: N802 - Qt name
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        self.panel.show_loading()
        path = self.asked = "/manager/summary?" + urlencode({"period": self.period, **({"site": self.site} if self.site else {})})
        run_task(self, lambda: api.get(path, timeout=60), lambda found: self._show(found) if path == self.asked else None,
                 on_error=lambda message, exc: self.failed(message, exc) if path == self.asked else None)
        if not self.trends.isHidden():
            self.trends.load()

    def failed(self, message: str, exc=None) -> None:
        """The old numbers stay, with their time, and it is said that they are old."""
        self.panel.show_error(exc or message, self.refresh)
        if not self.data:
            self.sentence.setText("There are no numbers yet.")

    def arrived(self, found: dict) -> None:
        self.panel.show_ready()
        self.as_of.setText(tr("Data as of {}").format(found.get("as_of") or "—"))

    # ---- showing ---------------------------------------------------------
    def _show(self, found: dict) -> None:
        self.data = found
        self.arrived(found)
        sign, word, colour = LEVELS.get(found["status"]["level"], LEVELS["attention"])
        self.sign.setText(sign)
        self.sign.setAccessibleName(word)
        self.sign.setStyleSheet(f"font-size:22px;font-weight:700;color:{state_colour(colour)}")
        self.sentence.setText(said(found["status"]["text"]))
        coloured(self.stale, "\n".join(f"⚠ {said(text)}" for text in found["stale"]), "warning")
        sites = found["all_sites"]
        if self.site_box.count() != len(sites) + 1:
            self.site_box.blockSignals(True)
            while self.site_box.count() > 1:
                self.site_box.removeItem(1)
            for row in sites:
                self.site_box.addItem(row["name"], row["id"])
            self.site_box.setCurrentIndex(max(0, self.site_box.findData(self.site)))
            self.site_box.blockSignals(False)
        self.site_box.setVisible(len(sites) > 1)
        self._show_lines()
        self._show_money(found)
        self.site_cards.fill([self._site(card, found.get("help") or {}) for card in found["sites"]])
        self._show_business(found)
        self._show_leaks(found["leaks"])
        explain(self, found.get("help") or {})

    def _show_lines(self, *_checked) -> None:
        rows = self.data.get("attention") or []
        while self.lines.count():
            old = self.lines.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for row in rows if self.show_all.isChecked() else rows[:FIRST_LINES]:
            self.lines.addWidget(Line(row, lambda line=row: self._go(line)))
        self.show_all.setText(tr("Show fewer") if self.show_all.isChecked() else tr("Show all {}").format(len(rows)))
        self.show_all.setVisible(len(rows) > FIRST_LINES)
        self.needs.setVisible(bool(rows))

    def _show_money(self, found: dict) -> None:
        cash, currency, tiles = found["money"], found.get("currency") or "", self.tiles
        now = cash["today"]
        self.today.show_number(now["label"], *compared(now["yesterday"], "yesterday by now", "Nothing yesterday by this time", good=True))
        coloured(self.usual, *compared(now["usual"], "usual for this weekday", "Usual for this weekday: known after four weeks", good=True))
        for name, before, none in (("week", "last week by now", "Nothing last week by now"), ("month", "last month by now", "Nothing last month by now")):
            tiles[name].show_number(cash[name]["label"], *compared(cash[name]["before"], before, none, good=True))
        tiles["at_risk"].show_number(cash["at_risk"]["label"], tr("Not yet counted and approved"))
        close = cash["last_close"]
        tiles["last_close"].show_number(difference_text(close["difference"]["value"], currency) if close else tr("None yet"),
                                        f"{close['name']}, {close['when_label']}" if close else tr("No count was approved"),
                                        "bad" if close and close["difference"]["value"] else "")
        line = found["line"]
        daily(self.line, "Money collected", line["days"], line["amounts"], lambda value: money_label(value, currency), line["unusual"])
        held = cash["at_risk"]["held"]
        meters(self.held, ["Who", "Payments", "Since", "Amount", "Counted, waits for approval"],
               [(row["name"], row["value"], row["label"],
                 [number(row["count"]), (row.get("since_label") or "") + ("" if row["counted_before"] else f" ({tr('never counted; last 30 days')})"),
                  row["label"], (row["waiting"] or {}).get("label", "")]) for row in held])
        self.held.setVisible(bool(held))

    def _site(self, card: dict, help_texts: dict) -> QWidget:
        place = QFrame()
        place.setObjectName("card")
        place.setProperty("site", card["id"])
        box = QVBoxLayout(place)
        box.setContentsMargins(12, 10, 12, 12)
        sign, word, colour = LEVELS.get(card["status"], LEVELS["attention"])
        top = QHBoxLayout()
        top.addWidget(heading(card["name"]), 1)
        state = QLabel(f"{sign} {tr(word)}")
        state.setStyleSheet(f"font-weight:700;color:{state_colour(colour)}")
        state.setToolTip(tr(help_texts.get("status", "")))
        top.addWidget(state)
        box.addLayout(top)
        reasons = QLabel("\n".join(said(text) for text in card["reasons"]) or said(card["reason"]))
        reasons.setWordWrap(True)
        box.addWidget(reasons)
        inside = Figure("Cars inside", "inside", self, "inside", True)
        full = card["full_percent"]
        inside.show_number(number(card["inside"]), "" if full is None else tr("of {} spaces, {}% full").format(number(card["capacity"]), full),
                           "warning" if (full or 0) >= 90 else "")
        unpaid = Figure("Unpaid and inside", "unpaid_inside", self, "unpaid_inside", True)
        unpaid.show_number(number(card["unpaid_inside"]), tr("May still pay"))
        for tile, kind in ((inside, "inside"), (unpaid, "unpaid_inside")):
            tile.opens(lambda name=kind, site=card["id"]: self._open_of_site(name, site))
        row = QHBoxLayout()
        row.addWidget(inside)
        row.addWidget(unpaid)
        box.addLayout(row)
        box.addStretch(1)
        return place

    def _open_of_site(self, kind: str, site: int) -> None:
        if self.list is None:
            self.list = ListDialog(self)
        self.list.show_list(kind, "today", site)

    def _show_business(self, found: dict) -> None:
        taken, traffic, tiles, cards = found["money"]["period"], found["traffic"], self.tiles, self.cards
        before = "the period before"
        tiles["collected"].show_number(taken["label"], *compared(taken["before"], before, good=True))
        tiles["entries"].show_number(number(traffic["entries"]["value"]), *compared(traffic["entries"], before))
        closed = traffic["exits"]["by_supervisor"]
        tiles["exits"].show_number(number(traffic["exits"]["value"]),
                                   tr("{} closed by a supervisor").format(number(closed)) if closed else tr("None closed by a supervisor"))
        staying = traffic["average_stay"]
        tiles["stay"].show_number(staying["label"] or "—", *(compared(staying, before) if staying["value"] is not None else (tr("No exits"), "")))
        tiles["failed"].show_number(number(taken["failed"]))
        tiles["reversed"].show_number(taken["reversed"]["label"], tr("{} payments").format(number(taken["reversed"]["count"])))
        tiles["subscription_income"].show_number(taken["subscriptions"]["label"], tr("Part of the money collected"))
        for name, _caption in SUBSCRIPTIONS:
            tiles[name].show_number(number(found["subscriptions"][name]), tr("in the last 30 days") if name == "ended" else "")
        tiles["ticket_exits"].show_number(number(sum(row["count"] for row in found["leaks"]["ticket_exits"])))

        gates = traffic["gates"]
        cards["gates"].chart.set_rows([(f"{tr(row['name'])}, {tr(word).lower()}", row[key], number(row[key]), slot)
                                       for row in gates for key, word, slot in (("entries", "Entries", 1), ("exits", "Exits", 2))])
        cards["gates"].fill_table(["Gate", "Entries", "Exits"], [[tr(row["name"]), number(row["entries"]), number(row["exits"])] for row in gates])
        cards["gates"].set_extra(tr("All gates: {} in, {} out").format(number(sum(row["entries"] for row in gates)), number(sum(row["exits"] for row in gates))))
        show_visitors(cards["visitors"], traffic["visitors"])
        decisions = traffic["decisions"]
        meters(cards["decisions"], ["Decision", "Count"], [
            (word, decisions[key], number(decisions[key]), [number(decisions[key])]) for key, word in (
                ("opened_automatically", "Opened automatically"), ("opened_by_operator", "Opened by an operator"),
                ("held", "Held (not paid, no receipt…)"), ("commands_failed", "Barrier commands failed"))])
        for name, rows, head in (("methods", taken["methods"], "Method"), ("taken_by", taken["taken_by"], "Taken by"), ("money_gates", taken["gates"], "Gate")):
            meters(cards[name], [head, "Payments", "Amount"],
                   [(row["name"], row["value"], f"{row['label']} · {number(row['count'])}", [number(row["count"]), row["label"]]) for row in rows])

    def _show_leaks(self, leaks: dict) -> None:
        self.estimate.setText(tr(leaks["estimate_note"]))
        tiles, cards = self.tiles, self.cards

        def guess(way: dict, words: str) -> str:
            if not way["without_amount"]:
                return ""
            text = tr(words).format(number(way["without_amount"]))
            return text + (", " + tr("estimate {}").format(way["estimate"]["label"]) if (way["estimate"] or {}).get("value") else "")

        free, manual, unpaid = leaks["free"], leaks["manual"], leaks["unpaid"]
        tiles["free"].show_number(number(free["count"]), guess(free, "{} stayed past the free time") or tr("All within the free time"))
        tiles["manual"].show_number(number(manual["count"]), "; ".join(part for part in (
            tr("Owed: {}").format(manual["owed"]["label"]), guess(manual, "{} without an amount")) if part))
        tiles["unpaid"].show_number(number(unpaid["count"]), tr("Owed: {}").format(unpaid["owed"]["label"]))
        counted(cards["by_person"], "Person", leaks["by_person"])
        counted(cards["by_reason"], "Reason", leaks["by_reason"])
        ways = (("free", "Free exits"), ("manual", "Opened by hand"), ("unpaid", "Unpaid exits"))
        parts = [leaks["by_hour"][key] for key, _word in ways]
        cards["leaks_by_hour"].chart.set_data(ChartData([f"{value:02d}" for value in range(24)], [Series("Leaks", [sum(row) for row in zip(*parts)], 1)],
                                                        [f"{hour(value)} – {hour(value + 1)}" for value in range(24)]))
        cards["leaks_by_hour"].fill_table(["Time", *(word for _key, word in ways)], [[hour(at), *row] for at, row in enumerate(zip(*parts))])
        meters(cards["leaks_by_gate"], ["Gate", *(word for _key, word in ways)],
               [(row["name"], row["free"] + row["manual"] + row["unpaid"], f"{row['free']} · {row['manual']} · {row['unpaid']}",
                 [row["free"], row["manual"], row["unpaid"]]) for row in leaks["by_gate"]])
        reads = leaks["plate_reading"]
        meters(cards["plate_reading"], ["Gate", "Reads", "Corrected", "%"],
               [(row["name"], row["percent"], f"{row['percent']}% · {number(row['corrected'])} / {number(row['reads'])}",
                 [number(row["reads"]), number(row["corrected"]), row["percent"]]) for row in reads])
        cards["plate_reading"].set_extra(tr("Many corrections at one gate can mean a dirty or moved camera.") if reads else "")
