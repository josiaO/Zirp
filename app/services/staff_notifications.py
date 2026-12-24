"""Staff notifications: things the mall should know about, outside the barrier alerts.

A notification is stored first (staff see it in the desktop and portal
whatever happens to delivery), then one delivery row per alert recipient (the
recipients set in Settings -> Integrations) is queued and sent by the alert delivery
loop with the same SMS / email / webhook senders and backoff. A message to an
applicant (approved / declined) is a delivery to that applicant's phone.

Delivery never blocks the request that caused it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import NotificationDelivery, StaffNotification, as_utc, utcnow

log = logging.getLogger("smartpark")

PENDING = "PENDING"
SENDING = "SENDING"
SENT = "SENT"
RETRY = "RETRY"
DEAD = "DEAD"
CLAIM_TIMEOUT = timedelta(minutes=5)

# kinds
NEW_APPLICATION = "SUBSCRIPTION_APPLICATION"
PLAN_CHANGED = "SUBSCRIPTION_PLAN_CHANGED"
SUBSCRIPTION_PAID = "SUBSCRIPTION_PAID"
APPLICANT_MESSAGE = "APPLICANT_MESSAGE"
OWNER_DIGEST = "OWNER_DIGEST"            # app/services/digest.py; holds the site's money, so staff never see it in their list
DIGEST_KEEPS_TRYING = timedelta(hours=16)  # an internet connection that is down in the morning must not cost the owner the day


def _now() -> datetime:
    return datetime.now(timezone.utc)


def notify(
    db: Session,
    *,
    kind: str,
    title: str,
    body: str = "",
    ref_type: str = "",
    ref_id: int | None = None,
    to_staff: bool = True,
    extra_sms: list[tuple[str, str]] | None = None,
    even_if_off: bool = False,
    also_to: list[dict[str, str]] | None = None,
) -> StaffNotification:
    """Store a notification and queue its deliveries. Caller commits.

    ``extra_sms``: (phone, text) pairs, e.g. the applicant's own number.
    ``even_if_off``: also when alerts are switched off. ``also_to``: recipients
    besides the saved ones, e.g. those that were just removed.
    """
    note = StaffNotification(kind=kind, title=title[:200], body=body, ref_type=ref_type, ref_id=ref_id)
    db.add(note)
    db.flush()
    targets: list[tuple[str, str, str]] = []
    if to_staff:
        from app.services.alerts import active_recipients, alert_settings

        cfg = alert_settings(db)
        if even_if_off or cfg.get("enabled", True):
            for recipient in [*active_recipients(cfg), *(also_to or [])]:
                channel = str(recipient.get("channel") or "").lower()
                to = str(recipient.get("to") or "").strip()
                if channel in {"sms", "email", "webhook"} and to:
                    text = f"{title}\n{body}".strip() if channel != "sms" else title[:150]
                    targets.append((channel, to, text))
    for phone, text in extra_sms or []:
        if phone:
            targets.append(("sms", phone, text[:300]))
    seen = set()
    for channel, to, text in targets:
        if (channel, to) in seen:
            continue
        seen.add((channel, to))
        db.add(NotificationDelivery(notification_id=note.id, channel=channel, recipient=to[:300], text=text,
                                    status=PENDING, next_attempt_at=_now()))
    db.flush()
    return note


def notification_dict(row: StaffNotification) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "title": row.title,
        "body": row.body or "",
        "ref_type": row.ref_type or "",
        "ref_id": row.ref_id,
        "created_at": as_utc(row.created_at).isoformat() if row.created_at else None,
        "read": row.read_at is not None,
    }


def list_notifications(db: Session, *, unread_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
    stmt = select(StaffNotification).where(StaffNotification.kind != OWNER_DIGEST).order_by(StaffNotification.id.desc()).limit(limit)
    if unread_only:
        stmt = stmt.where(StaffNotification.read_at.is_(None))
    return [notification_dict(row) for row in db.scalars(stmt).all()]


def mark_read(db: Session, ids: list[int], *, user_id: int | None) -> int:
    result = db.execute(
        update(StaffNotification)
        .where(StaffNotification.id.in_([int(i) for i in ids]), StaffNotification.read_at.is_(None))
        .values(read_at=utcnow(), read_by=user_id)
    )
    db.commit()
    return int(result.rowcount or 0)


# ----------------------------------------------------------------------- delivery

def _backoff_seconds(attempts: int) -> int:
    return int(min(3600, 15 * (2 ** max(0, attempts - 1))))


def _send(delivery: NotificationDelivery, note: StaffNotification) -> str:
    from app.services import alerts

    if delivery.channel == "sms":
        return alerts.send_sms(delivery.recipient, delivery.text or note.title)
    if delivery.channel == "email":
        if note.kind == OWNER_DIGEST:
            from app.services import digest

            return alerts.send_email(delivery.recipient, note.title, delivery.text, reference=f"notice-{delivery.id}",
                                     html=digest.as_html(json.loads(note.body)))
        subject = note.title if note.title.startswith("Zirp") else f"Zirp: {note.title}"
        return alerts.send_email(delivery.recipient, subject, delivery.text or note.body,
                                 reference=f"notice-{delivery.id}")
    if delivery.channel == "webhook":
        return alerts.send_webhook(delivery.recipient, {
            "type": f"zirp.{note.kind.lower()}", "title": note.title, "text": note.body,
            "ref_type": note.ref_type, "ref_id": note.ref_id,
        })
    raise ValueError(f"Unknown channel {delivery.channel}")


def deliver_due(db: Session, *, now: datetime | None = None, sender: Callable | None = None, limit: int = 20) -> dict[str, int]:
    """Claim due deliveries atomically (safe with two Site Services) and send them."""
    now = now or _now()
    send = sender or _send
    counts = {"sent": 0, "retry": 0, "dead": 0}
    candidates = db.scalars(
        select(NotificationDelivery.id)
        .where(or_(
            (NotificationDelivery.status.in_([PENDING, RETRY])) & (NotificationDelivery.next_attempt_at <= now),
            (NotificationDelivery.status == SENDING) & (NotificationDelivery.claimed_at < now - CLAIM_TIMEOUT),
        ))
        .order_by(NotificationDelivery.id)
        .limit(limit)
    ).all()
    for delivery_id in candidates:
        claimed = db.execute(
            update(NotificationDelivery)
            .where(NotificationDelivery.id == delivery_id,
                   or_(NotificationDelivery.status.in_([PENDING, RETRY]),
                       (NotificationDelivery.status == SENDING) & (NotificationDelivery.claimed_at < now - CLAIM_TIMEOUT)))
            .values(status=SENDING, claimed_at=now)
        )
        db.commit()
        if claimed.rowcount != 1:
            continue
        delivery = db.get(NotificationDelivery, delivery_id)
        note = db.get(StaffNotification, delivery.notification_id)
        try:
            send(delivery, note)
        except Exception as exc:  # provider down, bad address: retry with backoff
            db.rollback()
            delivery = db.get(NotificationDelivery, delivery_id)
            delivery.attempts = int(delivery.attempts or 0) + 1
            delivery.last_error = f"{type(exc).__name__}: {exc}"[:500]
            waits = note.kind == OWNER_DIGEST and now - as_utc(note.created_at) < DIGEST_KEEPS_TRYING
            if delivery.attempts >= int(settings.alerts_max_attempts or 8) and not waits:
                delivery.status = DEAD
                counts["dead"] += 1
                log.error("NOTIFY dead id=%s channel=%s: %s", delivery.id, delivery.channel, delivery.last_error)
            else:
                delivery.status = RETRY
                delivery.next_attempt_at = now + timedelta(seconds=_backoff_seconds(delivery.attempts))
                counts["retry"] += 1
        else:
            delivery.status = SENT
            delivery.sent_at = now
            delivery.attempts = int(delivery.attempts or 0) + 1
            delivery.last_error = ""
            counts["sent"] += 1
        db.commit()
    return counts


def deliver_due_once() -> dict[str, int]:
    from app.db import short_session

    with short_session() as db:
        return deliver_due(db)
