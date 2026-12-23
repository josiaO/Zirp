"""One waiting car = one capture record, and its plate fills the picture.

On a live site 3.6% of the records were the same plate stored again within
30 s: the repeat guard skipped every read confirmed by Zirp's own reader. The
stored crop kept a 24% margin, so the plate filled about half of the box.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from io import BytesIO

import pytest
from PIL import Image

from app.services import captures
from test_visit_best_read import _rows, lane  # noqa: F401  (fixture)

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


@pytest.fixture(autouse=True)
def _forget_sightings():
    captures._LAST_SIGHTING.clear()
    yield
    captures._LAST_SIGHTING.clear()


@pytest.fixture()
def exits(lane, monkeypatch):  # noqa: F811
    db, read = lane
    monkeypatch.setattr("app.services.modules.is_enabled", lambda *a, **k: True)
    monkeypatch.setattr("app.services.dedup.camera_events.seen", lambda **k: False)
    calls = []

    async def fake_exit(db, *, camera, capture, gate, source, event_id=""):
        calls.append((capture.id, event_id))
        return {"ok": True, "reason": "test"}

    monkeypatch.setattr("app.application.live_parking.handle_live_exit", fake_exit)
    from app.services.recognition_runtime import runtime

    def again(plate, conf, image_id, *, held=False):
        # What the site saw: every camera trigger opened a new lane visit.
        visit = runtime.lane(44).visit
        visit.reset(0.0)
        visit.observe(presence=True, native_event=True)
        return asyncio.run(read(plate, conf, image_id, held=held))

    return db, again, calls


def test_a_waiting_car_is_stored_once_but_every_read_is_decided(exits):
    db, read, calls = exits
    for image in range(1, 5):
        read("T120ABC", 0.95, image)
    [row] = _rows(db)
    assert [capture for capture, _ in calls] == [row.id] * 4
    # A fresh event each time: the exit answers one event only once, so a car
    # that paid while waiting would otherwise stay denied.
    repeats = [event for _, event in calls[1:]]
    assert all(repeats) and len(set(repeats)) == 3 and all(len(e) <= 64 for e in repeats)


def test_a_paid_car_leaves_on_its_next_read(monkeypatch):
    """The real exit controller: denied, paid, then let out by a repeat event."""
    import test_parking_exit as base

    case = next(obj for obj in vars(base).values()
                if isinstance(obj, type) and hasattr(obj, "test_paid_exit_re_evaluates_previous_denial"))
    result = case("test_paid_exit_re_evaluates_previous_denial").run()
    assert result.wasSuccessful(), result.failures + result.errors


def test_another_plate_is_another_record(exits):
    db, read, _ = exits
    read("T120ABC", 0.95, 1)
    read("T121ABC", 0.95, 2)            # one character apart: may be the next car
    assert [row.plate for row in _rows(db)] == ["T120ABC", "T121ABC"]


def test_the_same_car_coming_back_later_is_a_new_record(exits):
    db, read, _ = exits
    read("T120ABC", 0.95, 1)
    [row] = _rows(db)
    row.created_at = row.created_at - timedelta(minutes=5)
    db.commit()
    read("T120ABC", 0.95, 2)
    assert len(_rows(db)) == 2


def test_a_long_wait_stays_one_record_while_the_car_keeps_being_seen(exits, monkeypatch):
    db, read, _ = exits
    read("T120ABC", 0.95, 1)
    read("T120ABC", 0.95, 2)            # seen just now
    [row] = _rows(db)
    row.created_at = row.created_at - timedelta(seconds=90)
    db.commit()
    read("T120ABC", 0.95, 3)
    assert len(_rows(db)) == 1


def test_a_weaker_repeat_never_puts_an_accepted_car_on_hold(exits):
    db, read, calls = exits
    read("T120ABC", 0.95, 1)
    read("T120ABC", 0.55, 2, held=True)
    [row] = _rows(db)
    assert not (row.bbox or {}).get("needs_review") and len(calls) == 1


def test_a_held_record_is_not_reused(exits, monkeypatch):
    db, read, calls = exits
    monkeypatch.setattr(captures.settings, "native_repeat_window_seconds", 0.0001)
    read("T120ABC", 0.55, 1, held=True)
    read("T120ABC", 0.97, 2)
    assert calls, "the confident read must reach the exit"


def test_zero_switches_the_rule_off(exits, monkeypatch):
    db, read, _ = exits
    monkeypatch.setattr(captures.settings, "capture_repeat_gap_seconds", 0.0)
    monkeypatch.setattr(captures.settings, "native_repeat_window_seconds", 0.0001)
    read("T120ABC", 0.95, 1)
    read("T120ABC", 0.95, 2)
    assert len(_rows(db)) == 2


# ------------------------------------------------------------ plate picture

def _scene(quad, colour=(40, 190, 235)):
    frame = np.full((720, 1280, 3), 45, np.uint8)
    cv2.fillConvexPoly(frame, np.array(quad, np.int32), colour)
    centre = np.mean(quad, axis=0)
    for step in range(-3, 4):               # dark characters
        cv2.rectangle(frame, tuple(int(v) for v in centre + (step * 22 - 6, -16)),
                      tuple(int(v) for v in centre + (step * 22 + 6, 16)), (20, 20, 20), -1)
    ok, data = cv2.imencode(".jpg", frame, [1, 95])
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    return data.tobytes(), {"x1": min(xs), "y1": min(ys), "x2": max(xs), "y2": max(ys),
                            "image_width": 1280, "image_height": 720}


def _share_of_plate(jpeg):
    lit = np.asarray(Image.open(BytesIO(jpeg)).convert("L")) > 100
    return float(lit.mean())


STRAIGHT = [(500, 300), (700, 300), (700, 400), (500, 400)]
TILTED = [(500, 300), (700, 325), (700, 425), (500, 400)]


@pytest.mark.parametrize("quad,colour", [(STRAIGHT, (40, 190, 235)), (TILTED, (40, 190, 235)), (TILTED, (225, 225, 225))])
def test_the_plate_fills_the_picture(quad, colour):
    jpeg, box = _scene(quad, colour)
    loose, tight = captures._crop_from_bbox(jpeg, box), captures.plate_picture(jpeg, box)
    assert _share_of_plate(loose) < 0.45
    assert _share_of_plate(tight) > 0.60             # the rest is characters and a thin edge
    assert max(Image.open(BytesIO(tight)).size) <= 640


def test_straightening_never_cuts_inside_the_detected_box():
    from app.services.plate_crop import find_corners

    frame = np.full((200, 400, 3), 45, np.uint8)
    frame[60:140, 100:260] = (40, 190, 235)          # only half of the plate is lit
    assert find_corners(frame, (100, 60, 320, 140)) is None


def test_a_box_around_the_whole_car_is_refused():
    jpeg, _ = _scene(STRAIGHT)
    assert captures.plate_picture(jpeg, {"x1": 50, "y1": 50, "x2": 1200, "y2": 700}) == b""
    assert captures.plate_picture(b"not a picture", {"x1": 1, "y1": 1, "x2": 90, "y2": 40}) == b""


def test_the_reader_still_gets_its_wide_margin():
    jpeg, box = _scene(STRAIGHT)
    assert captures.PLATE_CROP_PAD == 0.24
    assert Image.open(BytesIO(captures._crop_from_bbox(jpeg, box))).width > 280
