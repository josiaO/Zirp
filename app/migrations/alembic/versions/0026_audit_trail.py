"""The audit log records where a change came from, and edits to it become visible.

``audit_logs``: client_ip, machine, actor (the user name at the time) and the
seal columns seal_seq, prev_hash, row_hash (app/services/audit_chain.py).

Additive: nullable columns and one index. Downgrade drops them.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0026_audit_trail"
down_revision = "0025_session_confirmed_at"
branch_labels = None
depends_on = None

COLUMNS = (("client_ip", sa.String(64)), ("machine", sa.String(64)), ("actor", sa.String(80)),
           ("seal_seq", sa.BigInteger()), ("prev_hash", sa.String(80)), ("row_hash", sa.String(80)))
INDEX = "ix_audit_logs_seal_seq"


def _table() -> tuple[set[str], set[str]]:
    inspector = sa.inspect(op.get_bind())
    if "audit_logs" not in inspector.get_table_names():
        return set(), set()
    return ({c["name"] for c in inspector.get_columns("audit_logs")}, {i["name"] for i in inspector.get_indexes("audit_logs")})


def upgrade() -> None:
    columns, indexes = _table()
    if not columns:
        return
    for name, kind in COLUMNS:
        if name not in columns:
            op.add_column("audit_logs", sa.Column(name, kind, nullable=True))
    if INDEX not in indexes:
        op.create_index(INDEX, "audit_logs", ["seal_seq"], unique=True)


def downgrade() -> None:
    columns, indexes = _table()
    if INDEX in indexes:
        op.drop_index(INDEX, table_name="audit_logs")
    present = [name for name, _kind in COLUMNS if name in columns]
    if present:
        with op.batch_alter_table("audit_logs") as table:
            for name in present:
                table.drop_column(name)
