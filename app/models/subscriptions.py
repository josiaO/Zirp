"""SQLAlchemy models: subscription plans and paid subscription periods.

Rules and pricing: app/domain/subscriptions.py. Money: the same payment
intents and immutable ledger rows as visits (session_id is NULL for a
subscription payment); ``uq_subscriptions_intent`` makes the fulfilment of one
verified payment happen at most once.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, false, text, true
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db import Base
from app.domain.site import DEFAULT_SITE_ID

from .base import AwareDateTime, utcnow


class SubscriptionPlan(Base):
    """What a customer can buy: e.g. "VVIP", 150,000 TZS per car per month, 12+ months 15 % off."""

    __tablename__ = "subscription_plans"
    __table_args__ = (
        CheckConstraint("price_per_unit > 0", name="ck_subscription_plans_price_positive"),
        CheckConstraint("min_units >= 1 AND max_units >= min_units", name="ck_subscription_plans_units"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(
        ForeignKey("sites.id"), nullable=False, default=DEFAULT_SITE_ID, server_default=str(DEFAULT_SITE_ID), index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The access level a paid subscription grants at the gate (VIP, MONTHLY, ...).
    access_plan_id: Mapped[int | None] = mapped_column(ForeignKey("access_plans.id"), nullable=True)
    unit: Mapped[str] = mapped_column(String(10), nullable=False, default="MONTH", server_default="MONTH")
    price_per_unit: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="TZS", server_default="TZS")
    min_units: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    max_units: Mapped[int] = mapped_column(Integer, nullable=False, default=12, server_default="12")
    length_discounts: Mapped[list] = mapped_column(JSON, default=list)   # [{"min": 3, "percent": 5}, ...]
    car_discounts: Mapped[list] = mapped_column(JSON, default=list)      # [{"min": 2, "percent": 10}, ...]
    online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)


class Subscription(Base):
    """One bought (or being bought) period for an account (vehicle group)."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        Index("uq_subscriptions_intent", "intent_id", unique=True,
              sqlite_where=text("intent_id IS NOT NULL"), postgresql_where=text("intent_id IS NOT NULL")),
        Index("ix_subscriptions_group_state_end", "group_id", "state", "ends_at"),
        CheckConstraint("units >= 1 AND cars >= 1", name="ck_subscriptions_positive"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_SITE_ID, server_default=str(DEFAULT_SITE_ID), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("vehicle_groups.id"), nullable=False, index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("subscription_plans.id"), nullable=False, index=True)
    plan_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    unit: Mapped[str] = mapped_column(String(10), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    cars: Mapped[int] = mapped_column(Integer, nullable=False)          # cars allowed inside at the same time
    amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="TZS", server_default="TZS")
    quote: Mapped[dict] = mapped_column(JSON, default=dict)             # price breakdown shown to the customer
    state: Mapped[str] = mapped_column(String(12), nullable=False, default="PENDING", server_default="PENDING", index=True)
    source: Mapped[str] = mapped_column(String(12), nullable=False, default="ONLINE", server_default="ONLINE")
    starts_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    intent_id: Mapped[int | None] = mapped_column(ForeignKey("payment_intents.id"), nullable=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("payment_transactions.id"), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
    activated_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)


class SubscriptionApplication(Base):
    """A request for VIP / VVIP / Season access, reviewed by the mall before anyone can subscribe.

    Owning a business inside is asked but never required: the mall decides.
    """

    __tablename__ = "subscription_applications"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_subscription_applications_reference"),
        UniqueConstraint("status_token", name="uq_subscription_applications_status_token"),
        Index("ix_subscription_applications_status_created", "status", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_SITE_ID, server_default=str(DEFAULT_SITE_ID), index=True)
    reference: Mapped[str] = mapped_column(String(16), nullable=False)          # shown to the applicant, e.g. AP-7K3Q9M
    status_token: Mapped[str] = mapped_column(String(64), nullable=False)       # secret: portal /a/<token>
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="SUBMITTED", server_default="SUBMITTED", index=True)
    applicant_name: Mapped[str] = mapped_column(String(160), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    email: Mapped[str] = mapped_column(String(160), default="", server_default="")
    applicant_type: Mapped[str] = mapped_column(String(12), nullable=False, default="PERSONAL", server_default="PERSONAL")
    company_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    has_business_inside: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    business_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    business_location: Mapped[str] = mapped_column(String(80), default="", server_default="")   # shop / unit / floor
    requested_plan_id: Mapped[int | None] = mapped_column(ForeignKey("subscription_plans.id"), nullable=True, index=True)
    plates: Mapped[list] = mapped_column(JSON, default=list)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("vehicle_groups.id"), nullable=True, index=True)
    approved_plan_id: Mapped[int | None] = mapped_column(ForeignKey("subscription_plans.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow, index=True)


class StaffNotification(Base):
    """Something the mall should know (new application, plan changed, ...). Shown to staff and sent to alert recipients."""

    __tablename__ = "staff_notifications"
    __table_args__ = (Index("uq_staff_notifications_dedupe_key", "dedupe_key", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_SITE_ID, server_default=str(DEFAULT_SITE_ID), index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    ref_type: Mapped[str] = mapped_column(String(40), default="", server_default="")
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow, index=True)
    read_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True, index=True)
    read_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(80), nullable=True)      # one row for each key; empty: no limit


class NotificationDelivery(Base):
    """One SMS / email / webhook for a staff notification or an applicant message; retried with backoff."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint("notification_id", "channel", "recipient", name="uq_notification_delivery_target"),
        Index("ix_notification_deliveries_due", "status", "next_attempt_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("staff_notifications.id"), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    recipient: Mapped[str] = mapped_column(String(300), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")      # the message for this recipient
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING", server_default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="", server_default="")
    sent_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
