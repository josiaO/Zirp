"""Settings -> Integrations and Settings -> Advanced.

The Site Service describes every setting (label, limits, choices, where it is
kept, whether it needs a restart) and this page draws what it is told, so the
screen and the server can never disagree. A setting that has its own screen is
not repeated here; the search says where it is.

Secrets only travel to the server: the page shows that one is saved, never
what it is.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from app.desktop.api import api
from app.desktop.common import run_task, show_status
from app.desktop.fold_help import HelpToggle
from app.desktop.states import StatePanel, confirm

KEPT, UNSET = "Saved. Leave empty to keep it", "Not set"


def provider_test_text(result: dict | None) -> str:
    """What a provider test really said. A refused message used to read "Test sent."."""
    result = result or {}
    if result.get("ok") is False:
        return f"✗ Not sent: {result.get('error') or 'the provider refused it'}"
    return "✓ " + str(result.get("message") or f"Test sent ({result.get('result') or 'accepted'}). Check that it arrived.")


def decimals_for(field: dict) -> int:
    """Enough decimals to show the saved value and the default exactly."""
    digits = [len(repr(float(field[key])).split(".")[1]) for key in ("value", "default") if field.get(key) not in (None, "")]
    return min(4, max([2, *digits]))


def number_text(value: Any) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def notes_for(field: dict) -> str:
    """The small print under a setting."""
    parts = [field.get("help") or ""]
    default = field.get("default")
    if not field.get("secret") and default not in (None, ""):
        if field["kind"] == "bool":
            default = "on" if default else "off"
        for choice in field.get("choices") or []:
            if choice["value"] == default:
                default = choice["label"]
        if len(str(default)) <= 60:
            parts.append(f"Default: {number_text(default)}")
    if field.get("waiting"):
        parts.append("Saved, waiting for a restart")
    elif field.get("restart"):
        parts.append("Used after a restart")
    if field.get("scope") == "server":
        parts.append("Kept on this server only")
    if field.get("overridden"):
        parts.append("Also set in this server's system environment, which wins after a restart")
    return " · ".join(part.rstrip(".") for part in parts if part)


class Setting(QFrame):
    """One setting: name, editor, small print, and back-to-default."""

    def __init__(self, field: dict, parent=None):
        super().__init__(parent)
        self.field = field
        self.removed = False
        box = QVBoxLayout(self); box.setContentsMargins(0, 4, 0, 4); box.setSpacing(2)
        self.title = QLabel(field["label"]); self.title.setWordWrap(True)
        box.addWidget(self.title)
        row = QHBoxLayout(); row.setSpacing(6)
        self.editor = self._make_editor()
        self.editor.setAccessibleName(field["label"])
        self.editor.setAccessibleDescription(field.get("help") or "")
        self.title.setBuddy(self.editor)
        row.addWidget(self.editor)
        self.reset = QToolButton()
        self.reset.setText("Remove" if field["secret"] else "Default")
        self.reset.setAccessibleName(f"{field['label']}: {'remove the saved value' if field['secret'] else 'back to the default'}")
        self.reset.setVisible(bool(field.get("set") if field["secret"] else field.get("changed")))
        self.reset.clicked.connect(self._reset)
        row.addWidget(self.reset)
        self.help = HelpToggle(field["label"], field.get("more") or "")
        self.help.setVisible(bool(field.get("more"))); row.addWidget(self.help); row.addStretch(1)
        box.addLayout(row); box.addWidget(self.help.words)
        self.small = QLabel(notes_for(field)); self.small.setObjectName("muted"); self.small.setWordWrap(True)
        self.small.setVisible(bool(self.small.text()))
        box.addWidget(self.small)
        self._start = self.value()

    def _make_editor(self):
        field, value = self.field, self.field.get("value")
        if field["secret"]:
            editor = QLineEdit(); editor.setEchoMode(QLineEdit.EchoMode.Password)
            editor.setPlaceholderText(KEPT if field.get("set") else UNSET); editor.setMinimumWidth(320)
        elif field["choices"]:
            editor = QComboBox()
            for choice in field["choices"]:
                editor.addItem(choice["label"], choice["value"])
            index = editor.findData(value)
            if index < 0:                       # an older value: show it, never replace it silently
                editor.addItem(str(value), value); index = editor.count() - 1
            editor.setCurrentIndex(index)
        elif field["kind"] == "bool":
            editor = QCheckBox("On"); editor.setChecked(bool(value))
        elif field["kind"] in ("int", "float"):
            whole = field["kind"] == "int"
            editor = QSpinBox() if whole else QDoubleSpinBox()
            if not whole:
                editor.setDecimals(decimals_for(field)); editor.setSingleStep(0.05 if (field.get("high") or 9) <= 2 else 0.5)
            low = -1e9 if field.get("low") is None else field["low"]
            high = 1e9 if field.get("high") is None else field["high"]
            number = value or 0
            # A value outside today's limits is shown as it is, not bent into them.
            low, high = min(low, number), max(high, number)
            editor.setRange(*((int(low), int(high)) if whole else (low, high)))
            editor.setValue(int(number) if whole else float(number)); editor.setMinimumWidth(130)
        else:
            editor = QLineEdit(str(value or "")); editor.setMinimumWidth(320)
            editor.setPlaceholderText(str(field.get("default") or ""))
        if not isinstance(editor, (QLineEdit, QCheckBox)):
            # Scrolling the page must not change a number under the pointer.
            editor.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            editor.wheelEvent = lambda event: event.ignore()
        return editor

    def value(self):
        editor = self.editor
        if isinstance(editor, QCheckBox):
            return editor.isChecked()
        if isinstance(editor, QComboBox):
            return editor.currentData()
        if isinstance(editor, QLineEdit):
            return editor.text().strip()
        return editor.value()

    def put(self, value):
        """Fill in *value* as if the person had typed it."""
        editor = self.editor
        if isinstance(editor, QCheckBox):
            editor.setChecked(bool(value))
        elif isinstance(editor, QComboBox):
            editor.setCurrentIndex(max(0, editor.findData(value)))
        elif isinstance(editor, QLineEdit):
            editor.setText(str(value))
        else:
            editor.setValue(value)

    def on_change(self, call):
        """*call* runs whenever the person changes this setting."""
        editor = self.editor
        signal = editor.toggled if isinstance(editor, QCheckBox) else editor.currentIndexChanged if isinstance(editor, QComboBox) else None
        if signal is not None:
            signal.connect(lambda *_: call())

    def _reset(self):
        self.removed = True
        default = self.field.get("default")
        if self.field["secret"]:
            self.editor.clear(); self.editor.setPlaceholderText("Will be removed when you save")
        elif isinstance(self.editor, QCheckBox):
            self.editor.setChecked(bool(default))
        elif isinstance(self.editor, QComboBox):
            self.editor.setCurrentIndex(max(0, self.editor.findData(default)))
        elif isinstance(self.editor, QLineEdit):
            self.editor.setText(str(default or ""))
        else:
            self.editor.setValue(default or 0)
        self._after_reset = self.value()

    def change(self) -> tuple[bool, Any]:
        """(changed?, value to send). ``None`` is "back to the default"."""
        value = self.value()
        if self.removed and value == self._after_reset:
            return True, None
        return (bool(value), value) if self.field["secret"] else (value != self._start, value)


class ControlCenter(QWidget):
    """*extras*: (id, title, widget) of sections that are more than a list of settings. They come first."""

    def __init__(self, area: str, parent=None, *, extras=(), top: QWidget | None = None):
        super().__init__(parent)
        self.area = area
        self.extras = {key: (title, widget) for key, title, widget in extras}
        self.presets: dict[str, QComboBox] = {}
        self.settings: dict[str, Setting] = {}
        self.data: dict = {}
        box = QVBoxLayout(self)
        intro = QLabel("Connections to other services. Test each one before you rely on it." if area == "integrations" else
                       "For developers and technicians. Every value here works out of the box; change one at a time.")
        intro.setObjectName("muted"); intro.setWordWrap(True); box.addWidget(intro)
        if top is not None:
            box.addWidget(top, 0, Qt.AlignmentFlag.AlignLeft)
        self.search = QLineEdit(); self.search.setPlaceholderText("Find a setting"); self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Find a setting"); self.search.setMaximumWidth(420)
        self.search.textChanged.connect(self._filter); box.addWidget(self.search)
        self.pointer = QLabel(""); self.pointer.setWordWrap(True); self.pointer.hide(); box.addWidget(self.pointer)
        middle = QHBoxLayout(); middle.setSpacing(12)
        self.groups = QListWidget(); self.groups.setAccessibleName("Groups of settings"); self.groups.setFixedWidth(210); self.groups.setSpacing(4)
        self.groups.currentRowChanged.connect(lambda _row: self._filter(self.search.text()))
        middle.addWidget(self.groups)
        # The other sections (extras) load by themselves and stay usable when this list cannot be read.
        self.area_scroll = QScrollArea(); self.area_scroll.setWidgetResizable(True); self.area_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget(); self.lines = QVBoxLayout(self.body); self.lines.setContentsMargins(0, 0, 8, 0); self.lines.setSpacing(4)
        self.area_scroll.setWidget(self.body)
        self.panel = StatePanel(self.area_scroll, what="Settings", form=True); middle.addWidget(self.panel, 1)
        for _title, widget in self.extras.values():
            widget.hide(); middle.addWidget(widget, 1)
        box.addLayout(middle, 1)
        row = QHBoxLayout()
        self.save_button = QPushButton("Save changes"); self.save_button.setProperty("primary", True); self.save_button.clicked.connect(lambda: self.save())
        self.reload_button = QPushButton("Reload"); self.reload_button.setObjectName("secondary"); self.reload_button.clicked.connect(self.load)
        row.addWidget(self.save_button); row.addWidget(self.reload_button); row.addStretch(1); box.addLayout(row)
        self.status = QLabel(""); self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); box.addWidget(self.status)
        self.setMinimumHeight(420)
        if self.extras:
            self.show_data({})

    def open_section(self, key: str):
        self.search.clear()
        for row in range(self.groups.count()):
            if self.groups.item(row).data(Qt.ItemDataRole.UserRole) == key:
                self.groups.setCurrentRow(row)

    # ----------------------------------------------------------- loading --
    def load(self):
        self.panel.read(self, lambda: api.get("/settings/control"), self.show_data, self.load, buttons=self.reload_button)

    def show_data(self, data: dict | None):
        self.data = data or {}
        chosen = self.groups.currentItem().data(Qt.ItemDataRole.UserRole) if self.groups.currentItem() else None
        while self.lines.count():
            item = self.lines.takeAt(0)
            if item.widget():
                item.widget().hide(); item.widget().deleteLater()
        self.settings, self.sections, self.tests, self.presets = {}, {}, {}, {}
        self.groups.blockSignals(True); self.groups.clear()
        for key, (title, _widget) in self.extras.items():
            item = QListWidgetItem(title); item.setData(Qt.ItemDataRole.UserRole, key); self.groups.addItem(item)
        for group in self.data.get("groups") or []:
            if group["area"] != self.area:
                continue
            fields = [f for f in self.data.get("fields") or [] if f["group"] == group["id"]]
            item = QListWidgetItem(group["title"]); item.setData(Qt.ItemDataRole.UserRole, group["id"]); self.groups.addItem(item)
            section = QWidget(); lines = QVBoxLayout(section); lines.setContentsMargins(0, 0, 0, 8); lines.setSpacing(2)
            title = QLabel(group["title"]); title.setObjectName("brand"); lines.addWidget(title)
            note = QLabel(group["note"]); note.setObjectName("muted"); note.setWordWrap(True); lines.addWidget(note)
            if group.get("presets"):
                lines.addWidget(self._preset_row(group))
            for field in fields:
                self.settings[field["name"]] = line = Setting(field)
                line.on_change(lambda: self._filter(self.search.text()))
                lines.addWidget(line)
            if group.get("test"):
                lines.addWidget(self._test_row(group))
            self.sections[group["id"]] = section
            self.lines.addWidget(section)
        self.lines.addStretch(1)
        ids = [self.groups.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.groups.count())]
        self.groups.setCurrentRow(ids.index(chosen) if chosen in ids else 0)
        self.groups.blockSignals(False)
        self._filter(self.search.text())
        waiting = [f["label"] for f in self.data.get("fields") or [] if f.get("waiting") and f["name"] in self.settings]
        lines = []
        if self.data.get("ignored_at_start"):
            lines.append("This server was started with saved settings switched off (SMARTPARK_IGNORE_SAVED_SETTINGS).")
        if waiting:
            lines.append("Used after this server (or its Zirp services) restarts: " + ", ".join(waiting) + ".")
        self.status.setText("\n".join(lines))

    def _test_row(self, group: dict) -> QWidget:
        holder = QWidget(); row = QHBoxLayout(holder); row.setContentsMargins(0, 8, 0, 0)
        to = QLineEdit(); to.setPlaceholderText(group["test_to"]); to.setAccessibleName(f"{group['title']}: {group['test_to']}")
        to.setFixedWidth(300); to.setVisible(bool(group["test_to"]))
        button = QPushButton(group["test"]); button.setObjectName("secondary")
        button.setToolTip("Uses the saved settings. Save your changes first.")
        button.clicked.connect(lambda: self.run_test(group["id"]))
        row.addWidget(to); row.addWidget(button); row.addStretch(1)
        self.tests[group["id"]] = (to, button)
        return holder

    def _preset_row(self, group: dict) -> QWidget:
        """Ready-made values for the usual providers. Nothing is saved until "Save changes"."""
        holder = QWidget(); lines = QVBoxLayout(holder); lines.setContentsMargins(0, 4, 0, 4); lines.setSpacing(2)
        lines.addWidget(QLabel("Fill in for"))
        pick = QComboBox(); pick.setAccessibleName(f"{group['title']}: fill in for"); pick.addItem("Choose your mail provider", None)
        for preset in group["presets"]:
            pick.addItem(preset["label"], preset)
        note = QLabel(""); note.setObjectName("muted"); note.setWordWrap(True); note.hide()
        pick.setFocusPolicy(Qt.FocusPolicy.StrongFocus); pick.wheelEvent = lambda event: event.ignore()

        def fill(_index):
            preset = pick.currentData() or {}
            for name, value in (preset.get("values") or {}).items():
                if name in self.settings:
                    self.settings[name].put(value)
            note.setText(preset.get("note") or ""); note.setVisible(bool(note.text()))

        pick.currentIndexChanged.connect(fill)
        row = QHBoxLayout(); row.addWidget(pick); row.addStretch(1); lines.addLayout(row); lines.addWidget(note)
        self.presets[group["id"]] = pick
        return holder

    def _in_use(self, field: dict) -> bool:
        """False for a setting that belongs to a choice that is not made, such as
        the mail server's password while Resend sends the mail."""
        name, wanted = (field.get("when") or [None, None])[:2]
        line = self.settings.get(name)
        if line is not None:
            return line.value() == wanted
        return True

    def _filter(self, text: str):
        """Without a search: the chosen group. With one: every match in every group."""
        words = text.casefold().split()
        item = self.groups.currentItem()
        chosen = item.data(Qt.ItemDataRole.UserRole) if item else None
        self.groups.setEnabled(not words)          # a search looks in every group
        extra = chosen in self.extras and not words
        for key, (_title, widget) in self.extras.items():
            widget.setVisible(extra and key == chosen)
        for part in (self.panel, self.save_button, self.reload_button):
            part.setVisible(not extra)             # those sections have their own buttons
        for group, section in getattr(self, "sections", {}).items():
            hits = 0
            for line in section.findChildren(Setting):
                about = f"{line.field['label']} {line.field['name']} {line.field['help']} {line.field.get('more') or ''} {section.findChild(QLabel).text()}".casefold()
                match = all(word in about for word in words) and (bool(words) or self._in_use(line.field))
                line.setVisible(match); hits += match
            section.setVisible(bool(hits) if words else group == chosen)
        found = []
        if words:
            here = {f["name"] for f in self.data.get("fields") or []} - set(self.settings)
            other = "Advanced" if self.area == "integrations" else "Integrations"
            for entry in self.data.get("elsewhere") or []:
                if all(word in entry["name"].replace("_", " ") for word in words):
                    found.append(f"{entry['name'].replace('_', ' ')}: {entry['home']}")
            for field in self.data.get("fields") or []:
                if field["name"] in here and all(word in f"{field['label']} {field['name']}".casefold() for word in words):
                    found.append(f"{field['label']}: Settings → {other}")
            for entry in self.data.get("locked") or []:
                if all(word in entry["name"].replace("_", " ") for word in words):
                    found.append(f"{entry['name'].replace('_', ' ')}: {entry['reason']}")
        here_too = any(not section.isHidden() for section in getattr(self, "sections", {}).values())
        self.pointer.setText("Found on another page\n" + "\n".join(found[:8]) if found else "" if here_too or extra else "No setting matches." if words else "")
        self.pointer.setVisible(bool(self.pointer.text()))

    # ------------------------------------------------------------ saving --
    def changes(self) -> dict[str, Any]:
        return {name: value for name, line in self.settings.items() for changed, value in [line.change()] if changed}

    def save(self, confirmed: bool = False, changes: dict | None = None):
        changes = self.changes() if changes is None else changes
        if not changes:
            self.status.setText("Nothing to save."); return
        self.status.setText("Saving…")

        def done(data):
            self.show_data(data)
            count = len((data or {}).get("saved") or [])
            self.status.setText(f"Saved {count} setting{'' if count == 1 else 's'}. {self.status.text()}".strip())
            show_status(self, "Settings saved.")

        def failed(message, error):
            if getattr(error, "status_code", 0) == 409 and not confirmed:
                text = message.replace("Please confirm. ", "")
                if confirm(self, "Please confirm", f"{text}\n\nSave anyway?"):
                    self.save(True, changes); return
                message = "Not saved."
            self.status.setText(message)

        run_task(self, lambda: api.patch("/settings/control", {"changes": changes, "confirmed": confirmed}), done,
                 buttons=self.save_button, busy_text="Saving…", on_error=failed)

    def run_test(self, group: str):
        to, button = self.tests[group]
        if any(line.field["group"] == group for name, line in self.settings.items() if line.change()[0]):
            self.status.setText("Save your changes first: the test uses the saved settings."); return
        if to.placeholderText() and not to.text().strip():
            self.status.setText(f"Type where to send it: {to.placeholderText()}."); return
        self.status.setText("Testing…")
        payload = {"group": group, "to": to.text().strip()}
        run_task(self, lambda: api.post("/settings/control/test", payload, timeout=40),
                 lambda result: self.status.setText(provider_test_text(result) if to.placeholderText() else
                                                    f"✗ {result.get('error')}" if (result or {}).get("ok") is False else provider_test_text(result)),
                 buttons=button, busy_text="Testing…",
                 on_error=lambda message, _e: self.status.setText(message))
