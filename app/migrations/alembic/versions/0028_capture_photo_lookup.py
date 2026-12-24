"""Find the lane record of a photo without reading every record.

The photo clean-up asks for a few hundred files at a time whether a capture
still points at them (app/services/captures). Indexes only; no data changes.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0028_capture_photo_lookup"
down_revision = "0027_sign_in_strength"
branch_labels = None
depends_on = None

TABLE = "vehicle_captures"
INDEXES = (("ix_vehicle_captures_snapshot_path", "snapshot_path"), ("ix_vehicle_captures_crop_path", "crop_path"))


def _present() -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {index["name"] for index in inspector.get_indexes(TABLE)}


def upgrade() -> None:
    present = _present()
    if present is None:
        return
    for name, column in INDEXES:
        if name not in present:
            op.create_index(name, TABLE, [column])


def downgrade() -> None:
    present = _present() or set()
    for name, _column in INDEXES:
        if name in present:
            op.drop_index(name, table_name=TABLE)
