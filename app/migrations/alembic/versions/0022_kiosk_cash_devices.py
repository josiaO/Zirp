"""Android cash kiosks: device kind and health, note sequence, cash-box counts.

Additive. New columns on ``kiosk_devices`` (existing kiosks become
``kind='DESKTOP'``, attended, sequence 0, so they behave exactly as before)
and a new ``cash_box_collections`` table.

Downgrade drops the table and the columns (cash-box count history is lost;
payments are untouched).
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0022_kiosk_cash_devices"
down_revision = "0021_linked_vehicle_groups"
branch_labels = None
depends_on = None

_NEW_COLUMNS = (
    ("kind", lambda: sa.Column("kind", sa.String(20), nullable=False, server_default="DESKTOP")),
    ("attended", lambda: sa.Column("attended", sa.Boolean(), nullable=False, server_default=sa.true())),
    ("last_note_seq", lambda: sa.Column("last_note_seq", sa.Integer(), nullable=False, server_default="0")),
    ("app_version", lambda: sa.Column("app_version", sa.String(60), nullable=False, server_default="")),
    ("last_heartbeat_at", lambda: sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True)),
    ("health", lambda: sa.Column("health", sa.JSON(), nullable=True)),
)


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    inspector = _inspector()
    tables = set(inspector.get_table_names())
    if "kiosk_devices" in tables:
        existing = {c["name"] for c in inspector.get_columns("kiosk_devices")}
        # Plain ADD COLUMN (works on PostgreSQL and SQLite). Batch mode would
        # rebuild the table on SQLite and reflect every referenced table,
        # which fails on old databases that predate ``sites``.
        for name, make in _NEW_COLUMNS:
            if name not in existing:
                op.add_column("kiosk_devices", make())
    if "cash_box_collections" not in tables:
        op.create_table(
            "cash_box_collections",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kiosk_device_id", sa.Integer(), sa.ForeignKey("kiosk_devices.id"), nullable=False),
            sa.Column("period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("counted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("counted_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("ledger_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("change_due", sa.Numeric(12, 2), nullable=True),
            sa.Column("notes_count", sa.Integer(), nullable=True),
            sa.Column("currency", sa.String(8), nullable=True),
            sa.Column("counted_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("note", sa.String(400), nullable=True),
        )
        op.create_index("ix_cash_box_collections_kiosk_device_id", "cash_box_collections", ["kiosk_device_id"])
        op.create_index("ix_cash_box_collections_counted_at", "cash_box_collections", ["counted_at"])


def downgrade() -> None:
    inspector = _inspector()
    tables = set(inspector.get_table_names())
    if "cash_box_collections" in tables:
        op.drop_table("cash_box_collections")
    if "kiosk_devices" in tables:
        existing = {c["name"] for c in inspector.get_columns("kiosk_devices")}
        present = [name for name, _ in _NEW_COLUMNS if name in existing]
        if present:
            with op.batch_alter_table("kiosk_devices") as batch:
                for name in present:
                    batch.drop_column(name)
