"""Pair an Android cash kiosk by approving it on the desktop: no code to copy.

1. On the kiosk, setup takes this PC's address and a name, and sends a pairing
   request with a random secret only the kiosk knows. The server answers with
   a 4-digit check number, shown on the kiosk screen.
2. In the desktop app (Users → Kiosk devices) the request appears under
   *Waiting for approval* with its name, address and check number. Whoever
   has ``users.manage`` approves it when the number matches the kiosk screen.
   Approving creates the kiosk device record.
3. The kiosk, polling with its secret, then collects its device id and a
   fresh credential, once. Nobody types or sees the credential.

Requests live in ``site_settings`` (key ``kiosk_pairing``) for 15 minutes, so
they survive a restart and work with several API workers. Only a hash of the
kiosk's secret is stored, and the credential is never stored in clear: it is
made at the moment the kiosk collects it.

On a site with kiosk TLS on, the answer also carries the TLS port and the
certificate pin, and the kiosk moves to https. That pin is trusted on first
use over the LAN, which the operator's approval stands behind.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import SiteSetting

KEY = "kiosk_pairing"
LIFETIME = timedelta(minutes=15)
MAX_WAITING = 5
NAME_MAX = 60
SECRET_MIN = 32


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _load(db: Session, lock: bool = False) -> tuple[SiteSetting | None, dict[str, dict]]:
    row = db.get(SiteSetting, KEY, with_for_update=lock) if lock else db.get(SiteSetting, KEY)
    requests = {}
    if row is not None and isinstance(row.value, dict):
        requests = {k: dict(v) for k, v in (row.value.get("requests") or {}).items() if isinstance(v, dict)}
    return row, requests


def _store(db: Session, row: SiteSetting | None, requests: dict[str, dict]) -> None:
    value = {"requests": requests}
    if row is None:
        db.add(SiteSetting(key=KEY, value=value))
    else:
        row.value = value        # a new dict, so the JSON column sees the change
    db.commit()


def _expired(entry: dict, now: datetime) -> bool:
    try:
        created = datetime.fromisoformat(entry["created_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return now - created > LIFETIME


def _prune(requests: dict[str, dict], now: datetime) -> dict[str, dict]:
    return {k: v for k, v in requests.items() if not _expired(v, now)}


def create_request(db: Session, *, name: str, secret: str, address: str = "", app_version: str = "") -> dict[str, Any]:
    name = " ".join(str(name or "").split())[:NAME_MAX] or "Cash kiosk"
    secret = str(secret or "")
    if len(secret) < SECRET_MIN or len(secret) > 200:
        raise _error(400, "bad_secret", f"The pairing secret must be {SECRET_MIN} to 200 characters.")
    now = _now()
    row, requests = _load(db, lock=True)
    requests = _prune(requests, now)
    waiting = [r for r in requests.values() if r.get("status") == "pending"]
    if len(waiting) >= MAX_WAITING:
        raise _error(429, "too_many_requests", "Too many kiosks are waiting for approval. Approve or reject them on the Zirp PC first.")
    taken = {r.get("code") for r in waiting}
    code = next(c for c in (f"{secrets.randbelow(10000):04d}" for _ in range(100)) if c not in taken)
    request_id = secrets.token_urlsafe(12)
    requests[request_id] = {
        "id": request_id,
        "name": name,
        "code": code,
        "address": str(address or "")[:64],
        "app_version": str(app_version or "")[:40],
        "secret_hash": _hash(secret),
        "status": "pending",
        "created_at": now.isoformat(),
    }
    _store(db, row, requests)
    return {"request_id": request_id, "code": code, "expires_in": int(LIFETIME.total_seconds())}


def poll(db: Session, request_id: str, secret: str) -> dict[str, Any]:
    """What the kiosk sees: pending, rejected, expired, or (once) its device id and credential."""
    from app.services.kiosk_devices import device_for_pairing

    now = _now()
    row, requests = _load(db, lock=True)
    entry = requests.get(str(request_id or ""))
    if entry is None or not hmac.compare_digest(entry.get("secret_hash", ""), _hash(str(secret or ""))):
        raise _error(404, "not_found", "No such pairing request. Start pairing again on the kiosk.")
    if _expired(entry, now):
        return {"status": "expired"}
    status = entry.get("status")
    if status == "pending":
        return {"status": "pending", "code": entry["code"]}
    if status == "rejected":
        return {"status": "rejected"}
    if status == "collected":
        # The answer was already given once; a kiosk that lost it pairs again.
        return {"status": "collected"}
    device, credential = device_for_pairing(db, int(entry["device_pk"]))
    if device is None:
        return {"status": "rejected"}
    entry["status"] = "collected"
    entry["collected_at"] = now.isoformat()
    requests[entry["id"]] = entry
    _store(db, row, requests)
    answer: dict[str, Any] = {"status": "approved", "device_id": device.device_id, "credential": credential, "name": device.name}
    try:
        from app.services.kiosk_tls import kiosk_tls_info

        tls = kiosk_tls_info()
    except Exception:  # pairing must not fail because TLS is misconfigured
        tls = None
    if tls:
        answer["tls"] = {"port": tls["port"], "pin": tls["pin"]}
    return answer


def waiting(db: Session) -> list[dict[str, Any]]:
    """Requests for the desktop list: pending, and approved but not yet collected."""
    now = _now()
    _row, requests = _load(db)
    out = []
    for entry in _prune(requests, now).values():
        if entry.get("status") not in ("pending", "approved"):
            continue
        out.append({k: entry.get(k) for k in ("id", "name", "code", "address", "app_version", "status", "created_at")})
    return sorted(out, key=lambda r: r.get("created_at") or "")


def approve(db: Session, request_id: str, *, created_by: int | None, name: str | None = None) -> dict[str, Any]:
    """Create the kiosk device for a pending request. Its credential is made when the kiosk collects it."""
    from app.services.kiosk_devices import KIND_ANDROID_CASH, create_device, device_dict

    now = _now()
    row, requests = _load(db, lock=True)
    entry = requests.get(str(request_id or ""))
    if entry is None or _expired(entry, now):
        raise _error(404, "not_found", "That pairing request has expired. Start pairing again on the kiosk.")
    if entry.get("status") != "pending":
        raise _error(409, "not_pending", "That pairing request was already answered.")
    final_name = " ".join(str(name or entry.get("name") or "").split())[:NAME_MAX] or "Cash kiosk"
    device, _unused = create_device(db, name=final_name, created_by=created_by, kind=KIND_ANDROID_CASH)
    entry.update(status="approved", device_pk=device.id, approved_at=now.isoformat(), name=final_name)
    requests[entry["id"]] = entry
    _store(db, row, requests)
    return device_dict(device)


def reject(db: Session, request_id: str) -> None:
    row, requests = _load(db, lock=True)
    entry = requests.get(str(request_id or ""))
    if entry is None:
        raise _error(404, "not_found", "No such pairing request.")
    if entry.get("status") == "pending":
        entry["status"] = "rejected"
        requests[entry["id"]] = entry
        _store(db, row, requests)


def server_addresses(port: int) -> list[str]:
    """This PC's LAN addresses as a kiosk would type them, for the desktop's hint."""
    import socket

    found: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = info[4][0]
        if ip.startswith(("127.", "169.254.")) or ip in found:
            continue
        found.append(ip)
    return [f"{ip}:{port}" if port != 8760 else ip for ip in found]
