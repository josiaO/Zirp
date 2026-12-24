"""Plate reads and payment prompts by their time, for the Manager view.

Without these two indexes a count of one day reads the whole table. The
nightly clean-up of old plate reads uses the first one too. Indexes only; no
data changes.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0030_manager_view"
down_revision = "0029_figures"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_vehicle_captures_created_at", "vehicle_captures"),
    ("ix_payment_intents_created_at", "payment_intents"),
)


def _missing(inspector: sa.Inspector, table: str, name: str) -> bool | None:
    """None: there is no such table."""
    if table not in inspector.get_table_names():
        return None
    return name not in {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    for name, table in INDEXES:
        if _missing(sa.inspect(op.get_bind()), table, name):
            op.create_index(name, table, ["created_at"])


def downgrade() -> None:
    for name, table in INDEXES:
        if _missing(sa.inspect(op.get_bind()), table, name) is False:
            op.drop_index(name, table_name=table)
