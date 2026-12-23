"""Forced password change and the second factor (app/services/second_factor.py).

``users.must_change_password``, and two small tables: who has two-step sign-in
on, and the hashes of the unused recovery codes.

Additive. Downgrade drops them, which turns two-step sign-in off for everyone.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0027_sign_in_strength"
down_revision = "0026_audit_trail"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _user_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}


def upgrade() -> None:
    tables = _tables()
    if "users" not in tables:
        return                # a very old database: the tables are created whole
    if "must_change_password" not in _user_columns():
        op.add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()))
    if "user_second_factors" not in tables:
        op.create_table(
            "user_second_factors",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
            sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_step", sa.BigInteger(), nullable=False, server_default="0"),
        )
    if "user_recovery_codes" not in tables:
        op.create_table(
            "user_recovery_codes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("code_hash", sa.String(64), nullable=False),
        )
        op.create_index("ix_user_recovery_codes_user_id", "user_recovery_codes", ["user_id"])


def downgrade() -> None:
    tables = _tables()
    for name in ("user_recovery_codes", "user_second_factors"):
        if name in tables:
            op.drop_table(name)
    if "users" in tables and "must_change_password" in _user_columns():
        with op.batch_alter_table("users") as table:
            table.drop_column("must_change_password")
