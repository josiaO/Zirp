"""Capture photos taken on an Edge Node reach the Site Server.

A car read at an Edge Node's gate had its photos only on that node's disk,
while the kiosk and the Site Server looked on the Site Server's disk and showed
no snapshot. The node now hands each finished photo over through the shared
database (``media_transfers``) and the Site Server writes it to its own folder.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

JPEG = b"\xff\xd8\xff\xe0" + b"photo" * 50


@pytest.fixture()
def site(tmp_path, monkeypatch):
    from app.config import settings
    from app.db import Base
    from app.models import Camera, Gate, Site
    from app.services import media_transfer

    engine = create_engine(f"sqlite:///{(tmp_path / 'site.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    node_dir, server_dir = tmp_path / "node", tmp_path / "server"
    (node_dir / "media").mkdir(parents=True)
    (server_dir / "media").mkdir(parents=True)
    with Session() as db:
        if db.get(Site, 1) is None:
            db.add(Site(id=1, name="Test site"))
        db.add_all([Gate(id=1, name="Gate A", site_id=1), Gate(id=2, name="Gate B", site_id=1)])
        db.flush()
        db.add_all([
            Camera(id=1, name="A in", gate_id=1, site_id=1, lane_direction="ENTRY", ip_address="192.0.2.11"),
            Camera(id=3, name="B in", gate_id=2, site_id=1, lane_direction="ENTRY", ip_address="192.0.2.13"),
        ])
        db.commit()

    roles = {"node": True}
    monkeypatch.setattr("app.services.node_scope.is_processing_node", lambda: roles["node"])
    # This node runs gate B (camera 3) only.
    monkeypatch.setattr("app.services.node_scope.camera_active_on_this_installation",
                        lambda camera, db=None: int(camera.gate_id or 0) == 2)

    def be(role: str) -> None:
        roles["node"] = role == "node"
        folder = node_dir if role == "node" else server_dir
        monkeypatch.setattr(type(settings), "media_dir", property(lambda self: folder / "media"))
        monkeypatch.setattr(type(settings), "data_dir", property(lambda self: folder))

    be("node")
    return Session, be, node_dir / "media", server_dir / "media", media_transfer


def _capture(Session, *, camera_id: int, name: str, state: str = "STORED", age: timedelta = timedelta(0)):
    from app.models import VehicleCapture

    with Session() as db:
        row = VehicleCapture(camera_id=camera_id, plate="TEST1", snapshot_path=f"snapshots/{name}",
                             crop_path=f"crops/{name}", evidence_state=state,
                             created_at=datetime.now(timezone.utc) - age)
        db.add(row)
        db.commit()
        return row.id


def _photos(media: Path, name: str) -> None:
    for kind in ("snapshots", "crops"):
        (media / kind).mkdir(exist_ok=True)
        (media / kind / name).write_bytes(JPEG)


def test_node_photo_reaches_the_site_server(site):
    Session, be, node_media, server_media, mt = site
    _photos(node_media, "car-b.jpg")
    _capture(Session, camera_id=3, name="car-b.jpg")
    with Session() as db:
        assert mt.run_once(db) == 2                     # snapshot + crop offered
    be("server")
    assert not (server_media / "snapshots" / "car-b.jpg").exists()
    with Session() as db:
        assert mt.run_once(db) == 2
    assert (server_media / "snapshots" / "car-b.jpg").read_bytes() == JPEG
    assert (server_media / "crops" / "car-b.jpg").read_bytes() == JPEG
    from app.models import MediaTransfer

    with Session() as db:
        assert db.scalars(select(MediaTransfer)).all() == []     # a hand-off, not storage


def test_only_this_nodes_cameras_are_sent(site):
    Session, be, node_media, server_media, mt = site
    _photos(node_media, "car-a.jpg")
    _capture(Session, camera_id=1, name="car-a.jpg")             # gate A: not this node's
    with Session() as db:
        assert mt.run_once(db) == 0


def test_photos_still_being_written_are_waited_for(site):
    Session, be, node_media, server_media, mt = site
    _capture(Session, camera_id=3, name="slow.jpg", state="PENDING")
    with Session() as db:
        assert mt.run_once(db) == 0
    _photos(node_media, "slow.jpg")
    from app.models import VehicleCapture

    with Session() as db:
        db.get(VehicleCapture, 1).evidence_state = "STORED"
        db.commit()
    with Session() as db:
        assert mt.run_once(db) == 2                     # not skipped while it was PENDING


def test_backfill_covers_recent_cars_and_survives_restarts(site):
    Session, be, node_media, server_media, mt = site
    _photos(node_media, "old.jpg")
    _photos(node_media, "recent.jpg")
    _capture(Session, camera_id=3, name="old.jpg", age=timedelta(days=10))
    _capture(Session, camera_id=3, name="recent.jpg", age=timedelta(hours=5))
    with Session() as db:
        assert mt.run_once(db) == 2                     # the recent car only
        assert mt.run_once(db) == 0                     # cursor saved: nothing twice


def test_server_writes_a_waiting_photo_when_it_is_asked_for(site):
    Session, be, node_media, server_media, mt = site
    _photos(node_media, "now.jpg")
    _capture(Session, camera_id=3, name="now.jpg")
    with Session() as db:
        mt.run_once(db)
    be("server")
    with Session() as db:
        path = mt.materialize(db, "snapshots", "now.jpg")
    assert path is not None and path.read_bytes() == JPEG


@pytest.mark.parametrize("ref", ["../secrets/x.jpg", "snapshots/../../x.jpg", "receipts/a.jpg", "snapshots/a.exe", "snapshots/a/b.jpg"])
def test_hand_off_never_writes_outside_the_photo_folders(site, ref):
    Session, be, node_media, server_media, mt = site
    from app.models import MediaTransfer

    be("server")
    with Session() as db:
        db.add(MediaTransfer(ref=ref, data=JPEG, node_id="x"))
        db.commit()
        assert mt.receive_photos(db) == 0
        assert db.scalars(select(MediaTransfer)).all() == []
    assert list(server_media.rglob("*.jpg")) == []
