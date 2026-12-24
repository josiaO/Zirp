"""Users → Kiosk devices: the setup code a new cash kiosk scans, and the networks kiosks may come from."""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QVBoxLayout,
)

from app.desktop.elevation import ElevationRefused, installer_role, run_zirpctl, zirpctl_path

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
                QMessageBox.warning(self, "Kiosk setup code", f"The picture could not be saved to {path}.")


# ------------------------------------------------------------------ kiosks on another network

NOT_HERE = ("Do this on the Site Server: open Zirp on that computer, then Users → Kiosk devices → Allow another network. "
            "Its Windows firewall decides which kiosks may connect.")
PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def kiosk_network(text: str) -> str:
    """What was typed, as a network ("10.20.30.0/24"); ValueError with plain words. zirpctl checks it again."""
    text = text.strip()
    try:
        network = ipaddress.IPv4Network(text if "/" in text else f"{text}/24", strict=False)
    except ValueError:
        raise ValueError("Type the kiosk's address, for example 10.20.30.15, or its network, for example 10.20.30.0/24.") from None
    if not any(network.subnet_of(private) for private in PRIVATE) and network.prefixlen >= 16:
        raise ValueError("That is not a private network. Kiosks must be on the site's own network, never on the internet.")
    if network.prefixlen < 16:
        raise ValueError("That is too large. Allow only the kiosks' own network, for example 10.20.30.0/24.")
    return str(network)


def saved_networks() -> tuple[list[str], int]:
    """(networks, secure port) as zirpctl last applied them on this computer."""
    from app.config import default_data_dir

    try:
        saved = json.loads((default_data_dir() / "install" / "kiosk-networks.json").read_text(encoding="utf-8"))
        return [str(n) for n in saved.get("networks") or []], int(saved.get("tls_port") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return [], 0


class KioskNetworksDialog(QDialog):
    def __init__(self, parent, tls_port: int = 0):
        super().__init__(parent)
        self.tls_port = int(tls_port or 0)
        self.setWindowTitle("Kiosk networks")
        self.setMinimumWidth(520)
        box = QVBoxLayout(self)
        words = QLabel("Kiosks on the same network as this computer can always connect. If a kiosk is on another network, its address starts "
                       "differently: allow that network here. Windows asks for an administrator.")
        words.setWordWrap(True); box.addWidget(words)
        row = QHBoxLayout()
        self.typed = QLineEdit(); self.typed.setPlaceholderText("10.20.30.15"); row.addWidget(self.typed, 1)
        self.add_btn = QPushButton("Allow"); self.add_btn.clicked.connect(self.add); row.addWidget(self.add_btn); box.addLayout(row)
        self.list = QListWidget(); self.list.setMaximumHeight(120); box.addWidget(self.list)
        self.status = QLabel(""); self.status.setWordWrap(True); box.addWidget(self.status)
        buttons = QHBoxLayout()
        self.remove_btn = QPushButton("Remove"); self.remove_btn.clicked.connect(self.remove); buttons.addWidget(self.remove_btn)
        self.secure_btn = QPushButton("Open the secure kiosk port"); self.secure_btn.clicked.connect(self.apply_port); buttons.addWidget(self.secure_btn)
        close = QPushButton("Close"); close.clicked.connect(self.accept); buttons.addStretch(); buttons.addWidget(close); box.addLayout(buttons)
        self.show_saved()

    def show_saved(self) -> None:
        networks, port = saved_networks()
        self.list.clear(); self.list.addItems(networks)
        self.remove_btn.setEnabled(bool(networks))
        # The secure port was switched on, off or changed in Settings after the firewall was last set.
        self.secure_btn.setText("Open the secure kiosk port" if self.tls_port else "Close the secure kiosk port")
        self.secure_btn.setVisible(port != self.tls_port)

    def add(self) -> None:
        try:
            network = kiosk_network(self.typed.text())
        except ValueError as exc:
            self.status.setText(str(exc)); return
        if self.run("add", network):
            self.typed.clear(); self.status.setText(f"Kiosks on {network} may connect now.")

    def remove(self) -> None:
        item = self.list.currentItem()
        if item is None:
            self.status.setText("Select a network first."); return
        network = item.text()       # the list is filled again below
        if self.run("remove", network):
            self.status.setText(f"Kiosks on {network} can no longer connect.")

    def apply_port(self) -> None:
        if self.run("apply"):
            self.status.setText("The Windows firewall now matches the settings.")

    def run(self, *what: str) -> bool:
        self.setEnabled(False)
        try:
            code = run_zirpctl(["kiosk-network", *what, "-TlsPort", str(self.tls_port)], pump=QApplication.processEvents)
        except ElevationRefused as exc:
            self.status.setText(f"Nothing was changed. {exc}"); return False
        finally:
            self.setEnabled(True)
        if code:
            self.status.setText("Windows did not change the firewall. The reason is in the newest file under Zirp logs → install.")
            return False
        self.show_saved()
        return True


def open_kiosk_networks(parent, tls_port: int = 0) -> None:
    if installer_role() not in {"COMBINED", "SERVER"} or zirpctl_path() is None:
        QMessageBox.information(parent, "Kiosk networks", NOT_HERE); return
    KioskNetworksDialog(parent, tls_port).exec()
