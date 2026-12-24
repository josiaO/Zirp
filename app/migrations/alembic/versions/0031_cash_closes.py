"""The daily close: who counted which cash, and the locks on what was approved.

A payment is in one close only (its number is the key), and a trigger refuses
any change of an approved close. The kiosk cash-box counts made before this are
copied as approved ones, without a name for who approved them: they were final
then. The old table stays as it is.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


revision = "0031_cash_closes"
down_revision = "0030_manager_view"
branch_labels = None
depends_on = None

FIXED = ("site_id", "user_id", "kiosk_device_id", "period_start", "closed_at", "payments_count", "expected_amount",
         "change_due", "counted_amount", "counted_by", "counted_at", "note", "corrects_id", "root_id")
REFUSED = "A daily close cannot be changed or removed"


def _locks(dialect: str) -> list[str]:
    if dialect == "postgresql":
        changed = " OR ".join(f"OLD.{name} IS DISTINCT FROM NEW.{name}" for name in FIXED)
        run = "FOR EACH ROW EXECUTE FUNCTION cash_close_locked()"
        return [
            f"CREATE OR REPLACE FUNCTION cash_close_locked() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION '{REFUSED}'; END $$",
            f"CREATE TRIGGER cash_closes_no_change BEFORE UPDATE ON cash_closes FOR EACH ROW WHEN (OLD.state = 'APPROVED' OR {changed}) "
            "EXECUTE FUNCTION cash_close_locked()",
            f"CREATE TRIGGER cash_closes_no_delete BEFORE DELETE ON cash_closes {run}",
            f"CREATE TRIGGER cash_close_payments_locked BEFORE UPDATE OR DELETE ON cash_close_payments {run}",
        ]
    changed = " OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in FIXED)
    refuse = f"BEGIN SELECT RAISE(ABORT, '{REFUSED}'); END"
    return [
        f"CREATE TRIGGER cash_closes_no_change BEFORE UPDATE ON cash_closes FOR EACH ROW WHEN OLD.state = 'APPROVED' OR {changed} {refuse}",
        *(f"CREATE TRIGGER {name} BEFORE {what} ON {table} FOR EACH ROW {refuse}" for name, what, table in (
            ("cash_closes_no_delete", "DELETE", "cash_closes"), ("cash_close_payments_no_change", "UPDATE", "cash_close_payments"),
            ("cash_close_payments_no_delete", "DELETE", "cash_close_payments"))),
    ]


def _moment(value) -> datetime | None:
    """PostgreSQL answers with a moment, SQLite with text."""
    if value is None:
        return None
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _copy_old_counts(bind) -> None:
    kiosks = {row.id: row for row in bind.execute(sa.text("SELECT id, device_id, site_id FROM kiosk_devices"))}
    old = bind.execute(sa.text(
        "SELECT id, kiosk_device_id, period_start, counted_at, counted_amount, ledger_amount, change_due, notes_count, currency, counted_by, note "
        "FROM cash_box_collections ORDER BY counted_at, id")).all()
    if not old:
        return
    notes: dict[str, list] = {}
    for number, extra, at in bind.execute(sa.text(
            "SELECT id, extra, created_at FROM payment_transactions WHERE provider_id = 'kiosk_cash' ORDER BY id")):
        extra = json.loads(extra) if isinstance(extra, (str, bytes)) else extra or {}
        notes.setdefault(str(extra.get("device_id") or ""), []).append((number, _moment(at)))
    when = sa.DateTime(timezone=True)
    closes = sa.table("cash_closes", *(sa.column(name) for name in (
        "id", "site_id", "user_id", "kiosk_device_id", "payments_count", "expected_amount", "change_due", "counted_amount", "currency", "counted_by",
        "note", "state")), *(sa.column(name, when) for name in ("period_start", "closed_at", "counted_at")))
    links = sa.table("cash_close_payments", sa.column("transaction_id"), sa.column("close_id"))
    used: set[int] = set()
    for row in old:
        kiosk = kiosks.get(row.kiosk_device_id)
        if kiosk is None:
            continue
        start, end = _moment(row.period_start), _moment(row.counted_at)
        number = bind.execute(sa.insert(closes).values(
            site_id=kiosk.site_id or 1, kiosk_device_id=kiosk.id, period_start=start, closed_at=end, counted_at=end, payments_count=row.notes_count or 0,
            expected_amount=row.ledger_amount or 0, change_due=row.change_due or 0, counted_amount=row.counted_amount or 0, currency=row.currency or "TZS",
            counted_by=row.counted_by, note=row.note or "", state="APPROVED").returning(closes.c.id)).scalar_one()
        found = [payment for payment, at in notes.get(kiosk.device_id, []) if at <= end and (start is None or at > start) and payment not in used]
        used.update(found)
        if found:
            bind.execute(sa.insert(links), [{"transaction_id": payment, "close_id": number} for payment in found])


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "cash_closes" in tables or not {"payment_transactions", "kiosk_devices", "users", "sites"} <= tables:
        return
    money = lambda name: sa.Column(name, sa.Numeric(12, 2), nullable=False)  # noqa: E731
    when = lambda name, empty: sa.Column(name, sa.DateTime(timezone=True), nullable=empty)  # noqa: E731
    points = lambda name, table, **more: sa.Column(name, sa.Integer(), sa.ForeignKey(f"{table}.id"), nullable=True, **more)  # noqa: E731
    op.create_table(
        "cash_closes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("sites.id"), nullable=False, server_default="1"),
        points("user_id", "users"), points("kiosk_device_id", "kiosk_devices"),
        when("period_start", True), when("closed_at", False),
        sa.Column("payments_count", sa.Integer(), nullable=False),
        money("expected_amount"), money("change_due"), money("counted_amount"),
        sa.Column("currency", sa.String(8), nullable=False),
        points("counted_by", "users"), when("counted_at", False),
        sa.Column("note", sa.String(400), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        points("approved_by", "users"), when("approved_at", True),
        points("corrects_id", "cash_closes", unique=True), points("root_id", "cash_closes"),
    )
    for name in ("state", "closed_at", "user_id", "kiosk_device_id", "root_id"):
        op.create_index(f"ix_cash_closes_{name}", "cash_closes", [name])
    op.create_table(
        "cash_close_payments",
        sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("payment_transactions.id"), primary_key=True, autoincrement=False),
        sa.Column("close_id", sa.Integer(), sa.ForeignKey("cash_closes.id"), nullable=False),
    )
    op.create_index("ix_cash_close_payments_close_id", "cash_close_payments", ["close_id"])
    if "cash_box_collections" in tables:
        _copy_old_counts(bind)
    for statement in _locks(bind.dialect.name):
        op.execute(statement)


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("cash_close_payments", "cash_closes"):
        if table in tables:
            op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS cash_close_locked()")
