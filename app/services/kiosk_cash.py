"""Cash collection by an Android kiosk with a banknote validator.

Cash at a staffed desk is one confirmation ("I have the money"). A validator
kiosk is different: notes go into a cash box one at a time, and the network or
the Site Service can fail between two of them. This module is the server side
of the device protocol that keeps every note recorded exactly once:

* **Operation**: one ``PaymentIntent`` (``provider_id='kiosk_cash'``) per cash
  collection for one visit, keyed by the kiosk-generated operation id. It
  stays PENDING while notes arrive and closes on ``complete``.
* **Note**: each stacked note is its own SUCCEEDED ``PaymentTransaction``,
  keyed ``kiosk:<device>:<operation>:<seq>``. ``provider_transaction_id`` is
  ``kiosk-seq:<device>:<seq>``, so the database's unique constraint also
  guarantees that one device sequence number is never credited twice, even
  under another operation. A retry returns the original row.
* **Change**: the visit is credited at most what it owes; the rest of the note
  is ``change_due`` on the same row (the attendant pays it from the float).
  Nothing is clamped silently: ``note_value`` is always the face value.
* **Exceptions**: a note whose value is uncertain, a sequence gap, a sequence
  number reused with another value, and operations left open are recorded or
  listed for a supervisor; nothing uncertain is credited automatically.

The kiosk never sends an amount owed and never decides that a visit is paid.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infrastructure.payments.ledger import (
    EXPIRED,
    FAILED,
    PENDING,
    SUCCEEDED,
    paid_total,
    record_succeeded_payment,
)
from app.models import (
    AuditLog,
    CashBoxCollection,
    KioskDevice,
    ParkingSession,
    PaymentIntent,
    PaymentTransaction,
    User,
)
from app.services.kiosk_devices import KIND_ANDROID_CASH

PROVIDER_ID = "kiosk_cash"
METHOD = "KIOSK_CASH"
RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
# Tanzanian banknotes in circulation. 500 is a coin, not a note, so a banknote
# validator never stacks it; change below 1000 is handled by the attendant.
TZS_DENOMINATIONS = (1000, 2000, 5000, 10000)
OPERATION_TTL = timedelta(minutes=15)
CLOSE_REASONS = ("settled", "driver_cancelled", "timeout", "supervisor")
_OPERATION_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_HEALTH_KEYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _site_local(db: Session, value: datetime | None) -> datetime | None:
    """*value* in the site's timezone (Settings → Site), so drivers read their own clock time."""
    from app.services.site_policy import as_site_local, site_policy

    value = _aware(value)
    return as_site_local(value, site_policy(db)) if value is not None else None


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _money(value: Any) -> int:
    return int(round(float(value or 0)))


def normalize_operation_id(value: str) -> str:
    """Accept a UUID with or without dashes; store 32 lowercase hex characters."""
    op = str(value or "").strip().lower().replace("-", "")
    if not _OPERATION_ID.match(op):
        raise _error(400, "bad_operation_id", "operation_id must be a UUID (32 hex characters).")
    return op


# ---------------------------------------------------------------------------
# Device identity
# ---------------------------------------------------------------------------


def device_for_user(db: Session, user: User) -> KioskDevice:
    """The Android cash device signed in as *user*, or 403."""
    row = db.scalar(select(KioskDevice).where(KioskDevice.user_id == user.id))
    if row is None or (row.kind or "") != KIND_ANDROID_CASH:
        raise _error(403, "not_a_cash_device", "Only an enrolled Android cash kiosk may use this.")
    if row.status != "ACTIVE" or row.revoked_at is not None:
        raise _error(403, "device_disabled", "This kiosk is disabled.")
    return row


def device_info(device: KioskDevice, db: Session | None = None) -> dict[str, Any]:
    """What the kiosk needs after sign-in, above all where its note counter is.

    ``site_name`` and ``language`` (the site's default driver language, "en"
    or "sw") let the kiosk greet drivers the way the rest of the site does.
    """
    from app.services.site_policy import site_policy

    policy = site_policy(db)
    return {
        "site_name": str(policy.get("name") or ""),
        "language": str(policy.get("language") or "en"),
        "device_id": device.device_id,
        "name": device.name,
        "kind": device.kind,
        "attended": bool(device.attended),
        "last_note_seq": int(device.last_note_seq or 0),
        "denominations": list(TZS_DENOMINATIONS),
        "currency": "TZS",
    }


# ---------------------------------------------------------------------------
# Visit lookup
# ---------------------------------------------------------------------------


def _remaining(db: Session, row: ParkingSession) -> int:
    return max(0, _money(row.amount_due) - _money(paid_total(db, row.id)))


def _open_operation(db: Session, row: ParkingSession) -> PaymentIntent | None:
    now = _now()
    for intent in db.scalars(
        select(PaymentIntent).where(
            PaymentIntent.session_id == row.id,
            PaymentIntent.provider_id == PROVIDER_ID,
            PaymentIntent.status == PENDING,
        ).order_by(PaymentIntent.id.desc())
    ).all():
        expires = _parse_time((intent.extra or {}).get("expires_at"))
        if expires is None or expires > now:
            return intent
    return None


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return _aware(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def _quote(db: Session, row: ParkingSession) -> None:
    """Bring the visit's amount up to date the same way the desk does."""
    from app.infrastructure.payments.ledger import reopen_after_grace
    from app.services.simulation import quote_session

    reopen_after_grace(db, row)
    if (row.status or "").upper() not in {"PAID", "CLOSED"} and row.exit_time is None:
        subscriber = (getattr(row, "parker_kind", None) or "CASUAL").upper() not in {"", "CASUAL"}
        if not subscriber:
            quote_session(db, row, persist=False)
    row.amount_paid = paid_total(db, row.id)
    db.flush()


def visit_view(db: Session, row: ParkingSession, device: KioskDevice) -> dict[str, Any]:
    due = _money(row.amount_due)
    paid = _money(paid_total(db, row.id))
    remaining = max(0, due - paid)
    entry = _aware(row.entry_time)
    entry_local = _site_local(db, entry)
    open_op = _open_operation(db, row)
    subscriber = (getattr(row, "parker_kind", None) or "CASUAL").upper() not in {"", "CASUAL"}
    closed = (row.status or "").upper() == "CLOSED" or row.exit_time is not None
    photos = _photo_paths(db, row)
    return {
        "visit_id": row.id,
        "plate": row.plate,
        # Kiosk routes, so the photo also works on the kiosk-only TLS listener.
        # Offered only while the file exists (media is pruned after retention).
        "image_url": f"/kiosk/v1/visits/{row.id}/photo.jpg" if photos.get("photo") else None,
        "plate_image_url": f"/kiosk/v1/visits/{row.id}/plate.jpg" if photos.get("plate") else None,
        # Site-local with its offset (e.g. +03:00): the same instant, shown as the driver's clock time.
        "entry_time": entry_local.isoformat() if entry_local else None,
        "duration_seconds": int((_now() - entry).total_seconds()) if entry else None,
        "amount_due": due,
        "amount_paid": paid,
        "remaining": remaining,
        "currency": (row.currency or "TZS").upper(),
        "status": row.status,
        "cash_allowed": bool(remaining > 0 and not subscriber and not closed and device.status == "ACTIVE"),
        "open_operation_id": (open_op.extra or {}).get("operation_id") if open_op else None,
    }


def _photo_paths(db: Session, row: ParkingSession) -> dict[str, Any]:
    """Files of the entry capture used for this visit: {"photo": Path, "plate": Path}, only those that exist."""
    from app.services.kiosk_lookup import capture_for_session
    from app.services.preview import media_path

    capture = capture_for_session(db, row)
    found: dict[str, Any] = {}
    if capture is None:
        return found
    for kind, stored in (("photo", capture.snapshot_path), ("plate", capture.crop_path)):
        text = str(stored or "").replace("\\", "/")
        if "/" not in text:
            continue
        folder, name = text.split("/", 1)
        path = media_path(folder, name)
        if path is not None:
            found[kind] = path
    return found


def visit_photo(db: Session, device: KioskDevice, visit_id: int, kind: str):
    """The entry photo ("photo") or plate crop ("plate") of a visit, for the kiosk screen.

    Kiosk devices may see the unblurred photo (as signed-in kiosk users always
    could through the receipt route): the driver at the kiosk compares it with
    their car before paying. The public receipt page keeps its own privacy mode.
    """
    row = db.get(ParkingSession, visit_id)
    if row is None:
        raise _error(404, "visit_not_found", "No such visit.")
    path = _photo_paths(db, row).get(kind)
    if path is None:
        raise _error(404, "no_photo", "No photo is stored for this visit.")
    return path


def lookup_visit(db: Session, device: KioskDevice, query: str) -> dict[str, Any]:
    from app.services.kiosk_lookup import find_session

    row = find_session(db, query)
    if row is None:
        raise _error(404, "visit_not_found", "No visit matches that receipt or plate.")
    _quote(db, row)
    db.commit()
    return visit_view(db, row, device)


# ---------------------------------------------------------------------------
# Cash operations
# ---------------------------------------------------------------------------


def _operation_key(device: KioskDevice, operation_id: str) -> str:
    return f"kiosk-op:{device.device_id}:{operation_id}"


def _operation_for(db: Session, device: KioskDevice, operation_id: str) -> PaymentIntent:
    op = normalize_operation_id(operation_id)
    intent = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == _operation_key(device, op)))
    if intent is None:
        raise _error(404, "operation_not_found", "No cash operation with that id on this kiosk.")
    return intent


def _lock_visit(db: Session, session_id: int) -> ParkingSession:
    row = db.scalar(select(ParkingSession).where(ParkingSession.id == session_id).with_for_update())
    if row is None:
        raise _error(404, "visit_not_found", "The visit for this operation no longer exists.")
    return row


def _merge_extra(intent: PaymentIntent, **changes: Any) -> None:
    intent.extra = {**(intent.extra or {}), **changes}


def _note_rows(db: Session, intent: PaymentIntent) -> list[PaymentTransaction]:
    return list(db.scalars(
        select(PaymentTransaction).where(PaymentTransaction.intent_id == intent.id).order_by(PaymentTransaction.id)
    ).all())


def allowed_denominations(device: KioskDevice, remaining: int) -> list[int]:
    """Attended kiosks take every note (the attendant gives change)."""
    if device.attended:
        return list(TZS_DENOMINATIONS)
    return [d for d in TZS_DENOMINATIONS if d <= remaining]


def operation_view(db: Session, intent: PaymentIntent, device: KioskDevice) -> dict[str, Any]:
    row = db.get(ParkingSession, intent.session_id) if intent.session_id else None
    remaining = _remaining(db, row) if row is not None else 0
    notes = _note_rows(db, intent)
    extra = intent.extra or {}
    return {
        "operation_id": extra.get("operation_id"),
        "intent_id": intent.id,
        "visit_id": intent.session_id,
        "status": intent.status,
        "remaining": remaining,
        "currency": (intent.currency or "TZS").upper(),
        "attended": bool(device.attended),
        "allowed_denominations": allowed_denominations(device, remaining),
        "expires_at": extra.get("expires_at"),
        "notes": len(notes),
        "total_inserted": sum(_money((n.extra or {}).get("note_value", n.amount)) for n in notes),
        "credited": sum(_money(n.amount) for n in notes),
        "change_due": sum(_money((n.extra or {}).get("change_due")) for n in notes),
        "visit_status": row.status if row is not None else None,
    }


def open_operation(db: Session, device: KioskDevice, *, operation_id: str, visit_id: int) -> tuple[dict, bool]:
    """Open one cash collection. Returns (view, created). Repeats return the same operation."""
    op = normalize_operation_id(operation_id)
    key = _operation_key(device, op)
    existing = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == key))
    if existing is not None:
        if existing.session_id != int(visit_id):
            raise _error(409, "operation_conflict", "That operation id is already used for another visit.")
        return operation_view(db, existing, device), False

    row = _lock_visit(db, int(visit_id))
    _quote(db, row)
    view = visit_view(db, row, device)
    if not view["cash_allowed"]:
        db.commit()
        raise _error(409, "nothing_due", "Nothing to pay for this visit.")
    other = _open_operation(db, row)
    if other is not None:
        db.commit()
        raise _error(409, "operation_open", "This visit is already being paid at a kiosk.")
    now = _now()
    intent = PaymentIntent(
        session_id=row.id,
        provider_id=PROVIDER_ID,
        method=METHOD,
        amount=view["remaining"],
        currency=view["currency"],
        status=PENDING,
        idempotency_key=key,
        operator_id=device.user_id,
        extra={
            "source": "android_kiosk",
            "device_id": device.device_id,
            "operation_id": op,
            "quoted_due": view["amount_due"],
            "quoted_remaining": view["remaining"],
            "opened_at": now.isoformat(),
            "expires_at": (now + OPERATION_TTL).isoformat(),
        },
    )
    db.add(intent)
    db.commit()
    db.refresh(intent)
    return operation_view(db, intent, device), True


def _record_exception(
    db: Session,
    device: KioskDevice,
    *,
    key: str,
    session_id: int | None,
    amount: int,
    kind: str,
    detail: str,
    **extra: Any,
) -> PaymentIntent:
    """Store something a supervisor must look at. Idempotent on *key*."""
    existing = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == key))
    if existing is not None:
        return existing
    intent = PaymentIntent(
        session_id=session_id,
        provider_id=PROVIDER_ID,
        method=METHOD,
        amount=amount,
        currency="TZS",
        status=RECOVERY_REQUIRED,
        idempotency_key=key[:80],
        operator_id=device.user_id,
        extra={"source": "android_kiosk", "device_id": device.device_id, "kind": kind,
               "detail": str(detail or "")[:400], "reported_at": _now().isoformat(), **extra},
    )
    db.add(intent)
    db.add(AuditLog(user_id=device.user_id, action=f"payments.kiosk_{kind}", target_type="kiosk_device",
                    target_id=str(device.id), detail=f"{device.device_id}: {detail}"[:500]))
    return intent


def record_note(
    db: Session,
    device: KioskDevice,
    *,
    operation_id: str,
    device_seq: int,
    denomination: int,
) -> dict[str, Any]:
    """Credit one stacked note exactly once and split off any change."""
    intent = _operation_for(db, device, operation_id)
    op = (intent.extra or {}).get("operation_id")
    seq = int(device_seq)
    value = int(denomination)
    if seq < 1:
        raise _error(400, "bad_seq", "device_seq starts at 1.")
    if value not in TZS_DENOMINATIONS:
        raise _error(400, "bad_denomination", f"{value} is not a TZS banknote this kiosk accepts.")
    if intent.status == RECOVERY_REQUIRED or intent.session_id is None:
        raise _error(409, "operation_not_found", "That id is not a cash operation.")

    key = f"kiosk:{device.device_id}:{op}:{seq}"
    seq_ref = f"kiosk-seq:{device.device_id}:{seq}"
    prior = db.scalar(select(PaymentTransaction).where(PaymentTransaction.provider_transaction_id == seq_ref))
    if prior is not None:
        same = prior.idempotency_key == key and _money((prior.extra or {}).get("note_value")) == value
        if not same:
            _record_exception(
                db, device, key=f"kiosk-conflict:{device.device_id}:{seq}:{op[:8]}", session_id=intent.session_id,
                amount=value, kind="seq_conflict",
                detail=f"note #{seq} reported again as {value} (first: {_money((prior.extra or {}).get('note_value'))})",
                operation_id=op, device_seq=seq, denomination=value,
            )
            db.commit()
            raise _error(409, "seq_conflict", "That note number was already reported with other details.")
        return _note_result(db, prior, duplicate=True)

    row = _lock_visit(db, intent.session_id)
    row.amount_paid = paid_total(db, row.id)
    remaining = _remaining(db, row)
    credited = min(value, remaining)
    change = value - credited

    last = int(device.last_note_seq or 0)
    if seq > last + 1:
        _record_exception(
            db, device, key=f"kiosk-gap:{device.device_id}:{last + 1}-{seq - 1}", session_id=None, amount=0,
            kind="seq_gap", detail=f"notes #{last + 1}..#{seq - 1} were never reported",
            first_missing=last + 1, last_missing=seq - 1,
        )
    if seq > last:
        device.last_note_seq = seq
    if intent.status == EXPIRED:
        intent.status = SUCCEEDED       # a late note on an operation closed with none
    _merge_extra(intent, expires_at=max(
        _parse_time((intent.extra or {}).get("expires_at")) or _now(), _now() + OPERATION_TTL).isoformat())

    recorded = record_succeeded_payment(
        db, row,
        amount=credited,
        method=METHOD,
        provider_id=PROVIDER_ID,
        operator_id=device.user_id,
        idempotency_key=key,
        intent=intent,
        provider_transaction_id=seq_ref,
        extra={"device_id": device.device_id, "operation_id": op, "device_seq": seq,
               "note_value": value, "change_due": change},
        settle_intent=False,
    )
    return _note_result(db, recorded["transaction"], duplicate=bool(recorded["duplicate"]))


def _note_result(db: Session, txn: PaymentTransaction, *, duplicate: bool) -> dict[str, Any]:
    row = db.get(ParkingSession, txn.session_id)
    extra = txn.extra or {}
    return {
        "transaction_id": txn.id,
        "duplicate": duplicate,
        "device_seq": extra.get("device_seq"),
        "note_value": _money(extra.get("note_value")),
        "credited": _money(txn.amount),
        "change_due": _money(extra.get("change_due")),
        "remaining": _remaining(db, row) if row is not None else 0,
        "visit_status": row.status if row is not None else None,
    }


def complete_operation(db: Session, device: KioskDevice, *, operation_id: str, reason: str) -> dict[str, Any]:
    """Close an operation (idempotent) and return the server-rendered receipt."""
    reason = str(reason or "settled").strip().lower()
    if reason not in CLOSE_REASONS:
        raise _error(400, "bad_reason", f"reason must be one of {', '.join(CLOSE_REASONS)}.")
    intent = _operation_for(db, device, operation_id)
    if intent.status == PENDING:
        intent.status = SUCCEEDED if _note_rows(db, intent) else EXPIRED
        _merge_extra(intent, closed_at=_now().isoformat(), close_reason=reason)
        db.commit()
    return {**operation_view(db, intent, device), "receipt": receipt_for(db, intent)}


def receipt_for(db: Session, intent: PaymentIntent) -> dict[str, Any]:
    """Receipt lines rendered by the server; the kiosk only prints them.

    ``kind`` is PAID only when the visit owes nothing; otherwise BALANCE_DUE.
    A credit slip printed during an outage comes from the kiosk's own journal
    and is never a PAID receipt.
    """
    row = db.get(ParkingSession, intent.session_id) if intent.session_id else None
    notes = _note_rows(db, intent)
    inserted = sum(_money((n.extra or {}).get("note_value", n.amount)) for n in notes)
    credited = sum(_money(n.amount) for n in notes)
    change = sum(_money((n.extra or {}).get("change_due")) for n in notes)
    remaining = _remaining(db, row) if row is not None else 0
    kind = "PAID" if row is not None and remaining == 0 and credited > 0 else "BALANCE_DUE"
    if row is not None and remaining == 0 and credited == 0:
        kind = "NO_CHARGE"
    currency = (intent.currency or "TZS").upper()
    from app.services.site_policy import format_when, site_policy

    policy = site_policy(db)
    site = str(policy.get("name") or "").strip()
    lines = ([site.upper()[:32]] if site else []) + ["PARKING PAYMENT", f"Vehicle: {row.plate if row else '-'}"]
    entry = _site_local(db, row.entry_time) if row else None
    if entry:
        lines.append(f"Entry: {format_when(entry, policy, local=True)}")
    paid_at = _site_local(db, max((_aware(n.created_at) for n in notes if n.created_at), default=None))
    if paid_at:
        lines.append(f"Paid:  {format_when(paid_at, policy, local=True)}")
    lines += [
        f"Cash inserted: {currency} {inserted:,}",
        f"Paid for parking: {currency} {credited:,}",
    ]
    if change:
        lines.append(f"Change given: {currency} {change:,}")
    lines.append("PAID - you may exit" if kind == "PAID" else f"Still to pay: {currency} {remaining:,}")
    lines.append(f"Ref: K-{intent.id}")
    return {"kind": kind, "lines": lines, "change_due": change, "remaining": remaining}


def report_exception(
    db: Session,
    device: KioskDevice,
    *,
    operation_id: str | None,
    device_seq: int | None,
    last_known: str,
    denomination: int | None,
    detail: str,
) -> dict[str, Any]:
    """A note whose value the kiosk cannot vouch for. Never credited automatically."""
    session_id = None
    op = None
    if operation_id:
        intent = _operation_for(db, device, operation_id)
        session_id = intent.session_id
        op = (intent.extra or {}).get("operation_id")
    seq = int(device_seq) if device_seq else 0
    if seq > int(device.last_note_seq or 0):
        device.last_note_seq = seq
    key = f"kiosk-exc:{device.device_id}:{op or 'none'}:{seq}"
    row = _record_exception(
        db, device, key=key, session_id=session_id, amount=int(denomination or 0), kind="uncertain_note",
        detail=detail or "note state uncertain", operation_id=op, device_seq=seq or None,
        last_known=str(last_known or "")[:20], denomination=int(denomination or 0) or None,
    )
    db.commit()
    return {"exception_id": row.id, "status": row.status}


def heartbeat(db: Session, device: KioskDevice, payload: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    device.last_seen_at = now
    device.last_heartbeat_at = now
    device.app_version = str(payload.get("app_version") or device.app_version or "")[:60]
    health = {}
    for k, v in list((payload or {}).items())[:_MAX_HEALTH_KEYS]:
        if k == "app_version":
            continue
        if isinstance(v, (str, int, float, bool)) or v is None:
            health[str(k)[:40]] = v if not isinstance(v, str) else v[:200]
    device.health = health
    db.commit()
    return {"ok": True, "disabled": device.status != "ACTIVE", "server_time": now.isoformat(),
            "attended": bool(device.attended), "update": None, "site_version": _site_version(db)}


def _site_version(db: Session) -> str | None:
    """Changes when Settings -> Kiosks changes. Never a reason for a heartbeat to fail."""
    from app.services import kiosk_site

    try:
        return kiosk_site.version(db)
    except Exception:
        logging.getLogger("smartpark").warning("kiosk voice and options could not be read", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Supervisor side
# ---------------------------------------------------------------------------


def _exception_view(db: Session, intent: PaymentIntent, *, kind: str | None = None) -> dict[str, Any]:
    extra = intent.extra or {}
    row = db.get(ParkingSession, intent.session_id) if intent.session_id else None
    created = _aware(intent.created_at)
    return {
        "id": intent.id,
        "kind": kind or extra.get("kind") or "unknown",
        "status": intent.status,
        "device_id": extra.get("device_id"),
        "visit_id": intent.session_id,
        "plate": row.plate if row else None,
        "amount": _money(intent.amount),
        "detail": extra.get("detail") or "",
        "operation_id": extra.get("operation_id"),
        "device_seq": extra.get("device_seq"),
        "created_at": created.isoformat() if created else None,
    }


def list_exceptions(db: Session) -> list[dict[str, Any]]:
    """Everything about kiosk cash that needs a person."""
    out = [_exception_view(db, i) for i in db.scalars(
        select(PaymentIntent).where(PaymentIntent.provider_id == PROVIDER_ID,
                                    PaymentIntent.status == RECOVERY_REQUIRED).order_by(PaymentIntent.id)
    ).all()]
    now = _now()
    revoked = {d.device_id for d in db.scalars(select(KioskDevice).where(KioskDevice.status != "ACTIVE")).all()}
    for intent in db.scalars(
        select(PaymentIntent).where(PaymentIntent.provider_id == PROVIDER_ID, PaymentIntent.status == PENDING)
        .order_by(PaymentIntent.id)
    ).all():
        extra = intent.extra or {}
        expires = _parse_time(extra.get("expires_at"))
        if extra.get("device_id") in revoked:
            out.append(_exception_view(db, intent, kind="device_revoked_open_operation"))
        elif expires is not None and expires < now:
            out.append(_exception_view(db, intent, kind="stale_operation"))
    return out


def resolve_exception(
    db: Session,
    user: User,
    *,
    intent_id: int,
    action: str,
    reason: str,
    amount: int | None = None,
    visit_id: int | None = None,
) -> dict[str, Any]:
    """Credit or dismiss an exception, or close an operation left open. Always audited."""
    reason = str(reason or "").strip()
    if len(reason) < 5:
        raise _error(400, "reason_required", "Say why (at least a few words): it goes into the audit log.")
    intent = db.get(PaymentIntent, int(intent_id))
    if intent is None or intent.provider_id != PROVIDER_ID:
        raise _error(404, "exception_not_found", "No kiosk cash exception with that id.")
    action = str(action or "").strip().lower()
    extra = intent.extra or {}

    if intent.status == PENDING:
        if action != "close":
            raise _error(400, "bad_action", "An open operation can only be closed; its notes are already credited.")
        intent.status = SUCCEEDED if _note_rows(db, intent) else EXPIRED
        _merge_extra(intent, closed_at=_now().isoformat(), close_reason="supervisor", resolved_by=user.id,
                     resolution=reason)
        db.add(AuditLog(user_id=user.id, action="payments.kiosk_exception_close", target_type="payment_intent",
                        target_id=str(intent.id), detail=reason[:500]))
        db.commit()
        return _exception_view(db, intent)

    if intent.status != RECOVERY_REQUIRED:
        raise _error(409, "already_resolved", f"This exception is already {intent.status}.")
    if action == "dismiss":
        intent.status = FAILED
        _merge_extra(intent, resolved_by=user.id, resolution=reason, resolved_at=_now().isoformat())
        db.add(AuditLog(user_id=user.id, action="payments.kiosk_exception_dismiss", target_type="payment_intent",
                        target_id=str(intent.id), detail=reason[:500]))
        db.commit()
        return _exception_view(db, intent)
    if action != "credit":
        raise _error(400, "bad_action", "action must be credit, dismiss or close.")
    value = int(amount if amount is not None else _money(intent.amount))
    if value <= 0:
        raise _error(400, "bad_amount", "Give the amount found in the cash box for this note.")
    session_id = int(visit_id or intent.session_id or 0)
    if not session_id:
        raise _error(400, "visit_required", "Say which visit this cash belongs to (visit_id).")
    row = _lock_visit(db, session_id)
    row.amount_paid = paid_total(db, row.id)
    credited = min(value, _remaining(db, row))
    _merge_extra(intent, resolved_by=user.id, resolution=reason, resolved_at=_now().isoformat())
    db.add(AuditLog(user_id=user.id, action="payments.kiosk_exception_credit", target_type="payment_intent",
                    target_id=str(intent.id), detail=f"{value} for visit {session_id}: {reason}"[:500]))
    if intent.session_id is None:
        intent.session_id = session_id
    record_succeeded_payment(
        db, row,
        amount=credited,
        method=METHOD,
        provider_id=PROVIDER_ID,
        operator_id=user.id,
        idempotency_key=f"kiosk-exception:{intent.id}",
        intent=intent,
        provider_transaction_id=f"kiosk-exception:{intent.id}",
        extra={"device_id": extra.get("device_id"), "note_value": value, "change_due": value - credited,
               "resolved_exception": intent.id},
    )
    db.refresh(intent)
    return _exception_view(db, intent)


def _device_cash_rows(db: Session, device: KioskDevice, since: datetime | None) -> list[PaymentTransaction]:
    query = select(PaymentTransaction).where(PaymentTransaction.provider_id == PROVIDER_ID)
    if since is not None:
        query = query.where(PaymentTransaction.created_at > since)
    return [t for t in db.scalars(query.order_by(PaymentTransaction.id)).all()
            if (t.extra or {}).get("device_id") == device.device_id]


def record_collection(
    db: Session,
    user: User,
    *,
    kiosk_device_pk: int,
    counted_amount: int,
    note: str = "",
) -> dict[str, Any]:
    """Record a cash-box count and compare it with the ledger since the last count."""
    device = db.get(KioskDevice, int(kiosk_device_pk))
    if device is None:
        raise _error(404, "device_not_found", "No kiosk device with that id.")
    last = db.scalar(select(CashBoxCollection).where(CashBoxCollection.kiosk_device_id == device.id)
                     .order_by(CashBoxCollection.counted_at.desc(), CashBoxCollection.id.desc()).limit(1))
    since = _aware(last.counted_at) if last else None
    rows = _device_cash_rows(db, device, since)
    ledger = sum(_money((t.extra or {}).get("note_value", t.amount)) for t in rows)
    change = sum(_money((t.extra or {}).get("change_due")) for t in rows)
    entry = CashBoxCollection(
        kiosk_device_id=device.id, period_start=since, counted_at=_now(), counted_amount=int(counted_amount),
        ledger_amount=ledger, change_due=change, notes_count=len(rows), currency="TZS", counted_by=user.id,
        note=str(note or "")[:400],
    )
    db.add(entry)
    db.add(AuditLog(user_id=user.id, action="payments.cash_box_count", target_type="kiosk_device",
                    target_id=str(device.id), detail=f"counted {int(counted_amount)} ledger {ledger}"))
    db.commit()
    db.refresh(entry)
    return collection_view(entry)


def collection_view(entry: CashBoxCollection) -> dict[str, Any]:
    counted = _money(entry.counted_amount)
    ledger = _money(entry.ledger_amount)
    start = _aware(entry.period_start)
    at = _aware(entry.counted_at)
    return {
        "id": entry.id,
        "kiosk_device_id": entry.kiosk_device_id,
        "period_start": start.isoformat() if start else None,
        "counted_at": at.isoformat() if at else None,
        "counted_amount": counted,
        "ledger_amount": ledger,
        "difference": counted - ledger,
        "change_due": _money(entry.change_due),
        "notes_count": int(entry.notes_count or 0),
        "currency": entry.currency or "TZS",
        "note": entry.note or "",
    }
