"""Kiosk device credentials (Phase 2.3), modelled on the node credential.

A kiosk PC is enrolled once by an administrator. It then signs in with
``POST /kiosk/auth`` (device id + credential) instead of a person's password,
and re-authenticates by itself when its session expires, so the kiosk does
not log out in the middle of a shift.

The device acts through a dedicated service account with the Kiosk Operator
role (kiosk.use, payments.create: find one visit and take payment for it; no
session list, payment history or dashboard). That account has an
unusable password and cannot use ``/auth/login``. Revoking the device disables
the account and deletes its sessions immediately.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.domain.site import DEFAULT_SITE_ID
from app.models import AuthSession, KioskDevice, Role, User, UserRole, UserStatus
from app.security import create_session, hash_password, verify_password

KIOSK_ROLE = "Kiosk Operator"
CASH_DEVICE_ROLE = "Kiosk Cash Device"
from app.services.users import SERVICE_ACCOUNT_PREFIX as KIOSK_USERNAME_PREFIX  # noqa: E402  one name for both
KIND_DESKTOP = "DESKTOP"
KIND_ANDROID_CASH = "ANDROID_CASH"
DEVICE_KINDS = {KIND_DESKTOP: KIOSK_ROLE, KIND_ANDROID_CASH: CASH_DEVICE_ROLE}
# Longer than a shift; the desktop also re-authenticates silently on expiry.
KIOSK_SESSION_HOURS = 24


def is_kiosk_service_account(username: str | None) -> bool:
    return str(username or "").startswith(KIOSK_USERNAME_PREFIX)


def device_dict(row: KioskDevice) -> dict:
    return {
        "id": row.id,
        "device_id": row.device_id,
        "name": row.name,
        "status": row.status,
        "site_id": row.site_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "kind": row.kind or KIND_DESKTOP,
        "attended": bool(row.attended if row.attended is not None else True),
        "last_note_seq": int(row.last_note_seq or 0),
        "app_version": row.app_version or "",
        "last_heartbeat_at": row.last_heartbeat_at.isoformat() if row.last_heartbeat_at else None,
        "health": dict(row.health or {}),
    }


def create_device(
    db: Session,
    *,
    name: str,
    created_by: int | None,
    site_id: int = DEFAULT_SITE_ID,
    kind: str = KIND_DESKTOP,
    attended: bool = True,
) -> tuple[KioskDevice, str]:
    kind = str(kind or KIND_DESKTOP).strip().upper()
    if kind not in DEVICE_KINDS:
        raise HTTPException(400, f"Unknown kiosk kind '{kind}'. Use {' or '.join(sorted(DEVICE_KINDS))}.")
    role_name = DEVICE_KINDS[kind]
    role = db.scalar(select(Role).where(Role.name == role_name))
    if role is None:
        raise HTTPException(503, f"{role_name} role is not initialized")
    device_id = f"kiosk-{secrets.token_hex(6)}"
    credential = secrets.token_urlsafe(32)
    account = User(
        username=f"{KIOSK_USERNAME_PREFIX}{device_id}",
        full_name=f"Kiosk device: {name}"[:160],
        # Nobody knows this password; the account is reachable only through
        # the device credential.
        password_hash=hash_password(secrets.token_urlsafe(48)),
        status=UserStatus.ACTIVE.value,
    )
    db.add(account)
    db.flush()
    db.add(UserRole(user_id=account.id, role_id=role.id))
    row = KioskDevice(
        device_id=device_id,
        site_id=int(site_id or DEFAULT_SITE_ID),
        name=(name or device_id)[:160],
        credential_hash=hash_password(credential),
        user_id=account.id,
        created_by=created_by,
        kind=kind,
        attended=bool(attended),
        last_note_seq=0,
        app_version="",
        health={},
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, credential


def authenticate_device(db: Session, device_id: str, credential: str) -> tuple[KioskDevice, User, str]:
    row = db.scalar(select(KioskDevice).where(KioskDevice.device_id == str(device_id or "").strip()))
    if (
        row is None
        or row.status != "ACTIVE"
        or row.revoked_at is not None
        or not row.credential_hash
        or not verify_password(row.credential_hash, str(credential or ""))
    ):
        raise HTTPException(401, "Invalid kiosk device or credential")
    user = db.get(User, row.user_id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        raise HTTPException(401, "Invalid kiosk device or credential")
    row.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    token = create_session(db, user, hours=KIOSK_SESSION_HOURS)
    return row, user, token


def device_for_pairing(db: Session, device_pk: int) -> tuple[KioskDevice | None, str]:
    """A fresh credential for a device approved by pairing (kiosk_pairing.py); none if it was revoked."""
    row = db.get(KioskDevice, device_pk)
    if row is None or row.status != "ACTIVE" or row.revoked_at is not None:
        return None, ""
    credential = secrets.token_urlsafe(32)
    row.credential_hash = hash_password(credential)
    db.flush()
    return row, credential


DELETED = "DELETED"


def _references(db: Session, table_name: str, key: int, skip: set[str]) -> int:
    """Rows in other tables that point at ``table_name.id == key`` (foreign keys only)."""
    from sqlalchemy import func

    from app.db import Base

    count = 0
    for table in Base.metadata.sorted_tables:
        if table.name in skip:
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == table_name and fk.column.name == "id":
                count += db.scalar(select(func.count()).select_from(table).where(fk.parent == key)) or 0
    return count


def open_cash_operations(db: Session, row: KioskDevice) -> int:
    """Cash payments this kiosk started that are not finished: money may be in the machine."""
    from app.services.kiosk_cash import PENDING, PROVIDER_ID, RECOVERY_REQUIRED
    from app.models import PaymentIntent

    intents = db.scalars(select(PaymentIntent).where(
        PaymentIntent.provider_id == PROVIDER_ID, PaymentIntent.status.in_((PENDING, RECOVERY_REQUIRED)))).all()
    return sum(1 for i in intents if (i.extra or {}).get("device_id") == row.device_id)


def delete_device(db: Session, row: KioskDevice) -> str:
    """Remove a kiosk for good. Returns "deleted" or "hidden".

    Refused while the kiosk has an unfinished cash payment (resolve it in
    Kiosk exceptions first). The device is revoked first, so it is signed out
    and its credential stops working either way. When nothing else refers to
    it, the device and its service account are removed. When money records do
    (cash box counts, payments it took), those must stay for the accounts:
    the device is kept as DELETED, without its credential, and no longer
    listed.
    """
    open_ops = open_cash_operations(db, row)
    if open_ops:
        raise HTTPException(409, f"This kiosk has {open_ops} unfinished cash payment(s). "
                                 "Resolve them under Kiosk exceptions, then delete it.")
    revoke_device(db, row)
    user = db.get(User, row.user_id)
    in_use = _references(db, "kiosk_devices", row.id, skip={"kiosk_devices"})
    if user is not None:
        in_use += _references(db, "users", user.id, skip={"user_roles", "auth_sessions", "kiosk_devices", "users"})
    if in_use:
        row.status = DELETED
        row.credential_hash = ""
        db.commit()
        return "hidden"
    db.delete(row)
    db.flush()
    if user is not None:
        db.execute(delete(UserRole).where(UserRole.user_id == user.id))
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        db.delete(user)
    db.commit()
    return "deleted"


def revoke_device(db: Session, row: KioskDevice) -> KioskDevice:
    row.status = "REVOKED"
    row.revoked_at = row.revoked_at or datetime.now(timezone.utc)
    user = db.get(User, row.user_id)
    if user is not None:
        user.status = UserStatus.DISABLED.value
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.commit()
    db.refresh(row)
    return row
