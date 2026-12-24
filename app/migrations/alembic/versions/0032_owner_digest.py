"""A key that can stand only once on a staff notification, so the owner digest of a day is never sent twice."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0032_owner_digest"
down_revision = "0031_cash_closes"
branch_labels = None
depends_on = None

TABLE, COLUMN, INDEX = "staff_notifications", "dedupe_key", "uq_staff_notifications_dedupe_key"


def _found() -> tuple[bool, bool, bool]:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return False, False, False
    return (True, COLUMN in {column["name"] for column in inspector.get_columns(TABLE)},
            INDEX in {index["name"] for index in inspector.get_indexes(TABLE)})


def upgrade() -> None:
    table, column, index = _found()
    if table and not column:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(80), nullable=True))
    if table and not index:
        op.create_index(INDEX, TABLE, [COLUMN], unique=True)


def downgrade() -> None:
    _table, column, index = _found()
    if index:
        op.drop_index(INDEX, table_name=TABLE)
    if column:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
