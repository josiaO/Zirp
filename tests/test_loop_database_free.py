"""No database query on the event loop that carries live video, the screens and the API.

The rest of ``test_audit_2026_12.py`` looks at the source. Here a car is really
taken through every camera path, with a listener on the database engine that
notes each query made by the main loop's thread. Only the camera, the plate
model, the printer and the barrier are stand-ins.
"""

from __future__ import annotations

import ast
import asyncio
import threading
import traceback
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app import db as app_db
from app.db import Base
from app.infrastructure.hardware.receipt_printers import SimulatedKioskPrinter
from app.models import Camera, Gate, ParkingSession, Site
from app.services import capture_calibration, hybrid_fusion, runtime_settings
from app.services.dedup import camera_events, native_callbacks
from app.services.gates import GateCommandResult
from app.services.recognition_runtime import runtime

REPO = Path(__file__).resolve().parents[1]
PLATE = "T000TEST"
BOX = {"x1": 100, "y1": 150, "x2": 280, "y2": 190, "image_width": 640, "image_height": 360}


def _picture(shade=90) -> bytes:
    out = BytesIO()
    Image.new("RGB", (640, 360), (shade, shade, shade)).save(out, format="JPEG")
    return out.getvalue()


@pytest.fixture()
def site(tmp_path, monkeypatch):
    from app import api_main as api
    from app.config import Settings
    from app.services import modules, queues, read_budget, simulation

    engine = create_engine(f"sqlite:///{(tmp_path / 'site.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    old = app_db.SessionLocal.kw["bind"]
    app_db.SessionLocal.configure(bind=engine)
    with app_db.SessionLocal() as db:
        db.add(Site(id=1, name="Test"))
        db.add(Gate(id=1, name="Entry", site_id=1))
        db.commit()
        db.add(Camera(id=1, name="Entry", ip_address="192.0.2.1", site_id=1, gate_id=1, sdk_handle=7, enabled=True,
                      recognition_mode="FASTALPR_ONLY", lane_direction="ENTRY", adapter_id="hvx"))
        db.commit()

    on_loop: list[str] = []
    loop_thread: list[int] = []

    def note(*_args):
        if loop_thread and threading.get_ident() == loop_thread[0] and asyncio._get_running_loop() is not None:
            frames = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_stack()
                      if "app" in Path(f.filename).parts or "runtime_parts" in f.filename]
            on_loop.append(" < ".join(reversed(frames[-4:])))

    for name in ("before_cursor_execute", "commit", "rollback"):
        event.listen(engine, name, note)

    hvx = AsyncMock()
    hvx.drain_events.return_value = []
    hvx.handle_for_ip.return_value = 7
    hvx.live_jpeg.return_value = _picture(120)
    hvx.event_jpeg.return_value = _picture()
    hvx.event_crop.return_value = b""
    read = {"ok": True, "backend": "fastalpr", "plates": [],
            "best": {"plate": PLATE, "plate_normalized": PLATE, "confidence": 0.99, "bbox": BOX}}
    monkeypatch.setattr(api, "HVXHostClient", lambda: hvx)
    monkeypatch.setattr("app.services.alpr.recognize_arrival_bytes", lambda *a, **k: read)
    monkeypatch.setattr("app.services.alpr.locate_plate_boxes", lambda *a, **k: ([dict(BOX, confidence=0.9)], {"available": True, "image_width": 640}))
    monkeypatch.setattr("app.application.live_parking.receipt_printer_for", lambda *a: SimulatedKioskPrinter())
    opened = AsyncMock(return_value=GateCommandResult(True, True, "test", "t"))
    monkeypatch.setattr(simulation, "_pulse_gate", opened)
    monkeypatch.setattr(Settings, "media_dir", property(lambda _s: tmp_path))

    def forget():
        native_callbacks._seen.clear()
        camera_events._seen.clear()
        runtime.reset()
        hybrid_fusion.reset()
        runtime_settings.invalidate()
        capture_calibration._cache.clear()
        modules._config_cache.clear()
        api._watch_cameras.clear()
        api._local_alpr_ticks.clear() if hasattr(api, "_local_alpr_ticks") else None
        read_budget.new_car(1)
        from app.recognition_worker import _owns_cache
        _owns_cache.clear()

    class Site_:
        pass

    this = Site_()
    this.api, this.hvx, this.opened, this.on_loop = api, hvx, opened, on_loop

    def run(work):
        async def go():
            loop_thread[:] = [threading.get_ident()]
            await work()
            for _ in range(200):          # tasks the work started
                rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                if not rest:
                    break
                await asyncio.wait(rest, timeout=0.1)
        forget()
        asyncio.run(go())
        loop_thread.clear()

    this.run = run

    def plates():
        with app_db.SessionLocal() as db:
            return [row.plate for row in db.scalars(select(ParkingSession))]

    this.plates = plates
    yield this
    forget()
    app_db.SessionLocal.configure(bind=old)
    engine.dispose()


EVENT = {"image_id": 5, "capture_token": "one", "plate": PLATE, "score": 0.99, "have_vehicle": True, "bbox": BOX}


@pytest.mark.parametrize("later", [False, True], ids=["at once", "in a task"])
@pytest.mark.parametrize("mode", ["NATIVE_ONLY", "FASTALPR_ONLY", "HYBRID"])
def test_a_camera_event(site, mode, later):
    with app_db.SessionLocal() as db:
        db.get(Camera, 1).recognition_mode = mode
        db.commit()
    site.hvx.drain_events.side_effect = [[dict(EVENT)], []]
    site.run(lambda: site.api._drain_camera_events(1, 7, defer_local_alpr=later))
    assert site.plates() == [PLATE] and site.opened.await_count == 1      # the car really went through
    assert site.on_loop == []


def test_reads_that_zirp_starts_itself(site):
    """The loop's rising edge, the calibration's live frame, and a car on a plain video camera."""
    from types import SimpleNamespace

    site.run(lambda: site.api._read_presence_now(1, 7))
    assert site.plates() == [PLATE]
    assert site.on_loop == []
    site.run(lambda: site.api._read_presence_now(1, 7, background=True))
    assert site.on_loop == []
    site.run(lambda: site.api._read_fallback_frame(1, SimpleNamespace(jpeg=_picture(60), boxes=[BOX])))
    assert site.on_loop == []


def test_live_video_reads(site, monkeypatch):
    monkeypatch.setattr(site.api, "_current_recognition_jpeg", lambda _c: _picture(77))
    monkeypatch.setattr(site.api, "_video_arrival_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(runtime_settings, "get", lambda name, _get=runtime_settings.get: "camera" if name == "capture_trigger" else _get(name))
    site.run(lambda: site.api._maybe_watch_local_alpr(1, 7))
    assert site.plates() == [PLATE] and site.on_loop == []
    with app_db.SessionLocal() as db:
        db.get(Camera, 1).sdk_handle = None
        db.commit()
    site.run(lambda: site.api._maybe_local_ipcam_alpr(1))
    assert site.on_loop == []


def test_the_arrival_check_on_every_frame(site):
    from types import SimpleNamespace

    site.run(lambda: site.api._video_arrival_ready(SimpleNamespace(id=1), _picture(33)))
    assert site.on_loop == []


def test_plate_events_from_a_network_camera(site):
    site.run(lambda: site.api._onvif_capture(1, dict(EVENT), _picture()))
    assert site.plates() == [PLATE] and site.on_loop == []


def test_reads_waiting_in_the_queue(site, monkeypatch):
    """What the Recognition Worker read, and a barrier decision that is tried again."""
    import time

    from app.models import VehicleCapture
    from app.services import events, queues

    done: list[int] = []
    waiting = [{"id": 1, "kind": "recognition", "ts": time.time(), "payload": {}}]

    class Box:
        def pending(self, limit):
            left = [i for i in waiting if i["id"] not in done]
            if not left:
                raise asyncio.CancelledError
            return left

        def ack(self, item, processed_key=None):
            done.append(item)

        change_token = staticmethod(lambda: object())
        was_processed = staticmethod(lambda _k: False)
        note_failure = staticmethod(lambda: None)
        depth = staticmethod(lambda: 0)

    monkeypatch.setattr(queues, "parking_outbox", Box)
    monkeypatch.setattr(events, "recognition_from_outbox", lambda item: None if item["kind"] == "plate-event" else {
        "camera_id": 1, "event_id": "read-1", "plate": PLATE, "raw_plate": PLATE, "confidence": 0.99, "bbox": BOX})
    monkeypatch.setattr("app.services.db_link.handle_outbox_failure", lambda _b, _i, exc: (_ for _ in ()).throw(exc))

    async def loop():
        with pytest.raises(asyncio.CancelledError):
            await site.api._outbox_loop()

    site.run(loop)
    assert site.plates() == [PLATE] and site.on_loop == []
    with app_db.SessionLocal() as db:
        capture = db.scalar(select(VehicleCapture.id))
    waiting.append({"id": 2, "kind": "plate-event", "ts": time.time(),
                    "payload": {"camera_id": 1, "gate_id": 1, "plate": PLATE, "side": "ENTRY", "capture_id": capture}})
    site.run(loop)
    assert done == [1, 2] and site.on_loop == []


def test_camera_sign_in_and_network_camera_check(site, monkeypatch):
    from types import SimpleNamespace

    from app.services import onvif_runtime

    adapter = SimpleNamespace(id="hvx", capabilities=AsyncMock(return_value={"sdk_login": True}),
                              connect=AsyncMock(return_value={"connected": True, "handle": 9}))
    monkeypatch.setattr(site.api, "camera_adapter_for", lambda _c: adapter)
    monkeypatch.setattr(site.api, "_sdk_handle_conflict", AsyncMock(return_value=""))
    monkeypatch.setattr(site.api, "tcp_open", AsyncMock(return_value=True))
    site.api._hvx_restore_attempts.clear()
    site.run(lambda: site.api._restore_hvx_sessions({"available": True, "connections": []}))
    with app_db.SessionLocal() as db:
        assert db.get(Camera, 1).sdk_handle == 9
    assert site.on_loop == []
    adapter.connect.side_effect = OSError("camera went away")
    site.api._hvx_restore_attempts.clear()
    site.run(lambda: site.api._restore_hvx_sessions({"available": True, "connections": []}))
    site.run(lambda: onvif_runtime.reconcile(app_db.short_session))
    assert site.on_loop == []


def test_the_source_opens_no_session_the_plain_way_on_the_loop():
    """``with ... as db`` in an async function of the camera side holds the loop, whatever the factory is called."""
    found = []
    files = [*(REPO / "app" / "api" / "runtime_parts").glob("0[1-5]*.py"),
             *(REPO / "app" / "services" / f"{name}.py" for name in ("hybrid_fusion", "onvif_runtime"))]
    assert len(files) > 8

    def walk(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                walk(child, None)
                continue
            if isinstance(child, ast.AsyncFunctionDef):
                walk(child, None if "decision_loop" in ast.dump(ast.Module(child.decorator_list, [])) else child.name)
                continue
            if owner and isinstance(child, ast.With) and any(getattr(i.optional_vars, "id", "") == "db" for i in child.items):
                found.append(owner)
            walk(child, owner)

    for path in files:
        walk(ast.parse(path.read_text(encoding="utf-8")), None)
    assert found == []
