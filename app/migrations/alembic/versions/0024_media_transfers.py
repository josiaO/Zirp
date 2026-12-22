"""Capture photos taken on an Edge Node reach the Site Server.

``media_transfers``: a short-lived hand-off queue. An Edge Node copies each
finished capture photo into it; the Site Server writes the photo to its own
photo folder and deletes the row. See app/services/media_transfer.py.

Additive: one new table. Downgrade drops it.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0024_media_transfers"
down_revision = "0023_subscriptions"
branch_labels = None
depends_on = None


def _exists() -> bool:
    return "media_transfers" in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        "media_transfers",
        sa.Column("ref", sa.String(200), primary_key=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("node_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table("media_transfers")
