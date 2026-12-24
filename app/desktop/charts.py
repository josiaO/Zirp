"""Small native charts for the dashboard, drawn with QPainter (no QtCharts).

Follows one set of rules on every chart:
- one value axis, recessive grid, values in text colours (never series colour);
- categorical colours in a fixed order (blue, then orange), stepped for the
  light or dark appearance; checked for colour-blind separation;
- thin columns with 4 px rounded tops anchored to the baseline and a 2 px gap;
- a legend whenever there are two series, a tooltip on hover, and every chart
  card can switch to a table of the same numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QTableWidget,
    QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)

from . import i18n

# Categorical slots 1-2 (light, dark). Validated as a pair: CVD dE 26.6 light,
# normal-vision dE 35.2; orange is < 3:1 on white, so every chart has a legend,
# hover values and a table view.
SERIES = {1: ("#257de0", "#338ced"), 2: ("#f47230", "#e76624")}
GOOD, WARNING, CRITICAL = "#0aac23", "#fbb315", "#dc3c3d"


def is_dark(widget: QWidget) -> bool:
    return widget.palette().window().color().lightness() < 128


def series_colour(widget: QWidget, slot: int) -> QColor:
    light, dark = SERIES.get(slot, SERIES[1])
    return QColor(dark if is_dark(widget) else light)


def text_colour(widget: QWidget, muted: bool = False) -> QColor:
    colour = QColor(widget.palette().windowText().color())
    if muted:
        colour.setAlphaF(0.62)
    return colour


def grid_colour(widget: QWidget) -> QColor:
    colour = QColor(widget.palette().windowText().color())
    colour.setAlphaF(0.12)
    return colour


def nice_max(value: float) -> float:
    """A round top for the value axis (1, 2, 2.5, 5 × 10^n)."""
    if value <= 0:
        return 1.0
    power = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * power:
            return step * power
    return 10 * power


def short_number(value: float) -> str:
    value = float(value or 0)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= limit:
            text = f"{value / limit:.1f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}"
    return f"{value:,.0f}" if value == int(value) else f"{value:,.1f}"


@dataclass
class Series:
    name: str
    values: list
    slot: int = 1
    unit: str = ""
    format: object = None   # callable(value) -> str for tooltips and tables

    def text(self, value) -> str:
        if value is None:
            return "—"
        if callable(self.format):
            return self.format(value)
        return f"{short_number(value)}{(' ' + self.unit) if self.unit else ''}"


@dataclass
class ChartData:
    labels: list[str] = field(default_factory=list)
    series: list[Series] = field(default_factory=list)
    names: list[str] = field(default_factory=list)      # the label in full, for the hover text
    marks: list[bool] = field(default_factory=list)     # points of a line to ring, and what the ring means
    mark_text: str = ""


class _PlotBase(QWidget):
    """Shared axis, grid, legend and hover handling."""

    LEFT, TOP, RIGHT, BOTTOM = 44, 26, 8, 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = ChartData()
        self.hover = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self):  # noqa: N802 - Qt name
        return QSize(420, 210)

    def set_data(self, data: ChartData):
        self.data = data
        self.hover = -1
        self.setAccessibleDescription(self.describe())
        self.update()

    def describe(self) -> str:
        parts = []
        for s in self.data.series:
            total = sum(v for v in s.values if v is not None)
            parts.append(f"{i18n.tr(s.name)}: {s.text(total)}")
        return "; ".join(parts)

    def plot_rect(self) -> QRectF:
        return QRectF(self.LEFT, self.TOP, max(10, self.width() - self.LEFT - self.RIGHT),
                      max(10, self.height() - self.TOP - self.BOTTOM))

    def top_value(self) -> float:
        values = [v for s in self.data.series for v in s.values if v is not None]
        return nice_max(max(values) if values else 0)

    def y_of(self, value: float, rect: QRectF, top: float) -> float:
        return rect.bottom() - (float(value) / top) * rect.height()

    def paint_frame(self, painter: QPainter, rect: QRectF, top: float):
        painter.setFont(self.font())
        metrics = painter.fontMetrics()
        # Legend at the top left: only when two or more series.
        if len(self.data.series) > 1:
            x = rect.left()
            for s in self.data.series:
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(series_colour(self, s.slot))
                painter.drawRoundedRect(QRectF(x, 8, 10, 10), 2, 2)
                painter.setPen(text_colour(self))
                name = i18n.tr(s.name)
                painter.drawText(QPointF(x + 14, 17), name)
                x += 14 + metrics.horizontalAdvance(name) + 16
        # Four recessive grid lines with their values.
        for i in range(5):
            value = top * i / 4
            y = self.y_of(value, rect, top)
            painter.setPen(QPen(grid_colour(self), 1))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(text_colour(self, muted=True))
            painter.drawText(QRectF(0, y - 8, self.LEFT - 6, 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, short_number(value))
        # Category labels, thinned so they never collide.
        count = len(self.data.labels)
        if count:
            slot = rect.width() / count
            widest = max(metrics.horizontalAdvance(label) for label in self.data.labels) + 8
            every = max(1, math.ceil(widest / max(slot, 1)))
            painter.setPen(text_colour(self, muted=True))
            for i, label in enumerate(self.data.labels):
                if i % every:
                    continue
                cx = rect.left() + slot * (i + 0.5)
                painter.drawText(QRectF(cx - widest / 2, rect.bottom() + 3, widest, self.BOTTOM - 3),
                                 Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, label)

    def index_at(self, x: float) -> int:
        rect = self.plot_rect()
        count = len(self.data.labels)
        if not count or x < rect.left() or x > rect.right():
            return -1
        return min(count - 1, int((x - rect.left()) / (rect.width() / count)))

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt name
        index = self.index_at(event.position().x())
        if index != self.hover:
            self.hover = index
            self.update()
        if index >= 0:
            lines = [f"<b>{(self.data.names or self.data.labels)[index]}</b>"]
            for s in self.data.series:
                value = s.values[index] if index < len(s.values) else None
                lines.append(f"{i18n.tr(s.name)}: {s.text(value)}")
            if index < len(self.data.marks) and self.data.marks[index]:
                lines.append(i18n.tr(self.data.mark_text))
            QToolTip.showText(event.globalPosition().toPoint(), "<br>".join(lines), self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, event):  # noqa: N802 - Qt name
        self.hover = -1
        self.update()
        super().leaveEvent(event)


class ColumnChart(_PlotBase):
    """Columns per hour or day; two series side by side (grouped)."""

    def paintEvent(self, _event):  # noqa: N802 - Qt name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.plot_rect()
        top = self.top_value()
        self.paint_frame(painter, rect, top)
        count = len(self.data.labels)
        if not count or not self.data.series:
            return
        slot = rect.width() / count
        if 0 <= self.hover < count:
            hover_bg = grid_colour(self); hover_bg.setAlphaF(0.08)
            painter.fillRect(QRectF(rect.left() + slot * self.hover, rect.top(), slot, rect.height()), hover_bg)
        groups = len(self.data.series)
        inner = max(2.0, slot * 0.72)
        gap = 2.0 if groups > 1 else 0.0
        width = max(1.5, (inner - gap * (groups - 1)) / groups)
        for g, s in enumerate(self.data.series):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(series_colour(self, s.slot))
            for i, value in enumerate(s.values[:count]):
                if not value:
                    continue
                x = rect.left() + slot * i + (slot - inner) / 2 + g * (width + gap)
                y = self.y_of(value, rect, top)
                height = rect.bottom() - y
                radius = min(4.0, width / 2, height)
                path = QPainterPath()
                path.moveTo(x, rect.bottom())
                path.lineTo(x, y + radius)
                path.quadTo(x, y, x + radius, y)
                path.lineTo(x + width - radius, y)
                path.quadTo(x + width, y, x + width, y + radius)
                path.lineTo(x + width, rect.bottom())
                path.closeSubpath()
                painter.drawPath(path)


class LineChart(_PlotBase):
    """One series over time with a light area under it; gaps where there is no value."""

    def paintEvent(self, _event):  # noqa: N802 - Qt name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.plot_rect()
        top = self.top_value()
        self.paint_frame(painter, rect, top)
        count = len(self.data.labels)
        if not count or not self.data.series:
            return
        slot = rect.width() / count
        s = self.data.series[0]
        colour = series_colour(self, s.slot)
        points = [
            (i, QPointF(rect.left() + slot * (i + 0.5), self.y_of(v, rect, top)))
            for i, v in enumerate(s.values[:count]) if v is not None
        ]
        if not points:
            return
        runs, run = [], [points[0]]
        for previous, current in zip(points, points[1:]):
            if current[0] == previous[0] + 1:
                run.append(current)
            else:
                runs.append(run); run = [current]
        runs.append(run)
        area = QColor(colour); area.setAlphaF(0.14)
        for run in runs:
            path = QPainterPath(run[0][1])
            for _i, point in run[1:]:
                path.lineTo(point)
            fill = QPainterPath(path)
            fill.lineTo(run[-1][1].x(), rect.bottom()); fill.lineTo(run[0][1].x(), rect.bottom()); fill.closeSubpath()
            painter.fillPath(fill, area)
            painter.setPen(QPen(colour, 2)); painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        painter.setPen(QPen(text_colour(self), 1.5)); painter.setBrush(self.palette().base())
        for i, point in points:
            if i < len(self.data.marks) and self.data.marks[i]:
                painter.drawEllipse(point, 4, 4)
        if 0 <= self.hover < count:
            x = rect.left() + slot * (self.hover + 0.5)
            painter.setPen(QPen(grid_colour(self), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            for i, point in points:
                if i == self.hover:
                    painter.setPen(QPen(self.palette().base().color(), 2)); painter.setBrush(colour)
                    painter.drawEllipse(point, 4.5, 4.5)
        # The latest value, labelled at the end of the line.
        i, last = points[-1]
        painter.setPen(text_colour(self))
        label = s.text(s.values[i])
        painter.drawText(QRectF(last.x() - 80, last.y() - 20, 76, 16),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, label)


class MeterList(QWidget):
    """Ranked rows: name, a bar against the largest (or a given whole), the figure."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[tuple[str, float, str, str | int | None]] = []
        self.whole: float | None = None
        self.setMinimumHeight(60)

    def set_rows(self, rows, whole: float | None = None):
        """rows: (name, value, figure text, optional status colour or number of a series colour)."""
        self.rows = list(rows)
        self.whole = whole
        self.setMinimumHeight(max(60, 30 * len(self.rows) + 8))
        self.setAccessibleDescription("; ".join(f"{i18n.tr(n)}: {t}" for n, _v, t, _c in self.rows))
        self.updateGeometry(); self.update()

    def sizeHint(self):  # noqa: N802 - Qt name
        return QSize(320, max(60, 30 * len(self.rows) + 8))

    def paintEvent(self, _event):  # noqa: N802 - Qt name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = painter.fontMetrics()
        if not self.rows:
            painter.setPen(text_colour(self, muted=True))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, i18n.tr("Nothing in this period."))
            return
        names = [i18n.tr(n) for n, *_ in self.rows]
        name_w = min(self.width() * 0.4, max(metrics.horizontalAdvance(n) for n in names) + 12)
        figure_w = min(self.width() * 0.35, max(metrics.horizontalAdvance(t) for _n, _v, t, _c in self.rows) + 12)
        bar_w = max(20.0, self.width() - name_w - figure_w)
        largest = self.whole or max((v for _n, v, _t, _c in self.rows), default=0) or 1
        for i, (name, value, figure, colour) in enumerate(self.rows):
            y = 4 + i * 30
            painter.setPen(text_colour(self))
            painter.drawText(QRectF(0, y, name_w - 8, 24), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             metrics.elidedText(names[i], Qt.TextElideMode.ElideRight, int(name_w - 8)))
            track = QRectF(name_w, y + 7, bar_w, 10)
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(grid_colour(self))
            painter.drawRoundedRect(track, 4, 4)
            filled = QRectF(track.left(), track.top(), max(0.0, track.width() * min(1.0, value / largest)), track.height())
            if filled.width() > 0:
                painter.setBrush(QColor(colour) if isinstance(colour, str) else series_colour(self, colour or 1))
                painter.drawRoundedRect(filled, 4, 4)
            painter.setPen(text_colour(self))
            painter.drawText(QRectF(name_w + bar_w + 8, y, figure_w - 8, 24),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, figure)


class StatTile(QFrame):
    """A headline figure, what it is, and how it compares with the period before."""

    def __init__(self, caption: str, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        box = QVBoxLayout(self); box.setContentsMargins(12, 8, 12, 8); box.setSpacing(0)
        self.value = QLabel("—"); self.value.setStyleSheet("font-size:22px;font-weight:700")
        self.caption = QLabel(caption); self.caption.setObjectName("muted")
        self.change = QLabel(""); self.change.setObjectName("muted")
        for label in (self.value, self.caption, self.change):
            box.addWidget(label)
        # Long words (Kiswahili, small screens) wrap inside the tile instead of
        # widening the row of tiles past the window.
        for label in (self.caption, self.change):
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        box.addStretch(1)   # figures line up at the top of every tile
        self.setMinimumWidth(120)
        self.setAccessibleName(caption)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def show_value(self, value: str, change: str = ""):
        self.value.setText(str(value))
        self.change.setText(change)
        self.change.setVisible(bool(change))
        self.setAccessibleDescription(f"{value}. {change}".strip(". "))


class ChartCard(QFrame):
    """A titled card holding a chart, with a Table switch showing the same numbers."""

    toggled = Signal(bool)

    def __init__(self, title: str, chart: QWidget, note: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.chart = chart
        box = QVBoxLayout(self); box.setContentsMargins(12, 8, 12, 10); box.setSpacing(4)
        head = QHBoxLayout(); head.setSpacing(8)
        self.title = QLabel(title); self.title.setStyleSheet("font-weight:700")
        self.note = QLabel(note); self.note.setObjectName("muted")
        self.table_button = QPushButton("Table"); self.table_button.setCheckable(True)
        self.table_button.setObjectName("secondary")
        self.table_button.setToolTip("Show these numbers as a table")
        self.table_button.toggled.connect(self._show_table)
        head.addWidget(self.title); head.addWidget(self.note, 1); head.addWidget(self.table_button)
        box.addLayout(head)
        self.stack = QStackedWidget()
        self.table = QTableWidget(0, 0)
        # The card is as tall as its chart; the table scrolls inside that.
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stack.addWidget(chart); self.stack.addWidget(self.table)
        box.addWidget(self.stack, 1)
        self.extra = QLabel(""); self.extra.setObjectName("muted"); self.extra.setWordWrap(True)
        self.extra.setVisible(False)
        box.addWidget(self.extra)
        self.setAccessibleName(title)

    def _show_table(self, on: bool):
        self.stack.setCurrentIndex(1 if on else 0)
        self.table_button.setText("Chart" if on else "Table")
        self.toggled.emit(on)

    def set_extra(self, text: str):
        self.extra.setText(text)
        self.extra.setVisible(bool(text))

    def fill_table(self, headers: list[str], rows: list[list[str]]):
        self.table.clear()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                if c:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)
        self.table.horizontalHeader().setStretchLastSection(True)
