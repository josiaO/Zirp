"""The Cyber appearance: a dark control room with real depth.

Depth comes from light, applied the same way everywhere: light falls from
above, so raised things (buttons, tabs, panels) have a bright top edge and a
dark, thicker bottom edge, and pressed or inset things (fields, video, tables)
have it the other way round. Panels also cast a soft shadow on a floor drawn
in perspective behind the page.

Cost: the look is a style sheet plus one backdrop picture per window size.
Nothing here runs per video frame, and live video panes never get a shadow
effect (an effect would redraw the whole pane for every frame).
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QStyle, QStyleOption, QWidget,
)

NAME = "Cyber"
# Every accent keeps dark text on it readable (checked in the tests).
ACCENTS = {
    "Cyan": "#22d3ee", "Violet": "#b9a2ff", "Magenta": "#ff7ae0", "Lime": "#a3f05a", "Amber": "#ffc24b",
}
DEFAULT_ACCENT = "Cyan"


def mix(first: str, second: str, share: float) -> str:
    """``first`` with ``share`` (0-1) of ``second`` in it."""
    a, b = QColor(first), QColor(second)
    return QColor(*(round(x + (y - x) * share) for x, y in
                    zip((a.red(), a.green(), a.blue()), (b.red(), b.green(), b.blue())))).name()


def _slope(top: str, middle: str, bottom: str) -> str:
    return f"qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 {top},stop:0.48 {middle},stop:1 {bottom})"


def stylesheet(c) -> str:
    """Added after the shared style sheet; ``c`` is the theme's Colors."""
    lit, shade = mix(c.surface, c.text, .34), mix(c.surface, "#000000", .70)
    side = mix("#000000", c.accent, .36)         # the visible side of a raised slab
    raised = _slope(mix(c.surface, c.text, .25), mix(c.surface, c.text, .10), mix(c.surface, "#000000", .18))
    hover = _slope(mix(c.surface, c.accent, .38), mix(c.surface, c.accent, .20), mix(c.surface, c.accent, .08))
    sunk = _slope(mix(c.surface, "#000000", .45), mix(c.surface, "#000000", .25), mix(c.surface, "#000000", .12))
    panel = _slope(mix(c.surface, c.text, .11), mix(c.surface, c.text, .02), mix(c.surface, "#000000", .28))
    glow = _slope(mix(c.accent, "#ffffff", .50), c.accent, mix(c.accent, "#000000", .16))
    glow_lit, glow_shade = mix(c.accent, "#ffffff", .70), mix(c.accent, "#000000", .58)
    well = mix(c.workspace, "#000000", .25)
    edge = mix(c.border, c.accent, .30)
    raise_ = f"border:1px solid {edge}; border-top-color:{lit}; border-bottom:3px solid {side};"
    sink = f"border:1px solid {edge}; border-top:2px solid {shade}; border-bottom-color:{lit};"
    return f"""
QFrame#sidebar, QFrame#pageHeader {{ background:{panel}; border:0; border-top:1px solid {lit}; border-bottom:2px solid {mix(c.workspace, c.accent, .55)}; }}
QFrame#card {{ background:{panel}; border:1px solid {edge}; border-top:1px solid {lit}; border-bottom:4px solid {side}; border-radius:8px; }}
QLabel#pageTitle, QLabel#brand {{ color:{c.accent}; }}
QPushButton {{ background:{raised}; color:{c.text}; {raise_} border-radius:6px; padding:5px 12px; }}
QPushButton[compact="true"] {{ border-bottom-width:2px; border-radius:4px; padding:2px 6px; }}
QPushButton:hover {{ background:{hover}; border-color:{c.accent}; border-bottom-color:{glow_shade}; }}
QPushButton[primary="true"], QPushButton:default {{ background:{glow}; color:{c.selected_text}; border-color:{c.accent}; border-top-color:{glow_lit}; border-bottom-color:{glow_shade}; }}
QPushButton:checked {{ background:{glow}; color:{c.selected_text}; border:1px solid {c.accent}; border-top:3px solid {glow_shade}; }}
QPushButton:pressed {{ background:{sunk}; color:{c.text}; border:1px solid {c.accent}; border-top:3px solid {shade}; padding:7px 12px 3px 12px; }}
QPushButton[compact="true"]:pressed {{ border-top-width:2px; padding:3px 6px 1px 6px; }}
QPushButton:disabled {{ background:{c.surface}; color:{c.muted}; border:1px solid {c.border}; border-bottom:1px solid {c.border}; }}
QPushButton:focus {{ border:1px solid {c.focus}; border-bottom:3px solid {c.focus}; }}
QPushButton[compact="true"]:focus {{ border-bottom-width:2px; }}
QToolButton {{ border-radius:5px; }}
QToolButton#help {{ border-radius:13px; }}
QToolButton:hover {{ background:{hover}; border:1px solid {edge}; }}
QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit, QTextEdit {{ background:{well}; {sink} border-radius:5px; }}
QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover {{ border-color:{c.accent}; border-top-color:{shade}; }}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border:2px solid {c.focus}; }}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ color:{c.muted}; background:{c.surface}; }}
QListWidget#navigation {{ background:transparent; border:2px solid transparent; }}
QListWidget#navigation:focus {{ border:2px solid {c.focus}; border-radius:6px; }}
QListWidget#navigation::item {{ background:{raised}; color:{c.text}; {raise_} border-radius:6px; padding:5px 11px; margin:1px 3px; }}
QListWidget#navigation::item:hover {{ background:{hover}; }}
QListWidget#navigation::item:selected {{ background:{glow}; color:{c.selected_text}; border:1px solid {c.accent}; border-top-color:{glow_lit}; border-bottom:3px solid {glow_shade}; }}
QTableView {{ background:{well}; alternate-background-color:{mix(c.surface, c.workspace, .35)}; {sink} border-radius:6px; gridline-color:{mix(c.border, c.workspace, .45)}; }}
QHeaderView::section {{ background:{raised}; color:{c.text}; border:0; border-right:1px solid {shade}; border-bottom:2px solid {mix(c.workspace, c.accent, .60)}; }}
QTableCornerButton::section {{ background:{c.surface}; border:0; }}
QTabWidget::pane {{ background:{panel}; border:1px solid {edge}; border-bottom:4px solid {side}; border-radius:6px; top:-1px; }}
QTabBar::tab {{ background:{raised}; border:1px solid {edge}; border-top-color:{lit}; border-bottom:2px solid {shade}; border-top-left-radius:7px; border-top-right-radius:7px; margin:4px 2px 0 0; padding:6px 13px; }}
QTabBar::tab:hover {{ background:{hover}; }}
QTabBar::tab:selected {{ background:{panel}; color:{c.accent}; margin-top:0; border-top:3px solid {c.accent}; border-bottom:2px solid {c.surface}; }}
QTabBar::tab:focus {{ border:2px solid {c.focus}; }}
QGroupBox {{ background:{panel}; border:1px solid {edge}; border-top-color:{lit}; border-bottom:4px solid {side}; border-radius:8px; margin-top:14px; padding-top:14px; }}
QGroupBox::title {{ color:{c.accent}; left:10px; }}
QLabel#video {{ background:#02060c; color:#cfe6f5; border:1px solid {edge}; border-top:3px solid #000000; border-bottom-color:{lit}; border-radius:6px; }}
QMenuBar {{ background:{c.workspace}; }}
QMenu {{ border:1px solid {edge}; border-bottom:3px solid {shade}; }}
QStatusBar {{ background:{panel}; border-top:1px solid {edge}; }}
QToolBar {{ background:transparent; border:0; }}
QScrollArea > QWidget > QWidget {{ background:transparent; }}
QScrollArea[liveVideo="true"] > QWidget > QWidget {{ background:{c.workspace}; }}
QToolTip {{ border:1px solid {c.accent}; }}
QScrollBar:vertical {{ background:{c.workspace}; width:13px; margin:0; }}
QScrollBar:horizontal {{ background:{c.workspace}; height:13px; margin:0; }}
QScrollBar::handle {{ background:{mix(c.border, c.accent, .35)}; border-radius:5px; margin:2px; }}
QScrollBar::handle:vertical {{ min-height:32px; }}
QScrollBar::handle:horizontal {{ min-width:32px; }}
QScrollBar::handle:hover {{ background:{c.accent}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}
"""


def active() -> bool:
    app = QApplication.instance()
    return bool(app is not None and app.property("cyberAccent"))


def apply_depth(root: QWidget) -> None:
    """Give still panels a shadow in Cyber, and take it away in other themes."""
    on = active()
    for card in root.findChildren(QFrame, "card"):
        if hasattr(card, "video"):
            continue                    # live video: never an effect
        effect = card.graphicsEffect()
        if on and effect is None:
            shadow = QGraphicsDropShadowEffect(card)
            shadow.setBlurRadius(26)
            shadow.setOffset(0, 9)
            shadow.setColor(QColor(0, 0, 0, 190))
            card.setGraphicsEffect(shadow)
        elif not on and isinstance(effect, QGraphicsDropShadowEffect):
            card.setGraphicsEffect(None)


def paint_floor(width: int, height: int, workspace: str, accent: str) -> QPixmap:
    """A perspective floor under a faint horizon; quiet enough to read text over."""
    picture = QPixmap(max(1, width), max(1, height))
    picture.fill(QColor(workspace))
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    horizon = height * .58
    light = QRadialGradient(QPointF(width / 2, horizon), max(width * .62, 1))
    tint = QColor(accent); tint.setAlpha(46); light.setColorAt(0, tint)
    tint = QColor(accent); tint.setAlpha(0); light.setColorAt(1, tint)
    painter.fillRect(QRectF(0, 0, width, height), light)
    floor = height - horizon
    line = QColor(accent)
    for step in range(1, 15):                        # lines across, closer together far away
        depth = (step / 14) ** 2.3
        line.setAlpha(int(14 + 56 * depth))
        painter.setPen(QPen(line, 1))
        y = horizon + floor * depth
        painter.drawLine(QPointF(0, y), QPointF(width, y))
    fade = QLinearGradient(0, horizon, 0, height)    # lines running to the horizon
    tint = QColor(accent); tint.setAlpha(0); fade.setColorAt(0, tint)
    tint = QColor(accent); tint.setAlpha(64); fade.setColorAt(1, tint)
    painter.setPen(QPen(fade, 1))
    for step in range(-16, 17):
        painter.drawLine(QPointF(width / 2 + step * width * .018, horizon),
                         QPointF(width / 2 + step * width * .16, height))
    painter.end()
    return picture


class Backdrop(QWidget):
    """The workspace behind every page: the floor in Cyber, a plain colour otherwise."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._floor = QPixmap()
        self._drawn_for = None

    def paintEvent(self, event):
        painter = QPainter(self)
        if not active():
            option = QStyleOption()
            option.initFrom(self)
            self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
            return
        accent = str(QApplication.instance().property("cyberAccent"))
        key = (self.width(), self.height(), accent)
        if key != self._drawn_for:
            self._floor = paint_floor(self.width(), self.height(), self.palette().window().color().name(), accent)
            self._drawn_for = key
        painter.drawPixmap(event.rect(), self._floor, event.rect())
