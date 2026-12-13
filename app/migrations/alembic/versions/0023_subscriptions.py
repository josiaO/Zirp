"""Subscription plans, applications, paid periods, payment links, staff notifications.

Additive. New tables ``subscription_plans`` and ``subscriptions``; new columns
``vehicle_groups.billing`` (existing groups become MANUAL, so they behave
exactly as before) and ``vehicle_groups.portal_token`` ('' = no link).

Downgrade drops the tables and columns (plans, subscription history and
payment links are lost; the payments themselves stay in the ledger).
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0023_subscriptions"
down_revision = "0022_kiosk_cash_devices"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    inspector = _inspector()
    tables = set(inspector.get_table_names())

    if "vehicle_groups" in tables:
        cols = {c["name"] for c in inspector.get_columns("vehicle_groups")}
        if "billing" not in cols:
            op.add_column("vehicle_groups", sa.Column("billing", sa.String(20), nullable=False, server_default="MANUAL"))
        if "portal_token" not in cols:
            op.add_column("vehicle_groups", sa.Column("portal_token", sa.String(64), nullable=False, server_default=""))
            op.create_index(
                "uq_vehicle_groups_portal_token", "vehicle_groups", ["portal_token"], unique=True,
                sqlite_where=sa.text("portal_token != ''"), postgresql_where=sa.text("portal_token != ''"),
            )

    if "subscription_plans" not in tables:
        op.create_table(
            "subscription_plans",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("site_id", sa.Integer(), sa.ForeignKey("sites.id"), nullable=False, server_default="1"),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("access_plan_id", sa.Integer(), sa.ForeignKey("access_plans.id"), nullable=True),
            sa.Column("unit", sa.String(10), nullable=False, server_default="MONTH"),
            sa.Column("price_per_unit", sa.Numeric(14, 2), nullable=False),
            sa.Column("currency", sa.String(8), nullable=False, server_default="TZS"),
            sa.Column("min_units", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("max_units", sa.Integer(), nullable=False, server_default="12"),
            sa.Column("length_discounts", sa.JSON(), nullable=True),
            sa.Column("car_discounts", sa.JSON(), nullable=True),
            sa.Column("online", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint("price_per_unit > 0", name="ck_subscription_plans_price_positive"),
            sa.CheckConstraint("min_units >= 1 AND max_units >= min_units", name="ck_subscription_plans_units"),
        )
        op.create_index("ix_subscription_plans_site_id", "subscription_plans", ["site_id"])

    if "subscriptions" not in tables:
        op.create_table(
            "subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("group_id", sa.Integer(), sa.ForeignKey("vehicle_groups.id"), nullable=False),
            sa.Column("plan_id", sa.Integer(), sa.ForeignKey("subscription_plans.id"), nullable=False),
            sa.Column("plan_name", sa.String(80), nullable=False, server_default=""),
            sa.Column("unit", sa.String(10), nullable=False),
            sa.Column("units", sa.Integer(), nullable=False),
            sa.Column("cars", sa.Integer(), nullable=False),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("currency", sa.String(8), nullable=False, server_default="TZS"),
            sa.Column("quote", sa.JSON(), nullable=True),
            sa.Column("state", sa.String(12), nullable=False, server_default="PENDING"),
            sa.Column("source", sa.String(12), nullable=False, server_default="ONLINE"),
            sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("intent_id", sa.Integer(), sa.ForeignKey("payment_intents.id"), nullable=True),
            sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("payment_transactions.id"), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint("units >= 1 AND cars >= 1", name="ck_subscriptions_positive"),
        )
        op.create_index(
            "uq_subscriptions_intent", "subscriptions", ["intent_id"], unique=True,
            sqlite_where=sa.text("intent_id IS NOT NULL"), postgresql_where=sa.text("intent_id IS NOT NULL"),
        )
        op.create_index("ix_subscriptions_group_state_end", "subscriptions", ["group_id", "state", "ends_at"])
        for column in ("site_id", "group_id", "plan_id", "state"):
            op.create_index(f"ix_subscriptions_{column}", "subscriptions", [column])

    if "vehicle_groups" in tables and "approved_plan_id" not in {c["name"] for c in _inspector().get_columns("vehicle_groups")}:
        op.add_column("vehicle_groups", sa.Column("approved_plan_id", sa.Integer(), nullable=True))
        if op.get_bind().dialect.name == "postgresql":
            op.create_foreign_key("fk_vehicle_groups_approved_plan_id", "vehicle_groups", "subscription_plans",
                                  ["approved_plan_id"], ["id"])

    if "subscription_applications" not in tables:
        op.create_table(
            "subscription_applications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("reference", sa.String(16), nullable=False),
            sa.Column("status_token", sa.String(64), nullable=False),
            sa.Column("status", sa.String(12), nullable=False, server_default="SUBMITTED"),
            sa.Column("applicant_name", sa.String(160), nullable=False),
            sa.Column("phone", sa.String(20), nullable=False),
            sa.Column("email", sa.String(160), nullable=False, server_default=""),
            sa.Column("applicant_type", sa.String(12), nullable=False, server_default="PERSONAL"),
            sa.Column("company_name", sa.String(160), nullable=False, server_default=""),
            sa.Column("has_business_inside", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("business_name", sa.String(160), nullable=False, server_default=""),
            sa.Column("business_location", sa.String(80), nullable=False, server_default=""),
            sa.Column("requested_plan_id", sa.Integer(), sa.ForeignKey("subscription_plans.id"), nullable=True),
            sa.Column("plates", sa.JSON(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("review_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("group_id", sa.Integer(), sa.ForeignKey("vehicle_groups.id"), nullable=True),
            sa.Column("approved_plan_id", sa.Integer(), sa.ForeignKey("subscription_plans.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("reference", name="uq_subscription_applications_reference"),
            sa.UniqueConstraint("status_token", name="uq_subscription_applications_status_token"),
        )
        op.create_index("ix_subscription_applications_status_created", "subscription_applications", ["status", "created_at"])
        for column in ("site_id", "status", "requested_plan_id", "group_id", "created_at"):
            op.create_index(f"ix_subscription_applications_{column}", "subscription_applications", [column])

    if "staff_notifications" not in tables:
        op.create_table(
            "staff_notifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("kind", sa.String(40), nullable=False),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("ref_type", sa.String(40), nullable=False, server_default=""),
            sa.Column("ref_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
        for column in ("site_id", "kind", "created_at", "read_at"):
            op.create_index(f"ix_staff_notifications_{column}", "staff_notifications", [column])

    if "notification_deliveries" not in tables:
        op.create_table(
            "notification_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("notification_id", sa.Integer(), sa.ForeignKey("staff_notifications.id"), nullable=False),
            sa.Column("channel", sa.String(20), nullable=False),
            sa.Column("recipient", sa.String(300), nullable=False),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("notification_id", "channel", "recipient", name="uq_notification_delivery_target"),
        )
        op.create_index("ix_notification_deliveries_due", "notification_deliveries", ["status", "next_attempt_at"])
        for column in ("notification_id", "status"):
            op.create_index(f"ix_notification_deliveries_{column}", "notification_deliveries", [column])


def downgrade() -> None:
    inspector = _inspector()
    tables = set(inspector.get_table_names())
    for table in ("notification_deliveries", "staff_notifications", "subscription_applications", "subscriptions"):
        if table in tables:
            op.drop_table(table)
    if "vehicle_groups" in tables:
        cols = {c["name"] for c in inspector.get_columns("vehicle_groups")}
        indexes = {i["name"] for i in inspector.get_indexes("vehicle_groups") if i.get("name")}
        if "uq_vehicle_groups_portal_token" in indexes:
            op.drop_index("uq_vehicle_groups_portal_token", table_name="vehicle_groups")
        for name in ("approved_plan_id", "portal_token", "billing"):
            if name in cols:
                with op.batch_alter_table("vehicle_groups") as batch:
                    batch.drop_column(name)
    if "subscription_plans" in set(_inspector().get_table_names()):
        op.drop_table("subscription_plans")
