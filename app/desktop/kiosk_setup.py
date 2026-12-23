"""Users → Kiosk devices: the setup code a new cash kiosk scans."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

NO_CODE = ("There is no setup code now: this computer has no network address, or its kiosk encryption is not working. "
           "Check the network cable or Wi-Fi, then press Refresh.")
STEPS = ("1. On the kiosk, open setup (it opens by itself on a new kiosk; later, long-press the top bar).\n"
         "2. Press \"Scan the code on the Zirp PC\" and hold this code in front of the kiosk's camera or ticket scanner. "
         "A phone photo of it works too.\n"
         "3. Give the kiosk a name and press Connect. It then appears here: approve it when the number is the same on both screens.")


def code_picture(code: str) -> QPixmap:
    """The QR, large enough for a poor kiosk camera."""
    from app.infrastructure.hardware.printers import qr_png_bytes

    picture = QPixmap()
    picture.loadFromData(qr_png_bytes(code))
    return picture


class SetupCodeDialog(QDialog):
    def __init__(self, parent, code: str, addresses: list[str]):
        super().__init__(parent)
        self.setWindowTitle("Kiosk setup code")
        self.setMinimumWidth(520)
        box = QVBoxLayout(self)
        steps = QLabel(STEPS); steps.setWordWrap(True); box.addWidget(steps)
        self.picture = code_picture(code)
        self.qr = QLabel(); self.qr.setPixmap(self.picture); self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter); box.addWidget(self.qr)
        typed = QLabel("To type it instead: {}".format("  /  ".join(addresses)))
        typed.setWordWrap(True); typed.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); box.addWidget(typed)
        note = QLabel("The code only says where this computer is. It is not a password, and a kiosk still has to be approved.")
        note.setWordWrap(True); note.setObjectName("muted"); box.addWidget(note)
        row = QHBoxLayout()
        self.save_btn = QPushButton("Save as a picture…"); self.save_btn.clicked.connect(self.save_picture)
        close = QPushButton("Close"); close.setDefault(True); close.clicked.connect(self.accept)
        row.addWidget(self.save_btn); row.addStretch(); row.addWidget(close); box.addLayout(row)

    def save_picture(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save as a picture…", "zirp-kiosk-setup.png", "PNG (*.png)")
        if path:
            path = str(Path(path).with_suffix(".png"))
            if not self.picture.save(path, "PNG"):
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.warning(self, "Kiosk setup code", f"The picture could not be saved to {path}.")
