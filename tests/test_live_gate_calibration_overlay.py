"""Live Gates shows a camera's capture zone whether or not the calibration is switched on.

A site drew zones on two cameras and saved them with "Use the capture zone and
limits below" unticked. Live Gates drew the zone only for an applied
calibration, so the zones looked lost. An unused zone is now drawn dashed and
grey with a caption saying how to use it; an applied one stays yellow.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

ZONE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _frame() -> bytes:
    image = QImage(640, 360, QImage.Format.Format_RGB32)
    image.fill(QColor(40, 40, 40))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPEG")
    return bytes(buffer.data())


def _painted(app, config: dict) -> QImage:
    from app.desktop.live_pane import CameraLivePane

    pane = CameraLivePane("Left")
    pane._calib = {"config": config, "plates": [], "phase": ""}
    pane.resize(800, 600)
    pane._set_pixmap(pane.video, _frame(), None)
    return pane.video.pixmap().toImage()


def _count(image: QImage, test) -> int:
    return sum(1 for x in range(0, image.width(), 2) for y in range(0, image.height(), 2)
               if test(QColor(image.pixel(x, y))))


def _yellow(c: QColor) -> bool:
    return c.red() > 200 and c.green() > 150 and c.blue() < 80


def _grey(c: QColor) -> bool:
    return 150 <= c.red() <= 190 and abs(c.red() - c.green()) < 12 and abs(c.red() - c.blue()) < 12


def test_applied_zone_is_yellow(app):
    image = _painted(app, {"enabled": True, "zone": ZONE, "version": 3, "enforce": {}})
    assert _count(image, _yellow) > 100


def test_saved_but_unused_zone_is_still_visible_and_marked(app):
    image = _painted(app, {"enabled": False, "zone": ZONE, "trigger_line": {"y": 0.5}, "version": 2, "enforce": {}})
    assert _count(image, _yellow) == 0              # not shown as an applied zone
    assert _count(image, _grey) > 100               # but visible


def test_unused_zone_caption_says_how_to_use_it():
    import inspect

    from app.desktop import live_pane

    source = inspect.getsource(live_pane.CameraLivePane._paint_calibration)
    assert "Zone saved, not in use: tick 'Use the capture zone' in calibration" in source
    from app.desktop.i18n_sw import KISWAHILI

    assert "Zone saved, not in use: tick 'Use the capture zone' in calibration" in KISWAHILI
    assert "Calibrated v{}" in KISWAHILI


def test_no_calibration_draws_nothing(app):
    image = _painted(app, {"enabled": False, "zone": [], "version": 0, "enforce": {}})
    assert _count(image, _yellow) == 0
    assert _count(image, _grey) < 40                # only the caption text


def test_saving_an_unused_zone_asks_to_use_it():
    import inspect

    from app.desktop.calibration import CalibrationWindow

    source = inspect.getsource(CalibrationWindow.save)
    assert "Use them for this camera now?" in source
    assert 'payload["enabled"] = True' in source


class _Stream:
    """A stream that never delivers; only start_live's bookkeeping matters here."""

    def __init__(self, _camera_id):
        from types import SimpleNamespace

        self.frame = self.failed = SimpleNamespace(connect=lambda _slot: None)

    def start(self): ...
    def stop(self): ...
    def isRunning(self): return False
    def wait(self, _ms=0): return True


def _live_pane(app, monkeypatch, down: set):
    from app.desktop import live_pane

    class Api:
        def get(self, path, timeout=0):
            name = path.rsplit("/", 1)[1]
            if name in down:
                raise RuntimeError("no answer")
            if name == "calibration":
                return {"calibration": {"enabled": True, "zone": ZONE, "version": 1}}
            return {}

    monkeypatch.setattr(live_pane, "MjpegStream", _Stream)
    pane = live_pane.CameraLivePane("Left")
    monkeypatch.setattr(pane, "_runtime_api", lambda: Api())
    pane.camera = {"id": 1}
    pane.show()
    return pane


def _until(app, condition, seconds=4.0) -> bool:
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return condition()


def test_lines_stay_when_the_video_reconnects(app, monkeypatch):
    down: set = set()
    pane = _live_pane(app, monkeypatch, down)
    try:
        pane.start_live()
        assert _until(app, lambda: pane._calib["config"].get("zone") == ZONE)
        down.update({"calibration", "live"})             # nothing answers during the reconnect
        pane.start_live()
        assert pane._calib["config"].get("zone") == ZONE
        pane.camera = {"id": 2}                          # another camera never shows these lines
        pane.start_live()
        assert pane._calib["config"] == {}
    finally:
        pane.stop_live(); pane.hide()


def test_lines_load_when_only_the_plate_boxes_fail(app, monkeypatch):
    pane = _live_pane(app, monkeypatch, {"live"})
    try:
        pane.start_live()
        assert _until(app, lambda: pane._calib["config"].get("zone") == ZONE)
    finally:
        pane.stop_live(); pane.hide()
