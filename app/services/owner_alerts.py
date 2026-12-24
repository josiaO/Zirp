"""Tells the owner about changes a thief would make first.

Stored as a staff notification and queued to the alert recipients; the alert
loop sends it later over SMS, e-mail or webhook. So a provider that is down
never holds up or undoes the change, and an error here is only logged.
Never contains a secret: field names only.

They are sent even when alerts are switched off, because switching alerts off
or removing the owner's number is exactly what should be reported.
"""

from __future__ import annotations

import logging
import platform
from datetime import datetime, timezone
from typing import Iterable

from sqlalchemy.orm import Session

from app import request_context
from app.models import User

log = logging.getLogger("smartpark")

SECURITY = "SECURITY"
POWERFUL = {"*", "users.manage", "settings.manage"}


def recipients(db: Session) -> list[dict[str, str]]:
    from app.services.alerts import active_recipients, alert_settings

    return active_recipients(alert_settings(db))


def tell(db: Session, user: User, what: str, fields: Iterable[str] = (), *, also_to: Iterable[dict[str, str]] = ()) -> None:
    """Queue one alert. Call it after the change is committed; it commits its own rows."""
    try:
        from app.services.alerts import _site_local
        from app.services.staff_notifications import notify

        name = user.username
        where = request_context.machine.get() or request_context.client_ip.get() or "an unknown computer"
        when = _site_local(datetime.now(timezone.utc), db)
        lines = [f"By: {name}", f"When: {when}", f"From: {where}"
                 + (f" ({request_context.client_ip.get()})" if request_context.machine.get() and request_context.client_ip.get() else ""),
                 f"Site Server: {platform.node() or 'unknown'}"]
        names = [str(field) for field in fields]
        if names:
            lines.insert(0, "Changed: " + ", ".join(names))
        lines.append("If nobody you trust did this, change the administrator password now.")
        notify(db, kind=SECURITY, title=f"Zirp security: {what} by {name}, {when}, from {where}", body="\n".join(lines),
               even_if_off=True, also_to=list(also_to))
        db.commit()
    except Exception as exc:  # noqa: BLE001 - the change itself is saved and must stay saved
        db.rollback()
        log.error("the owner could not be told about a change (%s): %s", what, type(exc).__name__)


def user_changed(db: Session, actor: User, before: dict | None, after: dict | None, *, password: bool = False) -> None:
    """*before* and *after* are ``user_dict`` values; None means the user did not exist, or is gone."""
    def powerful(user: dict | None) -> bool:
        return bool(user and POWERFUL & set(user["permissions"]))

    name = (after or before or {}).get("username", "")
    if before is None:
        if powerful(after):
            tell(db, actor, f"new administrator \"{name}\" added", [f"roles: {', '.join(after['roles'])}"])
    elif after is None:
        if powerful(before):
            tell(db, actor, f"administrator \"{name}\" deleted")
    elif set(before["roles"]) != set(after["roles"]):
        tell(db, actor, f"roles of \"{name}\" changed",
             [f"roles: {', '.join(sorted(before['roles'])) or 'none'} -> {', '.join(sorted(after['roles'])) or 'none'}"])
    elif powerful(after) and (password or before["status"] != after["status"]):
        tell(db, actor, f"sign-in of administrator \"{name}\" changed",
             (["password"] if password else []) + (["status"] if before["status"] != after["status"] else []))
