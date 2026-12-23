"""Fold-out help beside a setting.

A small "?" next to every setting opens a short explanation under it, and
closes it again. One button per page opens or closes all of them. The words of
the server-described pages come with the settings; those of the other tabs are
in :data:`app.desktop.settings_help.HELP`, by the label on screen.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QFormLayout, QHBoxLayout, QLabel, QLayout, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from app.desktop.i18n import tr


class HelpToggle(QToolButton):
    """The "?" button and the text it opens."""

    def __init__(self, label: str, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("help"); self.setText("?"); self.setCheckable(True); self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{tr('Help')}: {tr(label)}"); self.setToolTip(tr("What does this do?"))
        self.words = QLabel(text); self.words.setWordWrap(True); self.words.setObjectName("helpText"); self.words.hide()
        self.words.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.toggled.connect(self.words.setVisible)


class _Row(QWidget):
    def __init__(self, field, label: str, text: str):
        super().__init__()
        box = QVBoxLayout(self); box.setContentsMargins(0, 0, 0, 0); box.setSpacing(3)
        line = QHBoxLayout(); line.setContentsMargins(0, 0, 0, 0); line.setSpacing(6)
        if isinstance(field, QLayout):
            line.addLayout(field, 1)
        else:
            wide = field.sizePolicy().horizontalPolicy() in (QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
            line.addWidget(field, 1 if wide else 0)
        self.toggle = HelpToggle(label, text)
        line.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignTop)
        if isinstance(field, QWidget) and not wide:
            line.addStretch(1)
        box.addLayout(line); box.addWidget(self.toggle.words); box.addStretch(1)


def label_of(form: QFormLayout, row: int) -> str:
    """What the setting in this row is called on screen."""
    item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
    text = item.widget().text() if item is not None and isinstance(item.widget(), QLabel) else ""
    if text.strip():
        return text.strip()
    item = form.itemAt(row, QFormLayout.ItemRole.FieldRole) or form.itemAt(row, QFormLayout.ItemRole.SpanningRole)
    widget = item.widget() if item is not None else None
    return widget.text().strip() if isinstance(widget, QAbstractButton) else ""


def add_help(form: QFormLayout, texts: dict[str, str]) -> list[str]:
    """Give every row of *form* its "?". Returns the labels that have no help."""
    missing = []
    texts = {**{tr(label): text for label, text in texts.items()}, **texts}      # labels may be translated already
    for row in range(form.rowCount()):
        role = QFormLayout.ItemRole.FieldRole
        item = form.itemAt(row, role)
        if item is None:
            role = QFormLayout.ItemRole.SpanningRole
            item = form.itemAt(row, role)
        if item is None or isinstance(item.widget(), _Row):
            continue
        label = label_of(form, row)
        text = texts.get(label)
        if not text:
            missing.append(label or f"row {row}")
            continue
        field = item.widget() or item.layout()
        title = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        form.removeItem(item)
        form.setWidget(row, role, _Row(field, label, tr(text)))
        if title is not None and isinstance(title.widget(), QLabel) and isinstance(field, QWidget):
            title.widget().setBuddy(field)
            if not field.accessibleName():
                field.setAccessibleName(title.widget().text())
    return missing


def with_help(widget: QWidget | QLayout, label: str, texts: dict[str, str]) -> QWidget:
    """The same for one widget or row of widgets outside a form."""
    return _Row(widget, label, tr(texts[label]))


def all_help_button(page: QWidget) -> QToolButton:
    """Opens or closes every help text on *page*."""
    button = QToolButton(); button.setObjectName("helpAll"); button.setCheckable(True); button.setText(tr("Show all help"))

    def switch(on: bool):
        button.setText(tr("Hide all help") if on else tr("Show all help"))
        for toggle in page.findChildren(HelpToggle):
            toggle.setChecked(on)

    button.toggled.connect(switch)
    return button
