"""Pictures of the desktop's screen states, made without a server: python tools/desktop_state_pictures.py

One picture per page in docs/ui-states: first read, nothing there yet, failed with
nothing to show, failed with the last good rows kept. Made-up data only.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
os.environ["ProgramData"] = tempfile.mkdtemp(prefix="zirp-state-pictures")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import pytest  # noqa: E402
import test_desktop_page_states as cases  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from app.desktop.theme import apply_appearance  # noqa: E402

WIDE, HIGH, GAP, HEAD = 960, 560, 16, 30
DOWN = cases.FAILURES["unreachable"]
BESIDE = {"/payments/health": {}, "/users/": {}}         # read next to the list, with another shape


def picture(page, last=None) -> QPixmap:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(page)
    area.resize(WIDE, HIGH)
    area.show()
    for _ in range(4):
        QApplication.processEvents()
    if last is not None:
        last()                  # a page reads again as it is shown
        QApplication.processEvents()
    shot = area.grab()
    area.takeWidget()
    page.setParent(None)
    return shot


def sheet(name: str, shots: list[tuple[str, QPixmap]], folder: Path) -> Path:
    rows = (len(shots) + 1) // 2
    out = QPixmap(2 * WIDE + 3 * GAP, rows * (HIGH + HEAD + GAP) + GAP)
    out.fill(QColor("#ffffff"))
    paint = QPainter(out)
    font = paint.font()
    font.setPixelSize(18)
    font.setBold(True)
    paint.setFont(font)
    paint.setPen(QColor("#222222"))
    for at, (words, shot) in enumerate(shots):
        x, y = GAP + (at % 2) * (WIDE + GAP), GAP + (at // 2) * (HIGH + HEAD + GAP)
        paint.drawText(x, y + 20, f"{name}: {words}")
        paint.drawPixmap(x, y + HEAD, shot.scaled(WIDE, HIGH, Qt.AspectRatioMode.KeepAspectRatio))
        paint.drawRect(x, y + HEAD, WIDE, HIGH)
    paint.end()
    path = folder / f"{name.lower().replace(' ', '-')}.png"
    out.scaledToWidth(1400, Qt.TransformationMode.SmoothTransformation).save(str(path))
    return path


def read(page, load: str) -> None:
    getattr(page, load)()


def main() -> int:
    folder = ROOT / "docs" / "ui-states"
    folder.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance()
    apply_appearance(app, "Light")
    pages = {name: (make, "refresh", path, rows, [] if isinstance(rows, list) else None) for name, (make, path, rows) in cases.LISTS.items()}
    boxes = {"Tariffs": ("tariff", "load_tariff"), "Daily close": ("daily close", "refresh"), "Setup checklist": ("checklist", "load"),
             "Integrations": ("overview", "load"), "Owner digest": ("digest", "load"), "Kiosk settings": ("kiosks", "load")}
    pages.update({name: (cases.BOXES[key][0], load, "/", cases.BOXES[key][2], None) for name, (key, load) in boxes.items()})
    pages["System Health"] = (lambda: cases.desktop.SystemHealth(), "refresh", "/health", {"state": "READY", "ok": True}, None)
    for name, (make, load, path, rows, empty) in pages.items():
        with pytest.MonkeyPatch.context() as patch:
            server = cases.server.__wrapped__(patch) if hasattr(cases.server, "__wrapped__") else cases.server.__pytest_wrapped__.obj(patch)
            load = load if hasattr(make(), load) else "load"
            shots = []
            patch.setattr(cases.common, "TASKS_INLINE", True)
            for words, answer in (("first read", None), ("nothing there yet", empty), ("failed, nothing to show", DOWN),
                                  ("failed, last good data kept", "after")):
                if words == "nothing there yet" and answer is None:
                    continue
                server.answers = {**BESIDE, path: rows if answer in (None, "after") else answer}
                page = make()
                panel = cases.panel_of(page)
                if words != "first read":
                    read(page, load)
                    if answer == "after":
                        server.answers = {**BESIDE, path: DOWN}
                        read(page, load)
                def first_read(panel=panel):
                    panel.has_data = False
                    panel.show_loading()
                shots.append((words, picture(page, first_read if words == "first read" else None)))
            print(sheet(name, shots, folder).name, flush=True)
    with pytest.MonkeyPatch.context() as patch:
        others(cases.server.__wrapped__(patch) if hasattr(cases.server, "__wrapped__") else cases.server.__pytest_wrapped__.obj(patch), patch, folder)
    return 0


def others(server, patch, folder: Path) -> None:
    """Pages whose parts are read one by one, and signing in."""
    desktop, live = cases.desktop, {"vehicles_inside": 3, "unpaid_active": 1, "cameras": 2, "sdk_connected": 2, "lanes": [], "alerts": [], "entries_today": 5}
    patch.setattr(desktop.Dashboard, "refresh", lambda _self, summary=True: None)
    shots = []
    for words in ("first read", "not set up yet", "failed, nothing to show", "failed, last good data kept"):
        page = desktop.Dashboard()
        page._auto.stop()
        if words == "first read":
            page.state.show_loading()
        elif words == "not set up yet":
            page._apply({})
            page._apply({"cameras": 0})
        else:
            if "last" in words:
                page._apply(live)
            page._read("live", DOWN)
        shots.append((words, picture(page)))
    print(sheet("Dashboard", shots, folder).name, flush=True)

    server.answers = {"/": DOWN}
    page = cases.manager.ManagerPage()
    page.refresh()
    print(sheet("Manager", [("failed, nothing to show", picture(page))], folder).name, flush=True)

    patch.setattr(desktop.Login, "_prefill", lambda _self: None)
    patch.setattr(desktop.Login, "_kiosk_auto_sign_in", lambda _self: None)
    shots = []
    for words, error in (("wrong password", cases.ApiError(401, "Invalid username or password")),
                         ("locked out", cases.ApiError(429, "Too many failed sign-in attempts. Try again in 40 seconds.")),
                         ("server cannot be reached", DOWN), ("another release", None)):
        page = desktop.Login()
        page.pwd.setText("typed")
        if error is None:
            page._show_release({"release": "9.0.0"})
            page.release_note.setText(desktop.release_difference("1.0.0", "1.1.0"))
            page.release_note.show()
        else:
            page._login_failed(error, str(error))
            page.server_btn.setVisible(error is DOWN)           # as on an Operator Workstation
        shots.append((words, picture(page)))
    print(sheet("Sign in", shots, folder).name, flush=True)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
