"""Makes edits to the audit log visible.

Each audit row is sealed with an HMAC over its own text and the seal before it.
The key and the newest seal are in this server's secret store, not in the
database, so somebody with database access can change or delete rows but cannot
make the chain fit again.

Sealing runs in the background on the Site Server, about once a minute, so a
lane never waits for it. A row changed before it was sealed is not noticed.
The link to the user is not covered (it is cleared when a user is deleted); the
user name written at the time is.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from datetime import timezone
from typing import Any

from sqlalchemy import func, select, update

from app.models import AuditLog

log = logging.getLogger("smartpark")

KEY_REF, HEAD_REF = "audit:seal_key", "audit:seal_head"
SEAL_EVERY_SECONDS = 60.0
BATCH = 1000

_lock = threading.Lock()
_next_at = 0.0


def _store():
    from app.services.integration_secrets import _store as store

    return store()


def _get(ref: str) -> str:
    store = _store()
    return store.get(ref) if store.exists(ref) else ""


def _key(*, create: bool = False) -> bytes:
    text = _get(KEY_REF)
    if not text and create:
        text = secrets.token_hex(32)
        _store().put(KEY_REF, text)
        if _get(KEY_REF) != text:
            raise OSError("the audit seal key could not be stored")
    return bytes.fromhex(text) if text else b""


def _head() -> tuple[int, str]:
    text = _get(HEAD_REF)
    if not text:
        return 0, ""
    data = json.loads(text)
    return int(data["seq"]), str(data["hash"])


def _key_id(key: bytes) -> str:
    return hashlib.sha256(b"id:" + key).hexdigest()[:8]


def _seal(key: bytes, row: AuditLog, seq: int, previous: str) -> str:
    at = row.created_at
    if at is not None:
        at = (at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)).isoformat()
    text = json.dumps([seq, previous, row.id, at, row.actor or "", row.action, row.target_type or "", row.target_id or "",
                       row.detail or "", row.client_ip or "", row.machine or ""], ensure_ascii=True)
    return f"{_key_id(key)}:{hmac.new(key, text.encode('ascii'), hashlib.sha256).hexdigest()}"


def seal_once(db) -> int:
    """Seal up to BATCH waiting rows. Returns how many."""
    with _lock:
        rows = db.scalars(select(AuditLog).where(AuditLog.seal_seq.is_(None)).order_by(AuditLog.id).limit(BATCH)).all()
        if not rows:
            return 0
        key = _key(create=True)
        head_seq, head_hash = _head()
        last = db.scalar(select(AuditLog).where(AuditLog.seal_seq.is_not(None)).order_by(AuditLog.seal_seq.desc()).limit(1))
        # The database may be one batch ahead (stopped between the two writes),
        # or behind when an older backup was restored: then the gap stays visible.
        seq, previous = head_seq, head_hash
        if last is not None and last.seal_seq > head_seq:
            seq, previous = last.seal_seq, last.row_hash or ""
        for row in rows:
            seq += 1
            row_hash = _seal(key, row, seq, previous)
            db.execute(update(AuditLog).where(AuditLog.id == row.id).values(seal_seq=seq, prev_hash=previous, row_hash=row_hash)
                       .execution_options(synchronize_session=False))
            previous = row_hash
        db.commit()
        _store().put(HEAD_REF, json.dumps({"seq": seq, "hash": previous}))
        return len(rows)


def seal_due() -> int:
    """Called often by the Site Server's background loop; works about once a minute."""
    global _next_at
    if time.monotonic() < _next_at:
        return 0
    from app.db import short_session

    with short_session() as db:
        done = seal_once(db)
    if done < BATCH:                  # otherwise go on at the next call
        _next_at = time.monotonic() + SEAL_EVERY_SECONDS
    return done


def verify(db) -> dict[str, Any]:
    """Walk the whole chain. ``ok`` is False when a sealed row was changed, added or removed."""
    with _lock:
        key = _key()
        head_seq, head_hash = _head()
        key_id = _key_id(key) if key else ""
        checked = earlier = problems = 0
        first: dict[str, Any] | None = None
        last_seq, last_hash, own_key_seen = 0, "", False

        def problem(kind: str, row_id: int | None, seq: int) -> None:
            nonlocal problems, first
            problems += 1
            first = first or {"kind": kind, "id": row_id, "seal_seq": seq}

        for row in db.scalars(select(AuditLog).where(AuditLog.seal_seq.is_not(None)).order_by(AuditLog.seal_seq)
                              .execution_options(yield_per=1000)):
            if row.seal_seq != last_seq + 1:
                problem("missing", None, last_seq + 1)
            elif (row.prev_hash or "") != last_hash:
                problem("changed", row.id, row.seal_seq)
            if not own_key_seen and (row.row_hash or "").split(":")[0] != key_id:
                earlier += 1          # sealed by a server whose key is not here (a new PC with the old database)
            else:
                own_key_seen = True
                checked += 1
                if not hmac.compare_digest(row.row_hash or "", _seal(key, row, row.seal_seq, row.prev_hash or "")):
                    problem("changed", row.id, row.seal_seq)
            last_seq, last_hash = row.seal_seq, row.row_hash or ""
        if last_seq < head_seq:
            problem("missing", None, last_seq + 1)
        elif last_seq == head_seq and last_hash != head_hash:
            problem("changed", None, last_seq)
        waiting = int(db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.seal_seq.is_(None))) or 0)
    return {"ok": problems == 0, "checked": checked, "sealed_by_earlier_server": earlier, "waiting": waiting,
            "problems": problems, "first_problem": first}
