"""Season / VIP / VVIP subscriptions: applications, plans, pricing, payment, access.

Flow
1. Anyone applies on the portal (/apply): plan wanted, cars, reason, whether
   they own a business inside (asked, never required). The mall is notified.
2. Staff approve (an account = vehicle group with billing SUBSCRIPTION, the
   cars registered, a private payment link) or decline. The applicant is told
   by SMS when SMS is configured, and on their status page.
3. The customer pays on their private link (portal /m/<token>): any plan the
   site sells online, any length within the plan's limits, and how many of
   their cars may be inside at once. The server prices it, ClickPesa collects,
   the verified payment is written to the ledger once and the subscription is
   activated once. Choosing a plan other than the approved one is allowed and
   the mall is notified.
4. At the gate (app/services/access.py, vehicle_groups.py) a SUBSCRIPTION
   account's cars get the plan's access level only while a paid period covers
   now, and only as many at once as were paid for.
"""

from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.plate import normalize_plate
from app.domain import subscriptions as sd
from app.domain.site import DEFAULT_SITE_ID
from app.models import (
    AccessPlan,
    PaymentIntent,
    PaymentTransaction,
    RegisteredVehicle,
    Subscription,
    SubscriptionApplication,
    SubscriptionPlan,
    User,
    VehicleGroup,
    as_utc,
    utcnow,
)
from app.services import staff_notifications as notes

log = logging.getLogger("smartpark")

APP_SUBMITTED = "SUBMITTED"
APP_APPROVED = "APPROVED"
APP_DECLINED = "DECLINED"
APP_STATES = (APP_SUBMITTED, APP_APPROVED, APP_DECLINED)
PERSONAL = "PERSONAL"
COMPANY = "COMPANY"
MAX_PLATES = 20
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


class SubscriptionError(ValueError):
    """A request that cannot be honoured (shown to the user as is)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_token() -> str:
    return secrets.token_urlsafe(24)


def valid_token(token: str) -> bool:
    return bool(_TOKEN_RE.match(token or ""))


# ------------------------------------------------------------------ plans

def plan_terms(plan: SubscriptionPlan) -> sd.PlanTerms:
    return sd.PlanTerms(
        unit=plan.unit,
        price_per_unit=Decimal(str(plan.price_per_unit)),
        currency=(plan.currency or "TZS").upper(),
        min_units=int(plan.min_units),
        max_units=int(plan.max_units),
        length_tiers=sd.parse_tiers(plan.length_discounts or [], what="length"),
        car_tiers=sd.parse_tiers(plan.car_discounts or [], what="cars"),
    )


def plan_dict(db: Session, plan: SubscriptionPlan, *, public: bool = False) -> dict[str, Any]:
    terms = plan_terms(plan)
    access = db.get(AccessPlan, plan.access_plan_id) if plan.access_plan_id else None
    out = {
        "id": plan.id,
        "name": plan.name,
        "description": plan.description or "",
        "unit": plan.unit,
        "unit_label": sd.unit_label(plan.unit, 1),
        "unit_label_plural": sd.unit_label(plan.unit, 2),
        "price_per_unit": sd._num(terms.price_per_unit),
        "currency": terms.currency,
        "min_units": terms.min_units,
        "max_units": terms.max_units,
        "length_discounts": sd.tiers_json(terms.length_tiers),
        "car_discounts": sd.tiers_json(terms.car_tiers),
        "online": bool(plan.online),
    }
    if not public:
        out.update({
            "access_plan_id": plan.access_plan_id,
            "access_kind": access.kind if access else "",
            "access_plan_name": access.name if access else "",
            "enabled": bool(plan.enabled),
            "sort_order": int(plan.sort_order or 0),
            "length_discounts_text": sd.tiers_text(terms.length_tiers),
            "car_discounts_text": sd.tiers_text(terms.car_tiers),
        })
    return out


def list_plans(db: Session, *, public: bool = False, include_desk_only: bool = False) -> list[SubscriptionPlan]:
    """``public``: enabled plans payable online. ``include_desk_only`` adds enabled
    plans paid at the office: people can still apply for those."""
    stmt = select(SubscriptionPlan).order_by(SubscriptionPlan.sort_order, SubscriptionPlan.id)
    if public:
        stmt = stmt.where(SubscriptionPlan.enabled.is_(True))
        if not include_desk_only:
            stmt = stmt.where(SubscriptionPlan.online.is_(True))
    return list(db.scalars(stmt).all())


def save_plan(db: Session, data: dict[str, Any], *, plan: SubscriptionPlan | None = None) -> SubscriptionPlan:
    """Create or update a plan from staff input; validates everything. Caller commits."""
    row = plan or SubscriptionPlan(site_id=DEFAULT_SITE_ID)

    def pick(key, default=None):
        return data[key] if key in data else (getattr(row, key) if plan is not None else default)

    name = str(pick("name", "") or "").strip()
    if not name:
        raise SubscriptionError("Give the plan a name, e.g. VIP, VVIP or Season")
    length = sd.parse_tiers(pick("length_discounts", []), what="length")
    cars = sd.parse_tiers(pick("car_discounts", []), what="cars")
    terms = sd.validate_terms(sd.PlanTerms(
        unit=str(pick("unit", sd.MONTH) or sd.MONTH).upper(),
        price_per_unit=sd._dec(pick("price_per_unit", 0) or 0),
        currency=str(pick("currency", "TZS") or "TZS").upper()[:8],
        min_units=int(pick("min_units", 1) or 1),
        max_units=int(pick("max_units", 12) or 12),
        length_tiers=length,
        car_tiers=cars,
    ))
    access_plan_id = pick("access_plan_id", None)
    if access_plan_id and db.get(AccessPlan, int(access_plan_id)) is None:
        raise SubscriptionError("That access level does not exist")
    row.name = name[:80]
    row.description = str(pick("description", "") or "")
    row.access_plan_id = int(access_plan_id) if access_plan_id else None
    row.unit = terms.unit
    row.price_per_unit = float(terms.price_per_unit)
    row.currency = terms.currency
    row.min_units = terms.min_units
    row.max_units = terms.max_units
    row.length_discounts = sd.tiers_json(length)
    row.car_discounts = sd.tiers_json(cars)
    row.online = bool(pick("online", True))
    row.enabled = bool(pick("enabled", True))
    row.sort_order = int(pick("sort_order", 0) or 0)
    row.updated_at = utcnow()
    if plan is None:
        db.add(row)
    return row


# ------------------------------------------------------------------ accounts and coverage

def member_vehicles(db: Session, group: VehicleGroup) -> list[RegisteredVehicle]:
    return list(db.scalars(
        select(RegisteredVehicle).where(RegisteredVehicle.group_id == group.id).order_by(RegisteredVehicle.plate)
    ).all())


def active_subscription(db: Session, group_id: int, *, at: datetime | None = None) -> Subscription | None:
    """The paid period covering ``at`` (latest-ending first when periods overlap)."""
    at = as_utc(at) or _now()
    return db.scalar(
        select(Subscription)
        .where(Subscription.group_id == int(group_id), Subscription.state == sd.ACTIVE,
               Subscription.starts_at <= at, Subscription.ends_at > at)
        .order_by(Subscription.ends_at.desc())
        .limit(1)
    )


def covered_until(db: Session, group_id: int) -> datetime | None:
    value = db.scalar(
        select(func.max(Subscription.ends_at))
        .where(Subscription.group_id == int(group_id), Subscription.state == sd.ACTIVE)
    )
    return as_utc(value)


def paid_seats(db: Session, group: VehicleGroup, *, at: datetime | None = None) -> int:
    """Cars of a SUBSCRIPTION account allowed inside at once right now (0 = none paid)."""
    sub = active_subscription(db, group.id, at=at)
    return int(sub.cars) if sub is not None else 0


def subscription_dict(row: Subscription) -> dict[str, Any]:
    return {
        "id": row.id,
        "group_id": row.group_id,
        "plan_id": row.plan_id,
        "plan_name": row.plan_name,
        "unit": row.unit,
        "units": row.units,
        "cars": row.cars,
        "amount": float(row.amount or 0),
        "currency": row.currency,
        "state": row.state,
        "source": row.source,
        "starts_at": as_utc(row.starts_at).isoformat() if row.starts_at else None,
        "ends_at": as_utc(row.ends_at).isoformat() if row.ends_at else None,
        "quote": row.quote or {},
        "created_at": as_utc(row.created_at).isoformat() if row.created_at else None,
    }


def group_by_token(db: Session, token: str) -> VehicleGroup | None:
    if not valid_token(token):
        return None
    return db.scalar(select(VehicleGroup).where(VehicleGroup.portal_token == token))


def ensure_portal_token(db: Session, group: VehicleGroup, *, regenerate: bool = False) -> str:
    if regenerate or not group.portal_token:
        group.portal_token = _new_token()
        group.updated_at = utcnow()
    return group.portal_token


def account_summary(db: Session, group: VehicleGroup) -> dict[str, Any]:
    from app.services.vehicle_groups import group_display

    now = _now()
    active = active_subscription(db, group.id, at=now)
    until = covered_until(db, group.id)
    upcoming = list(db.scalars(
        select(Subscription).where(Subscription.group_id == group.id, Subscription.state == sd.ACTIVE,
                                   Subscription.starts_at > now).order_by(Subscription.starts_at)
    ).all())
    approved = db.get(SubscriptionPlan, group.approved_plan_id) if group.approved_plan_id else None
    return {
        "billing": group.billing,
        "display_name": group_display(group),
        "active": subscription_dict(active) if active else None,
        "upcoming": [subscription_dict(s) for s in upcoming],
        "paid_until": until.isoformat() if until else None,
        "paid_seats": int(active.cars) if active else 0,
        "approved_plan_id": group.approved_plan_id,
        "approved_plan_name": approved.name if approved else "",
        "has_link": bool(group.portal_token),
    }


# ------------------------------------------------------------------ pricing and purchase

def quote_for(db: Session, group: VehicleGroup, plan_id: int, units: int, cars: int, *, online: bool) -> tuple[SubscriptionPlan, sd.Quote]:
    plan = db.get(SubscriptionPlan, int(plan_id))
    if plan is None or not plan.enabled or (online and not plan.online):
        raise SubscriptionError("That plan is not available")
    members = len(member_vehicles(db, group))
    if members == 0:
        raise SubscriptionError("No cars are registered on this account yet. Ask the parking office.")
    if int(cars) > members:
        raise SubscriptionError(f"This account has {members} car{'s' if members != 1 else ''}; you cannot pay for more")
    try:
        return plan, sd.quote(plan_terms(plan), units=int(units), cars=int(cars))
    except sd.PricingError as exc:
        raise SubscriptionError(str(exc)) from exc


def _require_subscription_account(group: VehicleGroup | None) -> VehicleGroup:
    if group is None:
        raise LookupError("This payment link is not valid. Ask the parking office for a new one.")
    if not group.enabled:
        raise SubscriptionError("This account is suspended. Please contact the parking office.")
    if group.billing != sd.BILLING_SUBSCRIPTION:
        raise SubscriptionError("This account is not set up for online subscriptions. Please contact the parking office.")
    return group


def create_pending(db: Session, group: VehicleGroup, plan: SubscriptionPlan, quote: sd.Quote, *,
                   source: str, user: User | None = None, note: str = "") -> Subscription:
    row = Subscription(
        site_id=group.site_id or DEFAULT_SITE_ID, group_id=group.id, plan_id=plan.id, plan_name=plan.name,
        unit=quote.unit, units=quote.units, cars=quote.cars, amount=float(quote.total), currency=quote.currency,
        quote=quote.as_dict(), state=sd.PENDING, source=source, created_by=user.id if user else None, note=note,
    )
    db.add(row)
    db.flush()
    return row


def _activate(db: Session, sub: Subscription, *, transaction: PaymentTransaction | None) -> Subscription:
    """PENDING -> ACTIVE. The period starts when the current paid period ends (renewals stack)."""
    if sub.state == sd.ACTIVE:
        return sub
    now = _now()
    start = sd.next_start(now, covered_until(db, sub.group_id))
    sub.starts_at = start
    sub.ends_at = sd.add_units(start, sub.unit, int(sub.units))
    sub.state = sd.ACTIVE
    sub.activated_at = now
    if transaction is not None:
        sub.transaction_id = transaction.id
    group = db.get(VehicleGroup, sub.group_id)
    if group is not None and group.approved_plan_id and sub.plan_id != group.approved_plan_id:
        approved = db.get(SubscriptionPlan, group.approved_plan_id)
        notes.notify(
            db, kind=notes.PLAN_CHANGED, ref_type="vehicle_group", ref_id=group.id,
            title=f"{group.name} paid for {sub.plan_name} instead of {approved.name if approved else 'the approved plan'}",
            body=(f"{sub.cars} car(s) x {sub.units} {sd.unit_label(sub.unit, sub.units)}, {sub.currency} "
                  f"{sd._num(Decimal(str(sub.amount))):,}. Paid until {as_utc(sub.ends_at):%d %b %Y}. "
                  "Review the account if this plan needs approval."),
        )
    return sub


def _record_ledger(db: Session, sub: Subscription, *, amount: Decimal, method: str, provider_id: str,
                   idempotency_key: str, provider_transaction_id: str, intent: PaymentIntent | None,
                   operator_id: int | None, extra: dict, test: bool = False) -> tuple[PaymentTransaction, bool]:
    """Immutable SUCCEEDED ledger row for a subscription (no parking visit). Returns (row, duplicate)."""
    existing = db.scalar(select(PaymentTransaction).where(
        (PaymentTransaction.idempotency_key == idempotency_key)
        | (PaymentTransaction.provider_transaction_id == provider_transaction_id)))
    if existing is not None:
        return existing, True
    if intent is None:
        intent = PaymentIntent(session_id=None, provider_id=provider_id, method=method, amount=float(amount),
                               currency=sub.currency, status="SUCCEEDED", idempotency_key=f"intent:{idempotency_key}",
                               operator_id=operator_id,
                               extra={"kind": "SUBSCRIPTION", "subscription_id": sub.id, "source": "desk"})
        db.add(intent)
    else:
        intent.status = "SUCCEEDED"
    db.flush()
    txn = PaymentTransaction(
        intent_id=intent.id, session_id=None, provider_id=provider_id, method=method, amount=float(amount),
        currency=sub.currency, status="SUCCEEDED", provider_transaction_id=provider_transaction_id,
        idempotency_key=idempotency_key, operator_id=operator_id, confirmed_at=utcnow(), is_test=test,
        extra={"kind": "SUBSCRIPTION", "subscription_id": sub.id, "group_id": sub.group_id, **extra},
    )
    db.add(txn)
    db.flush()
    return txn, False


def fulfil_verified_payment(db: Session, intent: PaymentIntent, *, amount: Decimal, provider_txn: str,
                            extra: dict, test: bool = False) -> dict[str, Any]:
    """Called by mobile_payments.settle_intent after the provider confirmed the money. Idempotent."""
    sub_id = int((intent.extra or {}).get("subscription_id") or 0)
    sub = db.get(Subscription, sub_id) if sub_id else None
    if sub is None:
        raise LookupError("subscription not found")
    try:
        txn, duplicate = _record_ledger(
            db, sub, amount=amount, method=intent.method, provider_id=intent.provider_id,
            idempotency_key=f"mobile:{intent.idempotency_key}", provider_transaction_id=f"{intent.provider_id}:{provider_txn}",
            intent=intent, operator_id=None, extra=extra, test=test,
        )
    except IntegrityError:
        db.rollback()
        txn = db.scalar(select(PaymentTransaction).where(PaymentTransaction.idempotency_key == f"mobile:{intent.idempotency_key}"))
        if txn is None:
            raise
        sub = db.get(Subscription, sub_id)
        duplicate = True
    if sub.state != sd.ACTIVE:
        if sub.state != sd.PENDING:
            # Money arrived for a period marked failed/expired locally: still honour it.
            sub.note = (sub.note + "\n" if sub.note else "") + f"paid late after {sub.state}"
            sub.state = sd.PENDING
        _activate(db, sub, transaction=txn)
        group = db.get(VehicleGroup, sub.group_id)
        notes.notify(
            db, kind=notes.SUBSCRIPTION_PAID, ref_type="subscription", ref_id=sub.id, to_staff=False,
            title=f"{group.name if group else 'Account'} paid {sub.currency} {sd._num(Decimal(str(sub.amount))):,} online",
            body=f"{sub.plan_name}: {sub.cars} car(s), {sub.units} {sd.unit_label(sub.unit, sub.units)}.",
        )
    db.commit()
    return {"subscription": subscription_dict(sub), "transaction_id": txn.id, "duplicate": duplicate}


def mark_payment_failed(db: Session, intent: PaymentIntent) -> None:
    sub_id = int((intent.extra or {}).get("subscription_id") or 0)
    sub = db.get(Subscription, sub_id) if sub_id else None
    if sub is not None and sub.state == sd.PENDING:
        sub.state = sd.FAILED


async def start_online_payment(db: Session, token: str, *, plan_id: int, units: int, cars: int, phone: str) -> dict[str, Any]:
    from app.services import mobile_payments

    group = _require_subscription_account(group_by_token(db, token))
    if not mobile_payments.is_external_provider(mobile_payments.active_mobile_provider_id()):
        raise SubscriptionError("Online payment is not available on this site right now. Please pay at the parking office.")
    plan, quote = quote_for(db, group, plan_id, units, cars, online=True)
    pending = db.scalar(
        select(Subscription).where(Subscription.group_id == group.id, Subscription.state == sd.PENDING,
                                   Subscription.plan_id == plan.id, Subscription.units == quote.units,
                                   Subscription.cars == quote.cars, Subscription.source == "ONLINE")
        .order_by(Subscription.id.desc()).limit(1)
    )
    if pending is None or Decimal(str(pending.amount)) != quote.total:
        pending = create_pending(db, group, plan, quote, source="ONLINE")
        db.commit()
    return await mobile_payments.start_subscription_payment(db, pending, phone=phone)


def record_desk_payment(db: Session, group: VehicleGroup, *, plan_id: int, units: int, cars: int, user: User,
                        method: str = "CASH", reference: str = "", amount: Any = None, note: str = "") -> dict[str, Any]:
    """Staff took the money at the office (cash, bank, cheque) or gives a complimentary period."""
    if group.billing != sd.BILLING_SUBSCRIPTION:
        raise SubscriptionError("Switch this account to 'access paid by subscription' first")
    plan, quote = quote_for(db, group, plan_id, units, cars, online=False)
    charged = quote.total if amount in (None, "") else sd._dec(amount)
    if charged < 0:
        raise SubscriptionError("Amount cannot be negative")
    if charged != quote.total and len((note or "").strip()) < 3:
        raise SubscriptionError("Give a reason when the amount differs from the price")
    sub = create_pending(db, group, plan, quote, source="DESK", user=user, note=note)
    sub.amount = float(charged)
    method = (method or "CASH").upper()[:20]
    key = f"desk-sub:{sub.id}"
    txn = None
    if charged > 0:
        txn, _ = _record_ledger(
            db, sub, amount=charged, method=f"DESK_{method}", provider_id="desk",
            idempotency_key=key, provider_transaction_id=f"desk:{sub.id}:{reference or secrets.token_hex(6)}",
            intent=None, operator_id=user.id, extra={"reference": reference, "note": note, "price": sd._num(quote.total)},
        )
    _activate(db, sub, transaction=txn)
    db.commit()
    return {"subscription": subscription_dict(sub), "quote": quote.as_dict()}


# ------------------------------------------------------------------ applications

def application_dict(db: Session, row: SubscriptionApplication, *, public: bool = False) -> dict[str, Any]:
    plan = db.get(SubscriptionPlan, row.requested_plan_id) if row.requested_plan_id else None
    approved = db.get(SubscriptionPlan, row.approved_plan_id) if row.approved_plan_id else None
    out = {
        "reference": row.reference,
        "status": row.status,
        "applicant_name": row.applicant_name,
        "requested_plan": plan.name if plan else "",
        "approved_plan": approved.name if approved else "",
        "created_at": as_utc(row.created_at).isoformat() if row.created_at else None,
        "reviewed_at": as_utc(row.reviewed_at).isoformat() if row.reviewed_at else None,
        "review_note": row.review_note or "",
    }
    group = db.get(VehicleGroup, row.group_id) if row.group_id else None
    out["payment_link_token"] = group.portal_token if (row.status == APP_APPROVED and group and group.portal_token) else ""
    if public:
        return out
    out.update({
        "id": row.id,
        "phone": row.phone,
        "email": row.email,
        "applicant_type": row.applicant_type,
        "company_name": row.company_name,
        "has_business_inside": bool(row.has_business_inside),
        "business_name": row.business_name,
        "business_location": row.business_location,
        "requested_plan_id": row.requested_plan_id,
        "approved_plan_id": row.approved_plan_id,
        "plates": list(row.plates or []),
        "reason": row.reason,
        "group_id": row.group_id,
    })
    return out


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def submit_application(db: Session, data: dict[str, Any]) -> SubscriptionApplication:
    """Public. Validates and stores an application; notifies the mall. Caller commits."""
    from app.infrastructure.payments.common import normalize_msisdn

    if _clean(data.get("website"), 10):   # honeypot field: people never fill it
        raise SubscriptionError("Application not accepted")
    name = _clean(data.get("applicant_name"), 160)
    if len(name) < 3:
        raise SubscriptionError("Enter your full name")
    try:
        phone = normalize_msisdn(str(data.get("phone") or ""))
    except Exception as exc:  # noqa: BLE001 - any parse failure is the same user error
        raise SubscriptionError("Enter a valid mobile number, e.g. 0712 345 678") from exc
    applicant_type = str(data.get("applicant_type") or PERSONAL).upper()
    if applicant_type not in (PERSONAL, COMPANY):
        raise SubscriptionError("Choose personal or company")
    company = _clean(data.get("company_name"), 160)
    if applicant_type == COMPANY and len(company) < 2:
        raise SubscriptionError("Enter the company name")
    has_business = bool(data.get("has_business_inside"))
    business = _clean(data.get("business_name"), 160)
    if has_business and len(business) < 2:
        raise SubscriptionError("Enter the name of your business inside")
    # The plan is optional: people can apply before the office has set plans
    # up, or say "not sure", and the office picks the plan when approving.
    plan_id = data.get("requested_plan_id")
    plan = db.get(SubscriptionPlan, int(plan_id)) if plan_id else None
    if plan_id and (plan is None or not plan.enabled):
        raise SubscriptionError("That plan is no longer offered; choose another one")
    plates: list[str] = []
    for raw in data.get("plates") or []:
        plate = normalize_plate(str(raw))
        if plate and plate not in plates:
            plates.append(plate)
    if not plates:
        raise SubscriptionError("Add at least one car number plate")
    if len(plates) > MAX_PLATES:
        raise SubscriptionError(f"At most {MAX_PLATES} cars per application; the office can add more")
    reason = str(data.get("reason") or "").strip()[:2000]
    if len(reason) < 10:
        raise SubscriptionError("Tell us briefly why you are applying (at least 10 characters)")
    email = _clean(data.get("email"), 160)
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise SubscriptionError("Enter a valid email address or leave it empty")
    row = SubscriptionApplication(
        reference=f"AP-{secrets.token_hex(3).upper()}", status_token=_new_token(), status=APP_SUBMITTED,
        applicant_name=name, phone=phone, email=email, applicant_type=applicant_type, company_name=company,
        has_business_inside=has_business, business_name=business if has_business else "",
        business_location=_clean(data.get("business_location"), 80) if has_business else "",
        requested_plan_id=plan.id if plan else None, plates=plates, reason=reason,
    )
    db.add(row)
    db.flush()
    who = company if applicant_type == COMPANY else name
    inside = f"business inside: {business}" if has_business else "no business inside"
    notes.notify(
        db, kind=notes.NEW_APPLICATION, ref_type="subscription_application", ref_id=row.id,
        title=f"New {plan.name if plan else 'parking'} application {row.reference} from {who}",
        body=f"{len(plates)} car(s), {inside}. Reason: {reason[:300]}",
    )
    return row


def application_by_token(db: Session, token: str) -> SubscriptionApplication | None:
    if not valid_token(token):
        return None
    return db.scalar(select(SubscriptionApplication).where(SubscriptionApplication.status_token == token))


def approve_application(db: Session, app_row: SubscriptionApplication, *, user: User, plan_id: int | None = None,
                        plates: list[str] | None = None, note: str = "", portal_base: str = "") -> dict[str, Any]:
    """Create the account (group, cars, payment link). Caller commits."""
    from app.domain import vehicle_groups as vg
    from app.services.vehicle_groups import save_group

    if app_row.status != APP_SUBMITTED:
        raise SubscriptionError(f"This application is already {app_row.status.lower()}")
    plan = db.get(SubscriptionPlan, int(plan_id or app_row.requested_plan_id or 0))
    if plan is None or not plan.enabled:
        raise SubscriptionError("Choose an enabled plan to approve")
    wanted = []
    for raw in plates if plates is not None else (app_row.plates or []):
        plate = normalize_plate(str(raw))
        if plate and plate not in wanted:
            wanted.append(plate)
    if not wanted:
        raise SubscriptionError("Approve at least one car")
    conflicts = []
    existing: dict[str, RegisteredVehicle] = {}
    for plate in wanted:
        vehicle = db.scalar(select(RegisteredVehicle).where(RegisteredVehicle.site_id == app_row.site_id,
                                                            RegisteredVehicle.plate == plate))
        if vehicle is not None:
            if vehicle.group_id:
                conflicts.append(f"{plate} already belongs to another account")
            existing[plate] = vehicle
    if conflicts:
        raise SubscriptionError("; ".join(conflicts))
    company = app_row.applicant_type == COMPANY
    base_name = (app_row.company_name if company else app_row.applicant_name) or app_row.applicant_name
    name = f"{base_name} ({app_row.reference})"
    group = save_group(db, {
        "name": name, "kind": vg.FLEET if company else vg.PRIVATE,
        "company_name": app_row.company_name if company else "", "owner_name": app_row.applicant_name,
        "contact_phone": app_row.phone, "max_active_sessions": 1,
        "notes": f"Approved application {app_row.reference}" + (f"; business inside: {app_row.business_name}" if app_row.has_business_inside else ""),
    }, site_id=app_row.site_id)
    group.billing = sd.BILLING_SUBSCRIPTION
    group.approved_plan_id = plan.id
    db.flush()
    ensure_portal_token(db, group)
    for plate in wanted:
        vehicle = existing.get(plate)
        if vehicle is None:
            vehicle = RegisteredVehicle(site_id=app_row.site_id, plate=plate, owner_name=app_row.applicant_name,
                                        plan_id=plan.access_plan_id, enabled=True,
                                        notes=f"From application {app_row.reference}")
            db.add(vehicle)
        vehicle.group_id = group.id
    app_row.status = APP_APPROVED
    app_row.approved_plan_id = plan.id
    app_row.group_id = group.id
    app_row.reviewed_by = user.id
    app_row.reviewed_at = utcnow()
    app_row.review_note = (note or "").strip()[:1000]
    db.flush()
    link = f"{portal_base.rstrip('/')}/m/{group.portal_token}" if portal_base else f"/m/{group.portal_token}"
    notes.notify(
        db, kind=notes.APPLICANT_MESSAGE, ref_type="subscription_application", ref_id=app_row.id, to_staff=False,
        title=f"Application {app_row.reference} approved",
        extra_sms=[(app_row.phone, f"Your {plan.name} parking application {app_row.reference} is approved. "
                                   f"Pay here: {link}")] if portal_base else None,
    )
    return {"group_id": group.id, "portal_token": group.portal_token, "link": link}


_LINKS_GUARD = None


def links_guard():
    """One "send my links" text per number every 10 minutes, at most 3 an hour.

    The per-address limit alone does not stop someone with many addresses
    from texting one subscriber over and over.
    """
    global _LINKS_GUARD
    if _LINKS_GUARD is None:
        from app.services.payment_prompt_guard import PaymentPromptGuard

        class _LinksGuard(PaymentPromptGuard):
            phone_interval_seconds = 600.0
            phone_max_per_hour = 3
            session_max_per_hour = 10**9

        _LINKS_GUARD = _LinksGuard()
    return _LINKS_GUARD


def send_account_links(db: Session, phone_raw: str, *, portal_base: str) -> int:
    """Public "I lost my link": text every link held by this phone number to it.

    The answer the caller gives is always the same, so nobody learns whether a
    number has an account; only the phone's owner receives the links. Without
    a public address configured nothing can be sent. Caller commits.
    """
    from app.infrastructure.payments.common import normalize_msisdn

    try:
        phone = normalize_msisdn(str(phone_raw or ""))
    except Exception as exc:  # noqa: BLE001
        raise SubscriptionError("Enter a valid mobile number, e.g. 0712 345 678") from exc
    base = (portal_base or "").rstrip("/")
    if not base:
        return 0
    lines: list[str] = []
    for group in db.scalars(select(VehicleGroup).where(VehicleGroup.portal_token.is_not(None))).all():
        try:
            same = normalize_msisdn(str(group.contact_phone or "")) == phone
        except Exception:  # noqa: BLE001
            same = False
        if same and group.portal_token:
            lines.append(f"{group.company_name or group.owner_name or group.name}: {base}/m/{group.portal_token}")
    pending = db.scalars(select(SubscriptionApplication).where(SubscriptionApplication.phone == phone,
                                                               SubscriptionApplication.status == APP_SUBMITTED)).all()
    for row in pending:
        lines.append(f"Application {row.reference}: {base}/a/{row.status_token}")
    if not lines:
        return 0
    from app.services.payment_prompt_guard import PaymentPromptCooldown

    try:
        links_guard().claim(phone, session_id=0)
    except PaymentPromptCooldown:
        # The caller gets the same answer either way; the owner is not texted again.
        return 0
    notes.notify(
        db, kind=notes.APPLICANT_MESSAGE, ref_type="account_links", ref_id=None, to_staff=False,
        title="Parking account links sent to an applicant",
        extra_sms=[(phone, "Your parking links:\n" + "\n".join(lines[:5]))],
    )
    return len(lines)


def decline_application(db: Session, app_row: SubscriptionApplication, *, user: User, note: str) -> None:
    if app_row.status != APP_SUBMITTED:
        raise SubscriptionError(f"This application is already {app_row.status.lower()}")
    if len((note or "").strip()) < 3:
        raise SubscriptionError("Give the applicant a short reason")
    app_row.status = APP_DECLINED
    app_row.reviewed_by = user.id
    app_row.reviewed_at = utcnow()
    app_row.review_note = note.strip()[:1000]
    notes.notify(
        db, kind=notes.APPLICANT_MESSAGE, ref_type="subscription_application", ref_id=app_row.id, to_staff=False,
        title=f"Application {app_row.reference} declined",
        extra_sms=[(app_row.phone, f"Your parking application {app_row.reference} was not approved: {note.strip()[:200]}")],
    )


def public_account(db: Session, group: VehicleGroup) -> dict[str, Any]:
    """What the customer sees on their payment page. Only reachable with the secret link."""
    from app.services import mobile_payments

    vehicles = member_vehicles(db, group)
    latest = db.scalar(
        select(PaymentIntent).where(PaymentIntent.session_id.is_(None))
        .where(PaymentIntent.id.in_(select(Subscription.intent_id).where(Subscription.group_id == group.id)))
        .order_by(PaymentIntent.id.desc()).limit(1)
    )
    return {
        "account": {
            "name": group.company_name or group.owner_name or group.name,
            "kind": group.kind,
            "cars": [v.plate for v in vehicles if v.enabled],
            **account_summary(db, group),
        },
        "plans": [plan_dict(db, p, public=True) for p in list_plans(db, public=True)],
        "intent": mobile_payments.intent_dict(latest) if latest else None,
        "payment_mode": mobile_payments.active_provider_mode(),
        "server_time": _now().isoformat(),
    }
