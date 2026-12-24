"""When the password was last typed again on a sign-in (app/services/step_up.py).

Additive: one nullable column. Downgrade drops it.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0025_session_confirmed_at"
down_revision = "0024_media_transfers"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if "auth_sessions" not in inspector.get_table_names():
        return set()          # a very old database: the table is created whole, with the column
    return {c["name"] for c in inspector.get_columns("auth_sessions")}


def upgrade() -> None:
    columns = _columns()
    if columns and "confirmed_at" not in columns:
        op.add_column("auth_sessions", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    if "confirmed_at" in _columns():
        with op.batch_alter_table("auth_sessions") as table:
            table.drop_column("confirmed_at")
