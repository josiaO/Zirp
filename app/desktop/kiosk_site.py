"""Settings -> Kiosks: the voice, sounds and shared options of every Android kiosk.

Upload one recording for a sentence, or a whole folder at once. Kiosks collect
the files by themselves within about half a minute, between drivers.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.desktop.api import api
from app.desktop.common import run_task
from app.desktop.fold_help import add_help
from app.desktop.presentation import configure_table
from app.desktop.settings_help import HELP as SETTINGS_HELP

SOUND_FILES = "Sound files (*.mp3 *.m4a *.aac *.ogg *.wav *.3gp *.amr)"
EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".wav", ".3gp", ".amr"}
OWN = "Each kiosk's own setup"
SWITCHES = (
    ("voice_enabled", "Talk to drivers"), ("sounds_enabled", "Alert sounds"), ("help_enabled", "Help button"),
    ("show_photos", "Show the entry photo"), ("allow_plate_entry", "Drivers may type their number plate"),
)


def match_files(paths: list[Path], prompts: set[str], sounds: set[str]) -> list[tuple[str, str, Path]]:
    """(folder, name, file) for the files whose names say what they are.

    The same names the kiosk's own import understands: ``en/paid.mp3``,
    ``sw_paid.mp3``, ``sounds/tap.wav`` or ``tap.wav``.
    """
    found: dict[tuple[str, str], Path] = {}
    for path in sorted(paths):
        base, folder = path.stem.lower(), path.parent.name.lower()
        if path.suffix.lower() not in EXTENSIONS:
            continue
        if folder in ("en", "sw") and base in prompts:
            key = (folder, base)
        elif base[:3] in ("en_", "sw_") and base[3:] in prompts:
            key = (base[:2], base[3:])
        elif base in sounds and folder not in ("en", "sw"):
            key = ("sounds", base)
        else:
            continue
        found.setdefault(key, path)
    return [(folder, name, path) for (folder, name), path in found.items()]


def kiosk_summary(kiosks: list[dict]) -> str:
    if not kiosks:
        return "No Android kiosk has reported in yet."
    parts = []
    for kiosk in kiosks:
        state = "up to date" if kiosk["current"] else "collecting changes" if kiosk["supported"] else "needs the new kiosk app"
        parts.append(f"{kiosk['name']}: {state}")
    return " · ".join(parts)


class KioskSitePage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.data: dict = {}
        box = QVBoxLayout(self)
        intro = QLabel("Set once here for every Android kiosk. A recording made on a kiosk itself is used before the one uploaded here. "
                       "A recording replaces the whole sentence, so leave out the amount (shown as …).")
        intro.setObjectName("muted"); intro.setWordWrap(True); box.addWidget(intro)

        row = QHBoxLayout()
        self.language = QComboBox(); self.language.setAccessibleName("What to show")
        for name, folder in (("English voice", "en"), ("Kiswahili voice", "sw"), ("Alert sounds", "sounds")):
            self.language.addItem(name, folder)
        self.language.currentIndexChanged.connect(lambda _index: self._fill())
        row.addWidget(self.language)
        self.folder_button = QPushButton("Upload a folder…"); self.folder_button.setObjectName("secondary")
        self.folder_button.setToolTip("Files named like en/paid.mp3, sw/paid.mp3 and sounds/tap.wav. The names are in the table.")
        self.folder_button.clicked.connect(self.choose_folder); row.addWidget(self.folder_button); row.addStretch(1)
        box.addLayout(row)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "When", "Built-in sentence", "Plays now"])
        configure_table(self.table); self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader(); header.setStretchLastSection(False)
        for column, width in ((0, 170), (1, 260), (3, 200)):
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.sectionResized.connect(lambda *_: self.table.resizeRowsToContents())
        self.table.setWordWrap(True); self.table.setMinimumHeight(300)
        self.table.itemSelectionChanged.connect(self._selected); box.addWidget(self.table)
        row = QHBoxLayout()
        self.upload_button = QPushButton("Upload…"); self.upload_button.clicked.connect(self.choose_file)
        self.play_button = QPushButton("Play"); self.play_button.setObjectName("secondary"); self.play_button.clicked.connect(self.play)
        self.remove_button = QPushButton("Remove"); self.remove_button.setObjectName("secondary"); self.remove_button.clicked.connect(self.remove)
        for button in (self.upload_button, self.play_button, self.remove_button):
            row.addWidget(button)
        row.addStretch(1); box.addLayout(row)

        form = QFormLayout()
        self.look = QComboBox()
        for name, value in (("Cyber", "cyber"), ("Light, for screens in direct sun", "light")):
            self.look.addItem(name, value)
        form.addRow("Look", self.look)
        self.switches: dict[str, QComboBox] = {}
        for name, label in SWITCHES:
            combo = QComboBox()
            for text, value in ((OWN, None), ("On", True), ("Off", False)):
                combo.addItem(text, value)
            self.switches[name] = combo; form.addRow(label, combo)
        self.numbers: dict[str, QSpinBox] = {}
        for name, label, low, high in (("volume", "Volume", 0, 100), ("speech_rate", "Speaking speed of the device voice", 50, 200)):
            spin = QSpinBox(); spin.setRange(low - 1, high); spin.setSpecialValueText(OWN); spin.setSuffix(" %")
            self.numbers[name] = spin; form.addRow(label, spin)
        self.texts: dict[str, QLineEdit | QPlainTextEdit] = {}
        for name, label in (("welcome_text", "Start screen text"), ("pay_elsewhere_text", "Where drivers pay (fee-check kiosks)")):
            self.texts[name] = QLineEdit(); self.texts[name].setMaxLength(200); form.addRow(label, self.texts[name])
        for name, label in (("receipt_header", "Text above every receipt"), ("receipt_footer", "Text below every receipt")):
            edit = QPlainTextEdit(); edit.setFixedHeight(64); edit.setTabChangesFocus(True)
            self.texts[name] = edit; form.addRow(label, edit)
        for widget in self.texts.values():
            widget.setPlaceholderText(OWN)
        add_help(form, SETTINGS_HELP["kiosks"])
        box.addLayout(form)
        row = QHBoxLayout()
        self.save_button = QPushButton("Save kiosk options"); self.save_button.clicked.connect(self.save); row.addWidget(self.save_button)
        self.reload_button = QPushButton("Reload"); self.reload_button.setObjectName("secondary")
        self.reload_button.clicked.connect(self.load); row.addWidget(self.reload_button); row.addStretch(1); box.addLayout(row)
        self.kiosks = QLabel(""); self.kiosks.setObjectName("muted"); self.kiosks.setWordWrap(True); box.addWidget(self.kiosks)
        self.status = QLabel(""); self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); box.addWidget(self.status)
        self._selected()

    # ----------------------------------------------------------- showing --
    def load(self):
        run_task(self, lambda: api.get("/settings/kiosks"), self.show_data, buttons=self.reload_button, busy_text="Loading…",
                 on_error=self._failed)

    def _failed(self, message, _error=None):
        self.status.setText(message)

    def show_data(self, data: dict | None):
        self.data = data or {}
        self._show_options(); self._fill(); self._show_kiosks()

    def _show_kiosks(self):
        self.kiosks.setText(kiosk_summary(self.data.get("kiosks") or []))

    def _show_options(self):
        chosen = self.data.get("options") or {}
        for combo, value in [(self.look, chosen.get("look"))] + [(self.switches[n], chosen.get(n)) for n in self.switches]:
            combo.setCurrentIndex(next((i for i in range(combo.count()) if combo.itemData(i) == value), 0))
        for name, spin in self.numbers.items():
            spin.setValue(spin.minimum() if chosen.get(name) is None else int(chosen[name]))
        for name, edit in self.texts.items():
            text = chosen.get(name) or ""
            edit.setText(text) if isinstance(edit, QLineEdit) else edit.setPlainText(text)

    def _rows(self) -> list[tuple[str, str, str, dict | None]]:
        folder = self.language.currentData()
        if folder == "sounds":
            return [(s["name"], s["label"], "", s["file"]) for s in self.data.get("sounds") or []]
        return [(p["name"], p["label"], p[folder], p["files"][folder]) for p in self.data.get("prompts") or []]

    def _fill(self):
        keep, rows = self.table.currentRow(), self._rows()
        built_in = "Built-in sound" if self.language.currentData() == "sounds" else "Device voice"
        self.table.setColumnHidden(2, self.language.currentData() == "sounds")
        self.table.setRowCount(len(rows))
        for index, (name, label, sentence, file) in enumerate(rows):
            playing = built_in if file is None else f"Your recording ({file['file'].rsplit('.', 1)[-1]}, {max(1, file['size'] // 1024)} kB)"
            for column, text in enumerate((name, label, sentence, playing)):
                item = QTableWidgetItem(text); item.setToolTip(text); self.table.setItem(index, column, item)
        self.table.resizeRowsToContents()
        if rows:
            self.table.selectRow(keep if 0 <= keep < len(rows) else 0)
        self._selected()

    def _current(self):
        rows, index = self._rows(), self.table.currentRow()
        return rows[index] if 0 <= index < len(rows) else None

    def _selected(self):
        row = self._current()
        self.upload_button.setEnabled(row is not None)
        for button in (self.play_button, self.remove_button):
            button.setEnabled(bool(row and row[3]))

    # ------------------------------------------------------ voice and sound --
    def _media(self, name: str, folder: str | None = None) -> str:
        return f"/settings/kiosks/media/{folder or self.language.currentData()}/{quote(name)}"

    def _done(self, text: str):
        def show(data):
            self.data = data or self.data             # options being typed are left alone
            self._fill(); self._show_kiosks(); self.status.setText(text)
        return show

    def choose_file(self):
        row = self._current()
        if row is None:
            return
        name, _kind = QFileDialog.getOpenFileName(self, f"Recording for: {row[1]}", "", SOUND_FILES)
        if name:
            self.upload([(self.language.currentData(), row[0], Path(name))])

    def choose_folder(self):
        chosen = QFileDialog.getExistingDirectory(self, "Folder with recordings")
        if not chosen:
            return
        root = Path(chosen)
        files = [p for pattern in ("*", "*/*") for p in root.glob(pattern) if p.is_file()]
        found = match_files(files, {p["name"] for p in self.data.get("prompts") or []}, {s["name"] for s in self.data.get("sounds") or []})
        if not found:
            self.status.setText("No matching files in that folder. Name them like en/paid.mp3, sw/paid.mp3 or sounds/tap.wav.")
            return
        self.upload(found)

    def upload(self, chosen: list[tuple[str, str, Path]]):
        def work():
            result = None
            for count, (folder, name, path) in enumerate(chosen):
                try:
                    result = api.post_file(self._media(name, folder), {"file": (path.name, path.read_bytes())}, timeout=60)
                except Exception as exc:
                    raise RuntimeError(f"{path.name}: {exc} ({count} of {len(chosen)} uploaded)") from exc
            return result

        def failed(message, _error):
            self.load(); self.status.setText(message)

        self.status.setText("Uploading…")
        run_task(self, work, self._done(f"Uploaded {len(chosen)} file{'' if len(chosen) == 1 else 's'}. The kiosks collect them within a minute."),
                 buttons=(self.upload_button, self.folder_button), busy_text="Uploading…", on_error=failed)

    def play(self):
        row = self._current()
        if row is None or not row[3]:
            return
        from app.desktop.kiosk_help import play_voice

        suffix = "." + row[3]["file"].rsplit(".", 1)[-1]
        run_task(self, lambda: api.get_bytes(self._media(row[0]), timeout=30), lambda data: play_voice(data, suffix),
                 buttons=self.play_button, busy_text="Loading…", on_error=self._failed)

    def remove(self):
        row = self._current()
        if row is None or not row[3]:
            return
        run_task(self, lambda: api.delete(self._media(row[0])), self._done("Removed. The kiosks go back to the built-in one."),
                 buttons=self.remove_button, busy_text="Removing…", on_error=self._failed)

    # ------------------------------------------------------------ options --
    def options(self) -> dict:
        result = {"look": self.look.currentData(), **{name: combo.currentData() for name, combo in self.switches.items()}}
        for name, spin in self.numbers.items():
            result[name] = None if spin.value() == spin.minimum() else spin.value()
        for name, edit in self.texts.items():
            result[name] = (edit.text() if isinstance(edit, QLineEdit) else edit.toPlainText()).strip() or None
        return result

    def save(self):
        payload = {"options": self.options()}

        def saved(data):
            self.show_data(data); self.status.setText("Saved. The kiosks follow within a minute, between drivers.")

        run_task(self, lambda: api.put("/settings/kiosks", payload), saved, buttons=self.save_button, busy_text="Saving…", on_error=self._failed)
