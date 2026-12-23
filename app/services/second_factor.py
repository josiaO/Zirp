"""A code from the phone as well as the password, for people who can change the site.

Optional, per person. Standard time-based codes (RFC 6238: SHA-1, 6 digits, 30
seconds), so any authenticator app works and nothing needs the internet.

The shared secret is kept in the Site Server's protected store, never in the
database: a stolen backup does not give it away, and a database restored on
another computer needs the recovery codes or ``zirpctl reset-second-factor``.
The database says who has it on, which code was used last (each works once),
and holds the recovery codes as hashes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.infrastructure.secrets import SecretStoreError
from app.models import AuthSession, User, UserRecoveryCode, UserSecondFactor
from app.models.base import utcnow
from app.security import _token_hash, user_permissions
from app.services import integration_secrets
from app.services.audit import write_audit
from app.services.redaction import register_secret

log = logging.getLogger("smartpark")

STEP = 30
DRIFT = 1                    # one step either way: a slow typist or a clock a little off
RECOVERY_CODES = 10
OFFERED_TO = {"*", "settings.manage", "users.manage"}


def _ref(user_id: int) -> str:
    return f"totp:user-{user_id}"


def _code(secret: str, counter: int) -> str:
    digest = hmac.new(base64.b32decode(secret), counter.to_bytes(8, "big"), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def code_at(secret: str, when: float) -> str:
    return _code(secret, int(when) // STEP)


def _read(user_id: int) -> str:
    try:
        store = integration_secrets._store()
        value = store.get(_ref(user_id)) if store.exists(_ref(user_id)) else ""
    except (SecretStoreError, OSError, ValueError) as exc:
        log.error("the stored second-factor secret of user_id=%s could not be read (%s)", user_id, type(exc).__name__)
        return ""
    if value:
        register_secret(value)
    return value


def _forget_secret(user_id: int) -> None:
    try:
        integration_secrets._store().delete(_ref(user_id))
    except (SecretStoreError, OSError, ValueError) as exc:
        log.warning("the second-factor secret of user_id=%s could not be removed (%s)", user_id, type(exc).__name__)


def _row(db: Session, user_id: int) -> UserSecondFactor | None:
    return db.get(UserSecondFactor, user_id)


def enabled(db: Session, user: User) -> bool:
    row = _row(db, user.id)
    return row is not None and row.enabled_at is not None


def available(user: User) -> bool:
    return bool(OFFERED_TO & user_permissions(user))


def status(db: Session, user: User) -> dict:
    left = db.scalar(select(func.count()).select_from(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id)) or 0
    return {"enabled": enabled(db, user), "available": available(user), "recovery_left": int(left)}


def _hash(code: str) -> str:
    # 80 random bits: a plain hash can't be searched, so no slow one is needed.
    return hashlib.sha256(code.encode("ascii", "replace")).hexdigest()


def _tidy(code: str) -> str:
    return "".join(ch for ch in str(code or "").lower() if ch.isalnum())


def _step_of(secret: str, code: str) -> int | None:
    if not code.isascii():
        return None
    now = int(time.time()) // STEP
    for counter in range(now - DRIFT, now + DRIFT + 1):
        if hmac.compare_digest(_code(secret, counter), code):
            return counter
    return None


def accept(db: Session, user: User, code: str) -> bool:
    """Use up a code from the phone, or a recovery code. The database decides, so two requests can't share one."""
    code = _tidy(code)
    if not code.isascii():
        return False
    if len(code) == 6 and code.isdigit():
        secret = _read(user.id)
        step = _step_of(secret, code) if secret else None
        if step is None:
            return False
        used = db.execute(update(UserSecondFactor).where(UserSecondFactor.user_id == user.id, UserSecondFactor.last_step < step)
                          .values(last_step=step))
        db.commit()
        return used.rowcount == 1
    gone = db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.code_hash == _hash(code)))
    db.commit()
    if gone.rowcount != 1:
        return False
    write_audit(db, user, "auth.recovery_code_used", "user", str(user.id), "A recovery code was used in place of the phone")
    return True


def check_sign_in(db: Session, user: User, code: str) -> None:
    """After the password was right: refuse unless the second factor is off or *code* is good."""
    if not enabled(db, user):
        return
    if not str(code or "").strip():
        raise HTTPException(401, {"code": "second_factor_required",
                                  "message": "Enter the 6-digit code from your authenticator app, or a recovery code."})
    if accept(db, user, code):
        return
    message = "That code is not correct, or was already used. Wait for the next one."
    if not _read(user.id):
        message = "This server can't check phone codes for your account. Use a recovery code."
    raise HTTPException(401, {"code": "second_factor_wrong", "message": message})


def start(db: Session, user: User) -> dict:
    """A new secret and its QR code. Nothing changes at sign-in until ``enable``."""
    if not available(user):
        raise HTTPException(403, "Two-step sign-in is for people who can change settings or users.")
    if enabled(db, user):
        raise HTTPException(409, "Two-step sign-in is already on. Turn it off first to use another phone.")
    from app.infrastructure.hardware.printers import qr_png_bytes

    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    register_secret(secret)
    try:
        integration_secrets._store().put(_ref(user.id), secret)
    except (SecretStoreError, OSError) as exc:
        raise HTTPException(503, "The Site Server could not store the secret. Nothing was changed.") from exc
    uri = f"otpauth://totp/{quote('Zirp:' + user.username)}?secret={secret}&issuer=Zirp"
    return {"secret": secret, "uri": uri, "qr_png": base64.b64encode(qr_png_bytes(uri)).decode("ascii")}


def enable(db: Session, user: User, code: str, token: str | None) -> dict:
    """Turn it on once the phone has shown it works. The recovery codes are returned this once."""
    if enabled(db, user):
        raise HTTPException(409, "Two-step sign-in is already on.")
    secret = _read(user.id)
    step = _step_of(secret, _tidy(code)) if secret else None
    if step is None:
        raise HTTPException(403, {"code": "second_factor_wrong",
                                  "message": "That code is not correct. Check that the phone and the Site Server show the same time."})
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = base64.b32encode(secrets.token_bytes(10)).decode("ascii").lower()
        codes.append("-".join(raw[i:i + 4] for i in range(0, 16, 4)))
    row = _row(db, user.id)
    if row is None:
        row = UserSecondFactor(user_id=user.id)
        db.add(row)
    row.enabled_at, row.last_step = utcnow(), step
    db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id))
    db.add_all(UserRecoveryCode(user_id=user.id, code_hash=_hash(_tidy(one))) for one in codes)
    # Someone already signed in with only the password must sign in again.
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.token_hash != _token_hash(token or "")))
    write_audit(db, user, "auth.second_factor_on", "user", str(user.id), f"Two-step sign-in turned on for {user.username}")
    return {"ok": True, "recovery_codes": codes}


def _clear(db: Session, user_id: int) -> bool:
    db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
    gone = db.execute(delete(UserSecondFactor).where(UserSecondFactor.user_id == user_id))
    return gone.rowcount == 1


def disable(db: Session, user: User, code: str) -> dict:
    if enabled(db, user) and not accept(db, user, code):
        raise HTTPException(403, {"code": "second_factor_wrong", "message": "That code is not correct, or was already used."})
    if _clear(db, user.id):
        write_audit(db, user, "auth.second_factor_off", "user", str(user.id), f"Two-step sign-in turned off for {user.username}")
        from app.services.owner_alerts import tell

        tell(db, user, f"two-step sign-in of \"{user.username}\" turned off")
    _forget_secret(user.id)
    return {"ok": True}


def reset(db: Session, username: str) -> bool:
    """For ``zirpctl reset-second-factor``: someone lost the phone and the recovery codes."""
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        raise LookupError(username)
    was_on = _clear(db, user.id)
    if was_on:
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        write_audit(db, None, "auth.second_factor_reset", "user", str(user.id),
                    f"Two-step sign-in of {user.username} turned off on the Site Server (zirpctl)")
    db.commit()
    _forget_secret(user.id)
    return was_on
