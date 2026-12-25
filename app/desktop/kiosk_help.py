"""Kiosk help calls on the desktop: banner text, the ring, and the answer dialog.

A driver presses Help on an Android kiosk; the call (with a camera photo and
a short voice message when the kiosk sends them) appears here within a few
seconds. The desk answers *On my way* or *Resolved*; the kiosk shows and reads
out the reply.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("smartpark.desktop")

REASONS = {
    "help": "needs help",
    "payment": "payment problem",
    "ticket": "ticket problem",
    "note_stuck": "note stuck",
    "receipt": "no receipt",
    "other": "needs help",
}

QUICK_REPLIES = (
    "On my way.",
    "Please wait one minute, I am coming.",
    "Please press Cancel and try again.",
    "Please pay at the attendant booth.",
)

RING = Path(__file__).resolve().parents[1] / "assets" / "kiosk-help.wav"


def _ago(created: str | None, now: datetime) -> str:
    try:
        then = datetime.fromisoformat(str(created))
    except (TypeError, ValueError):
        return ""
    seconds = max(0, int((now - then).total_seconds()))
    if seconds < 60:
        return f"{seconds} s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


def help_call_line(call: dict, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    parts = [f"{call.get('device_name') or call.get('device_id') or 'A kiosk'} {REASONS.get(call.get('reason'), 'needs help')}"]
    if call.get("plate"):
        parts.append(str(call["plate"]))
    if call.get("message"):
        parts.append(f'"{call["message"]}"')
    if call.get("audio"):
        parts.append("voice message")
    when = _ago(call.get("rang_at") or call.get("created_at"), now)
    if when:
        parts.append(when)
    if int(call.get("rings") or 1) > 1:
        parts.append(f"asked {call['rings']} times")
    if call.get("status") == "coming":
        parts.append(f"{call.get('answered_by') or 'someone'} is on the way")
    return " · ".join(parts)


def kiosk_help_banner(calls: list[dict] | None, now: datetime | None = None) -> str:
    """Text for the amber help banner: "" when no kiosk is waiting."""
    calls = [c for c in (calls or []) if isinstance(c, dict) and c.get("status") in ("open", "coming")]
    if not calls:
        return ""
    waiting = [c for c in calls if c.get("status") == "open"]
    newest = (waiting or calls)[0]
    text = ("Kiosk help: " if waiting else "Kiosk help (answered): ") + help_call_line(newest, now)
    if len(calls) > 1:
        text += f"   (+{len(calls) - 1} more)"
    return text


def ring(sound: Path = RING) -> None:
    """The help ring, or another sound; a plain beep where it cannot play."""
    if sys.platform == "win32" and sound.is_file():
        try:
            import winsound

            winsound.PlaySound(str(sound), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return
        except Exception as exc:
            log.info("The sound could not play (%s); beeping instead", type(exc).__name__)
    try:
        from PySide6.QtWidgets import QApplication

        QApplication.beep()
    except Exception as exc:
        log.warning("No sound for an alert (%s)", type(exc).__name__)


def play_voice(data: bytes, suffix: str) -> Path:
    """Saves a voice message and opens it with the computer's player."""
    folder = Path(tempfile.gettempdir()) / "zirp-kiosk-help"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"voice-{datetime.now().strftime('%H%M%S')}{suffix or '.m4a'}"
    path.write_bytes(data)
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - the desk's own media player
    else:
        import subprocess

        subprocess.Popen(["xdg-open" if sys.platform.startswith("linux") else "open", str(path)])
    return path


def make_dialog(parent, api, call: dict, on_answered):
    """The answer dialog for one help call. Built lazily so this module imports without Qt."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

    from app.desktop.common import run_task

    dialog = QDialog(parent)
    dialog.setWindowTitle(f"Kiosk help · {call.get('device_name') or call.get('device_id')}")
    dialog.setMinimumWidth(560)
    layout = QVBoxLayout(dialog)

    headline = QLabel(help_call_line(call))
    headline.setWordWrap(True)
    headline.setStyleSheet("font-size:16px;font-weight:700")
    layout.addWidget(headline)

    photo = QLabel("No photo from the kiosk camera." if not call.get("photo_url") else "Loading the photo…")
    photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
    photo.setMinimumHeight(260 if call.get("photo_url") else 40)
    photo.setStyleSheet("background:#0b1220;color:#cbd5e1;border-radius:6px")
    layout.addWidget(photo)

    facts = []
    if call.get("visit_id"):
        facts.append(f"Visit {call['visit_id']}")
    if call.get("operation_id"):
        facts.append(f"Cash operation {call['operation_id']}")
    if call.get("screen"):
        facts.append(f"Kiosk screen: {call['screen']}")
    if call.get("language"):
        facts.append({"sw": "Speaks Kiswahili", "en": "Speaks English"}.get(call["language"], ""))
    detail = QLabel(" · ".join(f for f in facts if f))
    detail.setWordWrap(True)
    layout.addWidget(detail)

    buttons = QHBoxLayout()
    play = QPushButton("Play voice message")
    play.setVisible(bool(call.get("audio_url")))
    buttons.addWidget(play)
    buttons.addStretch(1)
    layout.addLayout(buttons)

    reply = QComboBox()
    reply.setEditable(True)
    reply.addItems(QUICK_REPLIES)
    reply.setToolTip("Shown on the kiosk and read out to the driver")
    layout.addWidget(QLabel("Message to the driver (shown and read out on the kiosk):"))
    layout.addWidget(reply)

    row = QHBoxLayout()
    coming = QPushButton("On my way")
    coming.setDefault(True)
    resolved = QPushButton("Resolved")
    close = QPushButton("Close")
    row.addWidget(coming)
    row.addWidget(resolved)
    row.addStretch(1)
    row.addWidget(close)
    layout.addLayout(row)

    if call.get("photo_url"):
        def show_photo(data):
            pixmap = QPixmap()
            if data and pixmap.loadFromData(data):
                photo.setPixmap(pixmap.scaled(640, 360, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation))
            else:
                photo.setText("The photo could not be shown.")
        run_task(dialog, lambda: api.get_bytes(call["photo_url"], timeout=10), show_photo, title="Kiosk photo")

    def play_message():
        suffix = Path(str(call.get("audio") or ".m4a")).suffix or str(call.get("audio") or ".m4a")
        run_task(dialog, lambda: api.get_bytes(call["audio_url"], timeout=15), lambda data: play_voice(data, suffix),
                 title="Voice message")

    def send(status):
        text = reply.currentText().strip() if status == "coming" else ""
        def done(_r):
            on_answered()
            dialog.accept()
        def call_api():
            return api.post(f"/kiosk-cash/help/{call['id']}/answer", {"status": status, "reply": text}, timeout=10)
        run_task(dialog, call_api, done, buttons=(coming, resolved), title="Answer kiosk")

    play.clicked.connect(play_message)
    coming.clicked.connect(lambda: send("coming"))
    resolved.clicked.connect(lambda: send("resolved"))
    close.clicked.connect(dialog.reject)
    return dialog
