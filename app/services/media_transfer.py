"""Capture photos taken on an Edge Node reach the Site Server.

An Edge Node writes its capture photos (zone snapshot, plate crop) on its own
disk, but the Site Server, the kiosk and the portal serve photos from the Site
Server's disk. Without a hand-off, a car read at an Edge Node's gate showed no
photo anywhere but on that node, although the shared database said
``evidence_state = STORED``.

The hand-off uses the database link every Edge Node already has (no extra
credential, no file share): the node copies each finished photo into
``media_transfers``; the Site Server writes it to its own photo folder and
deletes the row. If the server is down the rows wait; if the node restarts it
resumes from a saved cursor. All functions here are synchronous: run them in a
worker thread, never on the event loop.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

log = logging.getLogger("smartpark.media_transfer")

KINDS = frozenset({"snapshots", "crops"})
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.jpg$")
MAX_BYTES = 8 * 1024 * 1024
BACKFILL_DAYS = 3
BATCH = 40
# Evidence still PENDING after this long is taken as never coming (writer died).
PENDING_GIVE_UP_SECONDS = 120


def safe_ref(ref: str) -> tuple[str, str] | None:
    """(kind, name) for a capture photo reference, or None when it is not one."""
    text = str(ref or "").replace("\\", "/").strip().lstrip("/")
    parts = text.split("/")
    if len(parts) != 2:
        return None
    kind, name = parts
    if kind not in KINDS or not _SAFE_NAME.match(name) or ".." in name:
        return None
    return kind, name


def _media_root() -> Path:
    from app.config import settings

    return Path(settings.media_dir)


# ------------------------------------------------------------------ Edge Node side

def _state_path() -> Path:
    from app.config import settings

    return Path(settings.data_dir) / "media_transfer_state.json"


def _load_cursor() -> int | None:
    try:
        value = json.loads(_state_path().read_text(encoding="utf-8")).get("cursor")
        return int(value) if value is not None else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _save_cursor(cursor: int) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".part")
    temporary.write_text(json.dumps({"cursor": int(cursor), "saved_at": time.time()}), encoding="utf-8")
    temporary.replace(path)


def _node_camera_ids(db: Session) -> list[int]:
    from app.models import Camera
    from app.services.node_scope import camera_active_on_this_installation

    return [int(c.id) for c in db.scalars(select(Camera)).all() if camera_active_on_this_installation(c, db=db)]


def _initial_cursor(db: Session, camera_ids: list[int]) -> int:
    """Start just before the last few days, so cars already missing photos get them."""
    from app.models import VehicleCapture

    since = datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)
    first = db.scalar(
        select(func.min(VehicleCapture.id)).where(
            VehicleCapture.camera_id.in_(camera_ids), VehicleCapture.created_at >= since,
        )
    )
    if first is not None:
        return int(first) - 1
    newest = db.scalar(select(func.max(VehicleCapture.id)))
    return int(newest or 0)


def _read_photo(ref: str) -> bytes | None:
    if safe_ref(ref) is None:
        return None
    path = _media_root() / ref
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return data if data[:2] == b"\xff\xd8" else None


def offer_new_photos(db: Session, *, node_id: str = "") -> int:
    """Edge Node: copy finished photos of this node's captures into the hand-off table.

    Returns how many photos were offered. Stops at a capture whose photos are
    still being written, so none is skipped.
    """
    from app.config import settings
    from app.models import MediaTransfer, VehicleCapture
    from app.services.evidence import PENDING

    camera_ids = _node_camera_ids(db)
    if not camera_ids:
        return 0
    cursor = _load_cursor()
    if cursor is None:
        cursor = _initial_cursor(db, camera_ids)
        _save_cursor(cursor)
    rows = db.execute(
        select(VehicleCapture.id, VehicleCapture.snapshot_path, VehicleCapture.crop_path,
               VehicleCapture.evidence_state, VehicleCapture.created_at)
        .where(VehicleCapture.camera_id.in_(camera_ids), VehicleCapture.id > cursor)
        .order_by(VehicleCapture.id)
        .limit(BATCH)
    ).all()
    offered = 0
    advanced = cursor
    now = datetime.now(timezone.utc)
    for capture_id, snapshot, crop, state, created_at in rows:
        if str(state or "") == PENDING:
            created = created_at if created_at is None or created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
            if created is None or (now - created).total_seconds() < PENDING_GIVE_UP_SECONDS:
                break                              # photos still being written: come back for them
        for ref in (snapshot, crop):
            text = str(ref or "").replace("\\", "/").lstrip("/")
            data = _read_photo(text)
            if data is None:
                continue
            if db.get(MediaTransfer, text) is None:
                db.add(MediaTransfer(ref=text, data=data, node_id=str(node_id or settings.node_id or "")[:120]))
                offered += 1
        advanced = int(capture_id)
    if advanced != cursor:
        db.commit()                                # rows first, then the cursor: a crash re-offers, never loses
        _save_cursor(advanced)
    return offered


# ------------------------------------------------------------------ Site Server side

def _write_atomically(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(data)
    temporary.replace(path)


def _store(row) -> bool:
    parsed = safe_ref(row.ref)
    data = bytes(row.data or b"")
    if parsed is None or data[:2] != b"\xff\xd8" or len(data) > MAX_BYTES:
        log.warning("media transfer dropped: not a capture photo ref=%r node=%s", str(row.ref)[:80], row.node_id)
        return False
    path = _media_root() / parsed[0] / parsed[1]
    if not path.is_file():
        _write_atomically(path, data)
    return True


def receive_photos(db: Session, *, limit: int = BATCH) -> int:
    """Site Server: write waiting photos to the photo folder and delete their rows."""
    from app.models import MediaTransfer

    rows = db.scalars(select(MediaTransfer).order_by(MediaTransfer.created_at).limit(limit)).all()
    stored = 0
    for row in rows:
        if _store(row):
            stored += 1
        db.execute(delete(MediaTransfer).where(MediaTransfer.ref == row.ref))
    if rows:
        db.commit()
    return stored


def materialize(db: Session, kind: str, name: str) -> Path | None:
    """Site Server: a photo asked for before the hand-off loop wrote it."""
    from app.models import MediaTransfer

    ref = f"{kind}/{name}"
    if safe_ref(ref) is None:
        return None
    row = db.get(MediaTransfer, ref)
    if row is None or not _store(row):
        return None
    db.execute(delete(MediaTransfer).where(MediaTransfer.ref == ref))
    db.commit()
    path = _media_root() / kind / name
    return path if path.is_file() else None


def run_once(db: Session) -> int:
    """One hand-off step for this installation's role."""
    from app.services.node_scope import is_processing_node

    return offer_new_photos(db) if is_processing_node() else receive_photos(db)
