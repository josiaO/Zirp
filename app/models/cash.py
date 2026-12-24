"""The daily close (app/services/cash_close.py), and the locks the database itself keeps on it."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DDL, ForeignKey, Index, Integer, Numeric, String, event
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.domain.site import DEFAULT_SITE_ID

from .base import AwareDateTime, utcnow

COUNTED, APPROVED = "COUNTED", "APPROVED"


class CashClose(Base):
    """One count of the cash that one person or one kiosk took since the count before.

    Without a person and a kiosk: cash that was stored without a name.
    ``expected_amount`` is what Zirp recorded; for a kiosk the face value of its
    notes, and ``change_due`` what the attendant gave out of their own float.
    """
    __tablename__ = "cash_closes"
    __table_args__ = (Index("ix_cash_closes_state", "state"), Index("ix_cash_closes_closed_at", "closed_at"),
                      Index("ix_cash_closes_user_id", "user_id"), Index("ix_cash_closes_kiosk_device_id", "kiosk_device_id"),
                      Index("ix_cash_closes_root_id", "root_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), nullable=False, default=DEFAULT_SITE_ID, server_default=str(DEFAULT_SITE_ID))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    kiosk_device_id: Mapped[int | None] = mapped_column(ForeignKey("kiosk_devices.id"), nullable=True)
    period_start: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    closed_at: Mapped[datetime] = mapped_column(AwareDateTime(), nullable=False, default=utcnow)      # a correction keeps the first one's
    payments_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expected_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    change_due: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    counted_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="TZS")
    counted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    counted_at: Mapped[datetime] = mapped_column(AwareDateTime(), nullable=False, default=utcnow)
    note: Mapped[str] = mapped_column(String(400), nullable=False, default="")                       # of a correction: why
    state: Mapped[str] = mapped_column(String(20), nullable=False, default=COUNTED)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    corrects_id: Mapped[int | None] = mapped_column(ForeignKey("cash_closes.id"), nullable=True, unique=True)
    root_id: Mapped[int | None] = mapped_column(ForeignKey("cash_closes.id"), nullable=True)         # the first of a row of corrections


class CashClosePayment(Base):
    """Which close a cash payment is in. The key is the payment: it can be in one only."""
    __tablename__ = "cash_close_payments"
    transaction_id: Mapped[int] = mapped_column(ForeignKey("payment_transactions.id"), primary_key=True, autoincrement=False)
    close_id: Mapped[int] = mapped_column(ForeignKey("cash_closes.id"), nullable=False, index=True)


# What was counted never changes; approving is the only change, once. Migration 0031 holds the same statements.
_FIXED = ("site_id", "user_id", "kiosk_device_id", "period_start", "closed_at", "payments_count", "expected_amount", "change_due",
          "counted_amount", "counted_by", "counted_at", "note", "corrects_id", "root_id")
LOCKS = {
    "postgresql": (
        "CREATE OR REPLACE FUNCTION cash_close_locked() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'A daily close cannot be changed or removed'; END $$",
        "CREATE TRIGGER cash_closes_no_change BEFORE UPDATE ON cash_closes FOR EACH ROW WHEN (OLD.state = 'APPROVED' OR "
        + " OR ".join(f"OLD.{name} IS DISTINCT FROM NEW.{name}" for name in _FIXED) + ") EXECUTE FUNCTION cash_close_locked()",
        "CREATE TRIGGER cash_closes_no_delete BEFORE DELETE ON cash_closes FOR EACH ROW EXECUTE FUNCTION cash_close_locked()",
        "CREATE TRIGGER cash_close_payments_locked BEFORE UPDATE OR DELETE ON cash_close_payments FOR EACH ROW EXECUTE FUNCTION cash_close_locked()",
    ),
    "sqlite": (
        "CREATE TRIGGER cash_closes_no_change BEFORE UPDATE ON cash_closes FOR EACH ROW WHEN OLD.state = 'APPROVED' OR "
        + " OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in _FIXED)
        + " BEGIN SELECT RAISE(ABORT, 'A daily close cannot be changed or removed'); END",
        *(f"CREATE TRIGGER {name} BEFORE {what} ON {table} FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'A daily close cannot be changed or removed'); END"
          for name, what, table in (("cash_closes_no_delete", "DELETE", "cash_closes"), ("cash_close_payments_no_change", "UPDATE", "cash_close_payments"),
                                    ("cash_close_payments_no_delete", "DELETE", "cash_close_payments"))),
    ),
}
for _dialect, _statements in LOCKS.items():
    for _statement in _statements:
        event.listen(CashClosePayment.__table__, "after_create", DDL(_statement).execute_if(dialect=_dialect))
