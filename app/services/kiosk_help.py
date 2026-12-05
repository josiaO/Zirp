"""Help calls from Android kiosks: a driver presses Help, the desk hears it.

The kiosk sends who it is, what is on its screen (visit, plate, cash
operation), and, when the site allows it, a photo from its front camera and a
short voice message. The desktop app polls the open calls, rings, shows the
photo and plays the message; the attendant answers *On my way* or *Resolved*,
optionally with a short text the kiosk shows and reads out.

Calls live in ``site_settings`` (key ``kiosk_help``) for 24 hours, at most
50 of them; photos and voice messages are files under the data folder
(``kiosk-help``) and are deleted with their call. Nothing here touches money:
a help call never changes a visit or a cash operation.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import KioskDevice, SiteSetting, User

KEY = "kiosk_help"
KEEP = timedelta(hours=24)
MAX_KEPT = 50
MAX_OPEN_PER_DEVICE = 3
PHOTO_MAX = 800_000
AUDIO_MAX = 1_500_000
OPEN = {"open", "coming"}
ANSWERS = {"coming", "resolved"}
REASONS = {"help", "payment", "ticket", "note_stuck", "receipt", "other"}

# Voice messages: what the kiosk records (AAC in MPEG-4), or what someone imports.
_AUDIO_TYPES = (
    (b"RIFF", 0, ".wav"),
    (b"OggS", 0, ".ogg"),
    (b"ftyp", 4, ".m4a"),
    (b"ID3", 0, ".mp3"),
    (b"#!AMR", 0, ".amr"),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def media_dir() -> Path:
    from app.config import settings

    path = Path(settings.data_dir) / "kiosk-help"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _load(db: Session, lock: bool = False) -> tuple[SiteSetting | None, dict[str, dict]]:
    row = db.get(SiteSetting, KEY, with_for_update=lock) if lock else db.get(SiteSetting, KEY)
    calls: dict[str, dict] = {}
    if row is not None and isinstance(row.value, dict):
        calls = {k: dict(v) for k, v in (row.value.get("calls") or {}).items() if isinstance(v, dict)}
    return row, calls


def _store(db: Session, row: SiteSetting | None, calls: dict[str, dict]) -> None:
    value = {"calls": calls}
    if row is None:
        db.add(SiteSetting(key=KEY, value=value))
    else:
        row.value = value      # a new dict, so the JSON column sees the change
    db.commit()


def _created(entry: dict) -> datetime:
    try:
        return datetime.fromisoformat(entry["created_at"])
    except (KeyError, TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _drop_media(call_id: str) -> None:
    folder = media_dir()
    for path in folder.glob(f"{call_id}.*"):
        try:
            path.unlink()
        except OSError:
            pass


def _prune(calls: dict[str, dict], now: datetime) -> dict[str, dict]:
    kept = {k: v for k, v in calls.items() if now - _created(v) <= KEEP}
    if len(kept) > MAX_KEPT:
        newest = sorted(kept.items(), key=lambda kv: _created(kv[1]), reverse=True)[:MAX_KEPT]
        kept = dict(newest)
    for gone in set(calls) - set(kept):
        _drop_media(gone)
    return kept


def _decode(data: str | None, limit: int, what: str) -> bytes | None:
    if not data:
        return None
    if len(data) > limit * 4 // 3 + 8:
        raise _error(413, "too_large", f"The {what} is too large.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise _error(422, "invalid_media", f"The {what} is not valid base64.") from None
    if len(raw) > limit:
        raise _error(413, "too_large", f"The {what} is too large.")
    return raw


def _audio_extension(raw: bytes) -> str:
    for magic, offset, extension in _AUDIO_TYPES:
        if raw[offset:offset + len(magic)] == magic:
            return extension
    raise _error(422, "invalid_media", "The voice message is not a recording the desk can play.")


def _clean(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def create(db: Session, device: KioskDevice, *, reason: str = "help", message: str = "", plate: str = "",
           visit_id: int | None = None, operation_id: str = "", screen: str = "", language: str = "",
           photo_jpeg: str | None = None, audio: str | None = None) -> dict[str, Any]:
    """A driver asked for help at *device*. Returns what the kiosk polls with."""
    photo = _decode(photo_jpeg, PHOTO_MAX, "photo")
    if photo is not None and photo[:2] != b"\xff\xd8":
        raise _error(422, "invalid_media", "The photo must be a JPEG.")
    voice = _decode(audio, AUDIO_MAX, "voice message")
    voice_ext = _audio_extension(voice) if voice is not None else ""

    now = _now()
    row, calls = _load(db, lock=True)
    calls = _prune(calls, now)
    mine = [c for c in calls.values() if c.get("device_pk") == device.id and c.get("status") in OPEN]
    if len(mine) >= MAX_OPEN_PER_DEVICE:
        # Pressing Help again while the attendant is on the way: ring again, keep one call.
        newest = max(mine, key=_created)
        newest["rings"] = int(newest.get("rings") or 1) + 1
        newest["rang_at"] = now.isoformat()
        calls[newest["id"]] = newest
        _store(db, row, calls)
        return kiosk_view(newest)

    call_id = secrets.token_hex(8)
    folder = media_dir()
    if photo is not None:
        (folder / f"{call_id}.jpg").write_bytes(photo)
    if voice is not None:
        (folder / f"{call_id}{voice_ext}").write_bytes(voice)
    entry = {
        "id": call_id,
        "device_pk": device.id,
        "device_id": device.device_id,
        "device_name": device.name or device.device_id,
        "reason": reason if reason in REASONS else "help",
        "message": _clean(message, 300),
        "plate": _clean(plate, 20),
        "visit_id": int(visit_id) if visit_id else None,
        "operation_id": _clean(operation_id, 36),
        "screen": _clean(screen, 40),
        "language": _clean(language, 5),
        "photo": photo is not None,
        "audio": voice_ext,
        "status": "open",
        "rings": 1,
        "created_at": now.isoformat(),
        "rang_at": now.isoformat(),
        "reply": "",
        "answered_by": "",
        "answered_at": None,
    }
    calls[call_id] = entry
    _store(db, row, calls)
    return kiosk_view(entry)


def kiosk_view(entry: dict) -> dict[str, Any]:
    """What the kiosk sees about its own call: never who else called."""
    return {
        "id": entry["id"],
        "status": entry.get("status", "open"),
        "reply": entry.get("reply", ""),
        "answered_by": entry.get("answered_by", ""),
        "answered_at": entry.get("answered_at"),
    }


def desk_view(entry: dict) -> dict[str, Any]:
    view = {k: v for k, v in entry.items() if k != "device_pk"}
    view["kiosk_device_id"] = entry.get("device_pk")
    view["photo_url"] = f"/kiosk-cash/help/{entry['id']}/photo.jpg" if entry.get("photo") else None
    view["audio_url"] = f"/kiosk-cash/help/{entry['id']}/voice" if entry.get("audio") else None
    return view


def _find(calls: dict[str, dict], call_id: str) -> dict:
    entry = calls.get(str(call_id or ""))
    if entry is None:
        raise _error(404, "not_found", "No such help call.")
    return entry


def for_device(db: Session, device: KioskDevice, call_id: str) -> dict[str, Any]:
    _, calls = _load(db)
    entry = _find(calls, call_id)
    if entry.get("device_pk") != device.id:
        raise _error(404, "not_found", "No such help call.")
    return kiosk_view(entry)


def cancel(db: Session, device: KioskDevice, call_id: str) -> dict[str, Any]:
    """The driver closed the help screen: the problem went away."""
    row, calls = _load(db, lock=True)
    entry = _find(calls, call_id)
    if entry.get("device_pk") != device.id:
        raise _error(404, "not_found", "No such help call.")
    if entry.get("status") in OPEN:
        entry["status"] = "cancelled"
        entry["answered_at"] = _now().isoformat()
        calls[call_id] = entry
        _store(db, row, calls)
    return kiosk_view(entry)


def listing(db: Session, *, include_closed: bool = False) -> list[dict[str, Any]]:
    now = _now()
    _, calls = _load(db)
    rows = [c for c in calls.values() if now - _created(c) <= KEEP and (include_closed or c.get("status") in OPEN)]
    rows.sort(key=_created, reverse=True)
    return [desk_view(c) for c in rows]


def answer(db: Session, user: User, call_id: str, *, status: str, reply: str = "") -> dict[str, Any]:
    if status not in ANSWERS:
        raise _error(422, "invalid_status", "Answer with 'coming' or 'resolved'.")
    row, calls = _load(db, lock=True)
    entry = _find(calls, call_id)
    if entry.get("status") == "cancelled" and status == "coming":
        raise _error(409, "cancelled", "The driver already closed this help call.")
    entry["status"] = status
    entry["reply"] = _clean(reply, 200)
    entry["answered_by"] = _clean(getattr(user, "full_name", "") or getattr(user, "username", ""), 80)
    entry["answered_at"] = _now().isoformat()
    calls[call_id] = entry
    _store(db, row, calls)
    return desk_view(entry)


def media_path(db: Session, call_id: str, kind: str) -> Path:
    _, calls = _load(db)
    entry = _find(calls, call_id)
    extension = ".jpg" if kind == "photo" and entry.get("photo") else (entry.get("audio") or "") if kind == "voice" else ""
    path = media_dir() / f"{entry['id']}{extension}"
    if not extension or not path.is_file():
        raise _error(404, "not_found", "This help call has no such file.")
    return path


MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".amr": "audio/amr",
}
