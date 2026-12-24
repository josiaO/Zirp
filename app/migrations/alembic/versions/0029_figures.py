"""What the shared figures (app/services/figures.py) need.

``payment_transactions.is_test``: a payment made with a simulated provider, a
provider's test mode or on a test visit; it never counts as money.
``payment_transactions.reversed_at``: when the provider reported that it took
the money back. ``parking_sessions.closed_by_supervisor``: a person closed the
visit, the lane did not see the car leave. All three are filled in for the
rows already there, as far as the database can tell. Test payments made
earlier in a provider's own test mode carry no mark of it and stay as they are.

And indexes on the times everything is counted by.
"""

from __future__ import annotations

from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


revision = "0029_figures"
down_revision = "0028_capture_photo_lookup"
branch_labels = None
depends_on = None

COLUMNS = (
    ("payment_transactions", "is_test", lambda: sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false())),
    ("payment_transactions", "reversed_at", lambda: sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True)),
    ("parking_sessions", "closed_by_supervisor",
     lambda: sa.Column("closed_by_supervisor", sa.Boolean(), nullable=False, server_default=sa.false())),
)
INDEXES = (
    ("ix_payment_transactions_confirmed_at", "payment_transactions", "confirmed_at"),
    ("ix_payment_transactions_reversed_at", "payment_transactions", "reversed_at"),
    ("ix_parking_sessions_entry_time", "parking_sessions", "entry_time"),
    ("ix_parking_sessions_exit_time", "parking_sessions", "exit_time"),
    ("ix_access_decisions_created_at", "access_decisions", "created_at"),
)


def _look() -> tuple[set[str], sa.Inspector]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names()), inspector


def _columns(inspector: sa.Inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def _indexes(inspector: sa.Inspector, table: str) -> set[str]:
    return {index["name"] for index in inspector.get_indexes(table)}


def _mark_test_payments(bind) -> None:
    bind.execute(sa.text(
        "UPDATE payment_transactions SET is_test = :yes WHERE provider_id = 'simulated' "
        "OR method IN ('MOBILE_SIMULATED', 'CARD_SIMULATED') "
        "OR session_id IN (SELECT id FROM parking_sessions WHERE simulated = :yes)"
    ).bindparams(sa.bindparam("yes", True, sa.Boolean())))


def _date_reversals(bind) -> None:
    intents = sa.table("payment_intents", sa.column("id", sa.Integer), sa.column("status", sa.String),
                       sa.column("provider_id", sa.String), sa.column("extra", sa.JSON))
    payments = sa.table("payment_transactions", sa.column("intent_id", sa.Integer), sa.column("status", sa.String),
                        sa.column("reversed_at", sa.DateTime(timezone=True)))
    for intent_id, extra in bind.execute(sa.select(intents.c.id, intents.c.extra).where(
            intents.c.status == "SUCCEEDED",
            intents.c.provider_id.not_in(("kiosk_manual", "kiosk_cash", "desk", "simulated")))).all():
        try:
            when = datetime.fromisoformat(str((extra or {}).get("reversal_reported_at") or ""))
        except (ValueError, AttributeError):
            continue
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        bind.execute(payments.update().where(payments.c.intent_id == intent_id, payments.c.status == "SUCCEEDED")
                     .values(reversed_at=when.astimezone(timezone.utc)))


def _mark_supervised(bind) -> None:
    bind.execute(sa.text(
        "UPDATE parking_sessions SET closed_by_supervisor = :yes WHERE id IN "
        "(SELECT session_id FROM access_decisions WHERE outcome = 'SUPERVISED_CLOSE' AND session_id IS NOT NULL)"
    ).bindparams(sa.bindparam("yes", True, sa.Boolean())))


def upgrade() -> None:
    tables, inspector = _look()
    if not {"payment_transactions", "parking_sessions"} <= tables:
        return                # a very old database: the tables are created whole
    added = set()
    for table, name, column in COLUMNS:
        if name not in _columns(inspector, table):
            op.add_column(table, column())
            added.add(name)
    bind = op.get_bind()
    if "is_test" in added and "simulated" in _columns(inspector, "parking_sessions"):
        _mark_test_payments(bind)
    if "reversed_at" in added and "payment_intents" in tables:
        _date_reversals(bind)
    if "closed_by_supervisor" in added and "access_decisions" in tables:
        _mark_supervised(bind)
    for name, table, column in INDEXES:
        if table in tables and name not in _indexes(inspector, table):
            op.create_index(name, table, [column])


def downgrade() -> None:
    tables, inspector = _look()
    for name, table, _column in INDEXES:
        if table in tables and name in _indexes(inspector, table):
            op.drop_index(name, table_name=table)
    for table, name, _column in COLUMNS:
        if table in tables and name in _columns(inspector, table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(name)
