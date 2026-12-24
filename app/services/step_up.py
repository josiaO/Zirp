"""Typing the password again before a change that could cost the site money.

A signed-in desktop is often left open at a counter. Payment keys, alert
recipients, users and kiosks therefore need the password once more; the sign-in
then counts as confirmed for five minutes. Signing in does not count: the point
is that the person is at the keyboard now.

Clients see ``403 {"code": "reauth_required"}``, ask for the password, send it
to ``POST /auth/confirm`` and repeat the request.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AuthSession, User
from app.security import _token_hash, oauth2_scheme, require, verify_password
from app.services.login_throttle import LoginThrottle
from app.services.public_ingress import _RateLimiter

log = logging.getLogger("smartpark")

WINDOW = timedelta(minutes=5)
CHANGES_A_MINUTE = 30
TESTS_A_MINUTE = 6
TELL_THE_OWNER_AFTER = 3        # wrong passwords within the throttle's window

_throttle = LoginThrottle()      # its own counters: guesses here never lock the sign-in page, or the reverse
_limiter = _RateLimiter()


def reset() -> None:
    _throttle.reset()
    _limiter.reset()


def _refused(status: int, code: str, message: str, **headers) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message}, headers=headers or None)


def _session(db: Session, token: str | None) -> AuthSession | None:
    return db.scalar(select(AuthSession).where(AuthSession.token_hash == _token_hash(token or "")))


def check_password(db: Session, user: User, password: str, *, doing: str, code: str = "wrong_password") -> None:
    """Raise unless *password* is this person's. Wrong ones are counted, written down and slowed."""
    who = f"confirm-{user.id}"
    wait = _throttle.check(who, who)
    if wait > 0:
        seconds = max(1, math.ceil(wait))
        raise _refused(429, "too_many_attempts", f"Too many wrong passwords. Try again in {seconds} seconds.",
                       **{"Retry-After": str(seconds)})
    if not verify_password(user.password_hash, password):
        from app.services.audit import write_audit

        _throttle.record_failure(who, who)
        log.warning("password confirmation failed user_id=%s", user.id)
        write_audit(db, user, "auth.confirm_failed", "user", str(user.id), f"Wrong password when {doing}")
        if _throttle.failures(who, who) == TELL_THE_OWNER_AFTER:
            from app.services.owner_alerts import tell

            tell(db, user, f"{TELL_THE_OWNER_AFTER} wrong passwords when {doing}")
        # Not 401: clients read that as "your sign-in has ended".
        raise _refused(403, code, "That password is not correct.")
    _throttle.record_success(who, who)


def confirm(db: Session, token: str | None, user: User, password: str) -> dict:
    """Check the password and mark this sign-in (and only this one) as confirmed."""
    check_password(db, user, password, doing="confirming a protected change")
    db.execute(update(AuthSession).where(AuthSession.token_hash == _token_hash(token or ""))
               .values(confirmed_at=datetime.now(timezone.utc)))
    db.commit()
    return {"ok": True, "expires_in": int(WINDOW.total_seconds())}


def is_confirmed(db: Session, token: str | None) -> bool:
    row = _session(db, token)
    at = row.confirmed_at if row is not None else None
    if at is None:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    # A mark from the future (the clock was set back) is not trusted either.
    return timedelta(0) <= datetime.now(timezone.utc) - at < WINDOW


def limit(user: User, kind: str, per_minute: int) -> None:
    if not _limiter.allow((kind, str(user.id)), limit=per_minute, window_seconds=60):
        raise _refused(429, "too_many_requests", "Too many requests. Wait a minute and try again.", **{"Retry-After": "60"})


def demand(db: Session, token: str | None, user: User) -> None:
    """Raise unless this sign-in was confirmed in the last five minutes."""
    limit(user, "change", CHANGES_A_MINUTE)
    if not is_confirmed(db, token):
        raise _refused(403, "reauth_required", "Enter your password again to make this change.")


def require_confirmed(permission: str):
    """Like ``require``, and the password was typed again recently.

    The permission comes first: nobody is asked for a password for something
    they may not do anyway.
    """
    def dep(user: User = Depends(require(permission)), token: str | None = Depends(oauth2_scheme),
            db: Session = Depends(get_db)) -> User:
        demand(db, token, user)
        return user
    return dep
