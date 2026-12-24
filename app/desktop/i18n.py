"""Desktop screen language: English (as written in the code) or Kiswahili.

The screens are written in English. When Kiswahili is chosen, :func:`install`
swaps each visible text for its Kiswahili wording as widgets are built and
whenever code sets a new text. Text missing from the word list (plates, names,
amounts, server messages, screens not translated yet) stays as it is, so a
missing word shows English instead of breaking a screen.

The language is chosen per computer: "site" follows the site's driver language
(Settings › Site), or the operator picks English or Kiswahili under
View › Language. It applies when the main window is built.
"""

from __future__ import annotations

import logging
import re
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QSettings

from .i18n_sw import KISWAHILI as SCREENS
from .settings_help import KISWAHILI as SETTINGS_HELP
from app.services.settings_help import HELP, HELP_SW

log = logging.getLogger("smartpark.desktop")

LANGUAGES = (("en", "English"), ("sw", "Kiswahili"))
CHOICES = ("site", "en", "sw")
KISWAHILI = {**{HELP[name]: words for name, words in HELP_SW.items()}, **SETTINGS_HELP, **SCREENS}
_CATALOGS = {"sw": KISWAHILI}

_language = "en"
_templates: list[tuple[re.Pattern[str], str]] = []
_installed = False
_filter: QObject | None = None

_SHORTCUT_TAIL = re.compile(r"^(?P<core>.*?)(?P<tail>\s*\((?:Ctrl|Shift|Alt|Del|F\d+)[^)]*\)|…|\.\.\.|:)$", re.S)


def _settings() -> QSettings:
    return QSettings("SmartPark", "OperatorDesktop")


def saved_choice() -> str:
    value = str(_settings().value("language", "site") or "site")
    return value if value in CHOICES else "site"


def save_choice(choice: str) -> None:
    _settings().setValue("language", choice if choice in CHOICES else "site")


def remember_site_language(language: str | None) -> None:
    """Keep the site's language so the sign-in screen can use it next time."""
    code = str(language or "").split("-", 1)[0].lower()
    if code in dict(LANGUAGES):
        _settings().setValue("siteLanguage", code)


def resolve(choice: str | None = None, site_language: str | None = None) -> str:
    choice = choice or saved_choice()
    if choice in _CATALOGS or choice == "en":
        return choice
    code = str(site_language or _settings().value("siteLanguage", "en") or "en").split("-", 1)[0].lower()
    return code if code in _CATALOGS else "en"


def current() -> str:
    return _language


def set_language(language: str) -> None:
    global _language, _templates
    _language = language if language in _CATALOGS else "en"
    catalog = _CATALOGS.get(_language, {})
    _templates = []
    for english, translated in catalog.items():
        if "{}" in english:
            pattern = "^" + "(.+?)".join(re.escape(part) for part in english.split("{}")) + "$"
            _templates.append((re.compile(pattern, re.S), translated))


def tr(text):
    """The current language's wording for ``text``; ``text`` itself when there is none."""
    if _language == "en" or not isinstance(text, str) or not text.strip():
        return text
    catalog = _CATALOGS[_language]
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    body = text.strip()
    found = _lookup(catalog, body)
    return text if found is None else f"{lead}{found}{trail}"


def _lookup(catalog: dict[str, str], body: str) -> str | None:
    if body in catalog:
        return catalog[body]
    # A keyboard mnemonic ("&Sign in") keeps working on the translated word.
    if "&" in body and "&&" not in body:
        plain = body.replace("&", "", 1)
        found = _lookup(catalog, plain)
        if found is not None:
            return found if "&" in found else "&" + found
    # "Register plate (Ctrl+N)", "Kiosk device…", "Paid:" reuse the plain word.
    match = _SHORTCUT_TAIL.match(body)
    if match and match.group("core"):
        core = _lookup(catalog, match.group("core"))
        if core is not None:
            return core + match.group("tail")
    for pattern, translated in _templates:
        hit = pattern.match(body)
        if hit:
            values = [tr(value) for value in hit.groups()]
            try:
                return translated.format(*values)
            except (IndexError, ValueError):
                return None
    return None


def _wrap(cls, name: str, positions: tuple[int, ...]) -> None:
    original = getattr(cls, name)
    if getattr(original, "_zirp_tr", False):
        return

    def wrapper(self, *args, **kwargs):
        if args:
            args = tuple(tr(arg) if i in positions else arg for i, arg in enumerate(args))
        return original(self, *args, **kwargs)

    wrapper._zirp_tr = True  # type: ignore[attr-defined]
    wrapper._zirp_original = original  # type: ignore[attr-defined]
    setattr(cls, name, wrapper)


def _wrap_combo_add_item(cls) -> None:
    # Only items that carry their own value are translated: code that reads
    # currentText() (Yes/No pickers, editable boxes, quick replies sent to a
    # kiosk) adds items without one and must keep reading English.
    original = cls.addItem
    if getattr(original, "_zirp_tr", False):
        return

    def add_item(self, *args, **kwargs):
        if len(args) >= 2 and isinstance(args[0], str):
            args = (tr(args[0]),) + args[1:]
        elif len(args) >= 3 and isinstance(args[1], str):
            args = (args[0], tr(args[1])) + args[2:]
        return original(self, *args, **kwargs)

    add_item._zirp_tr = True  # type: ignore[attr-defined]
    add_item._zirp_original = original  # type: ignore[attr-defined]
    cls.addItem = add_item


def _wrap_header_labels(cls) -> None:
    original = cls.setHorizontalHeaderLabels
    if getattr(original, "_zirp_tr", False):
        return

    def set_labels(self, labels):
        return original(self, [tr(label) for label in labels])

    set_labels._zirp_tr = True  # type: ignore[attr-defined]
    cls.setHorizontalHeaderLabels = set_labels


def _wrap_set_item(cls) -> None:
    original = cls.setItem
    if getattr(original, "_zirp_tr", False):
        return

    def set_item(self, row, column, item):
        if item is not None:
            text = item.text()
            translated = tr(text)
            if translated != text:
                item.setText(translated)
        return original(self, row, column, item)

    set_item._zirp_tr = True  # type: ignore[attr-defined]
    cls.setItem = set_item


def _translate_widget(widget) -> None:
    from PySide6.QtWidgets import (
        QAbstractButton, QGroupBox, QLabel, QLineEdit, QMenu, QMenuBar, QTabBar, QTableWidget,
        QTextEdit, QPlainTextEdit,
    )

    if isinstance(widget, (QLabel, QAbstractButton)):
        text = widget.text()
        if text and tr(text) != text:
            type(widget).setText(widget, text)  # wrapped setter translates
    elif isinstance(widget, QGroupBox):
        title = widget.title()
        if title and tr(title) != title:
            widget.setTitle(title)
    elif isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
        hint = widget.placeholderText()
        if hint and tr(hint) != hint:
            widget.setPlaceholderText(hint)
    elif isinstance(widget, QTabBar):
        for index in range(widget.count()):
            text = widget.tabText(index)
            if tr(text) != text:
                widget.setTabText(index, tr(text))
    elif isinstance(widget, QTableWidget):
        for column in range(widget.columnCount()):
            item = widget.horizontalHeaderItem(column)
            if item is not None and tr(item.text()) != item.text():
                item.setText(tr(item.text()))
    elif isinstance(widget, (QMenu, QMenuBar)):
        for action in widget.actions():
            text = action.text()
            if text and tr(text) != text:
                action.setText(text)
    tip = widget.toolTip()
    if tip and tr(tip) != tip:
        widget.setToolTip(tip)
    if widget.isWindow():
        title = widget.windowTitle()
        if title and tr(title) != title:
            widget.setWindowTitle(title)


class _PolishFilter(QObject):
    """Translates texts given in constructors (QLabel("…"), QPushButton("…"), form labels)."""

    def eventFilter(self, watched, event):  # noqa: N802 - Qt name
        if event.type() == QEvent.Type.Polish and _language != "en":
            try:
                _translate_widget(watched)
            except Exception:
                log.debug("A widget stays in English", exc_info=True)
        return False


def install(app, language: str) -> None:
    """Switch the process to ``language`` and translate every widget built from now on."""
    global _installed, _filter
    set_language(language)
    if _installed:
        return
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QMenu, QMenuBar, QPlainTextEdit,
        QStatusBar, QTabWidget, QTableWidget, QTextEdit, QWidget,
    )

    _wrap(QLabel, "setText", (0,))
    _wrap(QAbstractButton, "setText", (0,))
    _wrap(QAction, "setText", (0,))
    _wrap(QAction, "setToolTip", (0,))
    _wrap(QGroupBox, "setTitle", (0,))
    _wrap(QLineEdit, "setPlaceholderText", (0,))
    _wrap(QTextEdit, "setPlaceholderText", (0,))
    _wrap(QPlainTextEdit, "setPlaceholderText", (0,))
    _wrap(QWidget, "setToolTip", (0,))
    _wrap(QWidget, "setWindowTitle", (0,))
    _wrap(QStatusBar, "showMessage", (0,))
    _wrap(QTabWidget, "addTab", (1,))
    _wrap(QTabWidget, "setTabText", (1,))
    _wrap(QMenuBar, "addMenu", (0,))
    _wrap(QMenu, "addMenu", (0,))
    _wrap(QMenu, "setTitle", (0,))
    _wrap_combo_add_item(QComboBox)
    _wrap_header_labels(QTableWidget)
    _wrap_set_item(QTableWidget)
    _filter = _PolishFilter(app)
    app.installEventFilter(_filter)
    _installed = True


def page_label(english: str) -> str:
    """A page name as the operator sees it (the code keeps the English name)."""
    return tr(english)


LanguageHook = Callable[[str], None]
