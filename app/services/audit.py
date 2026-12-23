"""The audit log: who changed what, when, and from which computer."""

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import request_context
from app.models import AuditLog, User


@event.listens_for(AuditLog, "before_insert")
def _where_it_came_from(_mapper, connection, row: AuditLog) -> None:
    """Every audit row gets this, also those not written through write_audit."""
    if row.client_ip is None:
        row.client_ip = request_context.client_ip.get()
    if row.machine is None:
        row.machine = request_context.machine.get()
    if row.actor is None:
        name = connection.scalar(select(User.username).where(User.id == row.user_id)) if row.user_id else ""
        row.actor = str(name or "")[:80]


def key_change(before: str | None, after: str | None) -> str:
    """How a changed key is written down: "ab12 -> cd34", never the key."""
    from app.services.integration_secrets import fingerprint

    return f"{fingerprint(before) or 'none'} -> {fingerprint(after) or 'none'}"


def write_audit(db: Session, user: User | None, action: str, target_type: str = "", target_id: str = "", detail: str = ""):
    db.add(AuditLog(
        user_id=user.id if user else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=detail,
    ))
    db.commit()
