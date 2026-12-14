"""HTTP boundary for subscriptions: public application + payment pages, staff review and plans.

Public routes take a secret token from a link (never a plate or a name) and
are rate-limited by app/services/public_ingress.py. Money is only credited
after the provider verifies it (app/services/mobile_payments.settle_intent).
"""

from __future__ import annotations

import math

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Subscription, SubscriptionApplication, SubscriptionPlan, User, VehicleGroup
from app.security import require, require_any
from app.services import staff_notifications as notes
from app.services import subscriptions as svc
from app.services.audit import write_audit

from .module_routes import ModuleRoute


# Public forms: every field is bounded so a stranger cannot store megabytes.
class ApplicationIn(BaseModel):
    applicant_name: str = Field(max_length=120)
    phone: str = Field(max_length=32)
    email: str = Field(default="", max_length=200)
    applicant_type: str = Field(default="PERSONAL", max_length=20)
    company_name: str = Field(default="", max_length=160)
    has_business_inside: bool = False
    business_name: str = Field(default="", max_length=160)
    business_location: str = Field(default="", max_length=200)
    requested_plan_id: int | None = None
    plates: list[str] = Field(default_factory=list, max_length=50)
    reason: str = Field(default="", max_length=2000)
    website: str = Field(default="", max_length=200)  # honeypot


class LinksIn(BaseModel):
    phone: str = Field(max_length=32)


class PayIn(BaseModel):
    plan_id: int
    units: int = Field(ge=1, le=1000)
    cars: int = Field(ge=1, le=500)
    phone: str = Field(max_length=32)




class PlanIn(BaseModel):
    name: str | None = None
    description: str | None = None
    access_plan_id: int | None = None
    unit: str | None = None
    price_per_unit: float | None = None
    currency: str | None = None
    min_units: int | None = None
    max_units: int | None = None
    length_discounts: str | list | None = None
    car_discounts: str | list | None = None
    online: bool | None = None
    enabled: bool | None = None
    sort_order: int | None = None


class ApproveIn(BaseModel):
    plan_id: int | None = None
    plates: list[str] | None = None
    note: str = ""


class DeclineIn(BaseModel):
    note: str


class DeskPaymentIn(BaseModel):
    plan_id: int
    units: int
    cars: int
    method: str = "CASH"
    reference: str = ""
    amount: float | None = None
    note: str = ""


def _public(body, status: int = 200) -> JSONResponse:
    from app.services.public_ingress import privacy_headers

    return JSONResponse(body, status_code=status, headers=privacy_headers())


def _portal_base(db: Session) -> str:
    from app.services.receipts import resolve_public_base_url

    return (resolve_public_base_url(db) or "").strip().rstrip("/")


def register() -> APIRouter:
    router = APIRouter(route_class=ModuleRoute)

    # ---------------------------------------------------------------- public

    @router.get("/api/public/subscription-plans")
    def public_plans(purpose: str = Query(default="pay"), db: Session = Depends(get_db)):
        # purpose=apply also lists plans paid at the office: anyone may apply for them.
        rows = svc.list_plans(db, public=True, include_desk_only=purpose == "apply")
        return _public([svc.plan_dict(db, p, public=True) for p in rows])

    @router.post("/api/public/subscription-links")
    def public_send_links(payload: LinksIn, db: Session = Depends(get_db)):
        try:
            svc.send_account_links(db, payload.phone, portal_base=_portal_base(db))
            db.commit()
        except svc.SubscriptionError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        return _public({"ok": True})

    @router.post("/api/public/subscription-applications")
    def public_apply(payload: ApplicationIn, db: Session = Depends(get_db)):
        try:
            row = svc.submit_application(db, payload.model_dump())
            db.commit()
        except svc.SubscriptionError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        return _public({"reference": row.reference, "status_token": row.status_token, "status": row.status})

    @router.get("/api/public/subscription-applications/{token}")
    def public_application_status(token: str, db: Session = Depends(get_db)):
        row = svc.application_by_token(db, token)
        if row is None:
            raise HTTPException(404, "Application not found")
        return _public(svc.application_dict(db, row, public=True))

    @router.get("/api/public/subscriptions/{token}")
    def public_account(token: str, db: Session = Depends(get_db)):
        group = svc.group_by_token(db, token)
        if group is None:
            raise HTTPException(404, "This payment link is not valid")
        return _public(svc.public_account(db, group))

    @router.get("/api/public/subscriptions/{token}/quote")
    def public_quote(token: str, plan_id: int = Query(...), units: int = Query(...), cars: int = Query(...),
                     db: Session = Depends(get_db)):
        group = svc.group_by_token(db, token)
        if group is None:
            raise HTTPException(404, "This payment link is not valid")
        try:
            _, quote = svc.quote_for(db, group, plan_id, units, cars, online=True)
        except svc.SubscriptionError as exc:
            raise HTTPException(400, str(exc)) from exc
        until = svc.covered_until(db, group.id)
        from app.domain import subscriptions as sd

        start = sd.next_start(svc._now(), until)
        body = quote.as_dict()
        body["starts_at"] = start.isoformat()
        body["ends_at"] = sd.add_units(start, quote.unit, quote.units).isoformat()
        return _public(body)

    @router.post("/api/public/subscriptions/{token}/pay")
    async def public_pay(token: str, payload: PayIn, db: Session = Depends(get_db)):
        from app.services.payment_prompt_guard import PaymentPromptCooldown

        try:
            result = await svc.start_online_payment(db, token, plan_id=payload.plan_id, units=payload.units,
                                                    cars=payload.cars, phone=payload.phone)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except PaymentPromptCooldown as exc:
            seconds = int(math.ceil(exc.retry_after))
            from app.services.public_ingress import privacy_headers

            return JSONResponse(status_code=429, content={"ok": False, "detail": str(exc), "retry_after_seconds": seconds},
                                headers={**privacy_headers(), "Retry-After": str(seconds)})
        except (svc.SubscriptionError, ValueError) as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        return _public(result, 200 if result.get("ok") else 503)

    # ---------------------------------------------------------------- plans (staff)

    @router.get("/subscription-plans")
    def list_plans(db: Session = Depends(get_db), _: User = Depends(require("subscribers.view"))):
        return [svc.plan_dict(db, p) for p in svc.list_plans(db)]

    @router.post("/subscription-plans")
    def create_plan(payload: PlanIn, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
        try:
            plan = svc.save_plan(db, payload.model_dump(exclude_none=True))
            db.commit()
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        write_audit(db, user, "subscription_plan.create", "subscription_plan", str(plan.id),
                    f"{plan.name} {plan.currency} {plan.price_per_unit}/{plan.unit}")
        return svc.plan_dict(db, plan)

    @router.patch("/subscription-plans/{plan_id}")
    def update_plan(plan_id: int, payload: PlanIn, db: Session = Depends(get_db),
                    user: User = Depends(require("subscribers.manage"))):
        plan = db.get(SubscriptionPlan, plan_id)
        if plan is None:
            raise HTTPException(404, "Plan not found")
        before = f"{plan.price_per_unit}/{plan.unit} {plan.length_discounts} {plan.car_discounts}"
        try:
            svc.save_plan(db, payload.model_dump(exclude_unset=True), plan=plan)
            db.commit()
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        write_audit(db, user, "subscription_plan.update", "subscription_plan", str(plan.id),
                    f"{plan.name}: {before} -> {plan.price_per_unit}/{plan.unit} {plan.length_discounts} {plan.car_discounts}"[:240])
        return svc.plan_dict(db, plan)

    @router.get("/subscription-plans/{plan_id}/quote")
    def staff_quote(plan_id: int, units: int, cars: int, db: Session = Depends(get_db),
                    _: User = Depends(require("subscribers.view"))):
        from app.domain import subscriptions as sd

        plan = db.get(SubscriptionPlan, plan_id)
        if plan is None:
            raise HTTPException(404, "Plan not found")
        try:
            return sd.quote(svc.plan_terms(plan), units=units, cars=cars).as_dict()
        except sd.PricingError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ---------------------------------------------------------------- applications (staff)

    @router.get("/subscription-applications")
    def list_applications(status: str = Query(default=""), db: Session = Depends(get_db),
                          _: User = Depends(require("subscribers.view"))):
        stmt = select(SubscriptionApplication).order_by(SubscriptionApplication.id.desc()).limit(500)
        if status:
            stmt = stmt.where(SubscriptionApplication.status == status.upper())
        return [svc.application_dict(db, row) for row in db.scalars(stmt).all()]

    @router.post("/subscription-applications/{app_id}/approve")
    def approve(app_id: int, payload: ApproveIn, db: Session = Depends(get_db),
                user: User = Depends(require("subscribers.manage"))):
        row = db.get(SubscriptionApplication, app_id)
        if row is None:
            raise HTTPException(404, "Application not found")
        try:
            result = svc.approve_application(db, row, user=user, plan_id=payload.plan_id, plates=payload.plates,
                                             note=payload.note, portal_base=_portal_base(db))
            db.commit()
        except (svc.SubscriptionError, ValueError) as exc:
            db.rollback()
            raise HTTPException(409, str(exc)) from exc
        write_audit(db, user, "subscription_application.approve", "subscription_application", str(row.id),
                    f"{row.reference} -> group {result['group_id']}")
        return {**svc.application_dict(db, row), **result}

    @router.post("/subscription-applications/{app_id}/decline")
    def decline(app_id: int, payload: DeclineIn, db: Session = Depends(get_db),
                user: User = Depends(require("subscribers.manage"))):
        row = db.get(SubscriptionApplication, app_id)
        if row is None:
            raise HTTPException(404, "Application not found")
        try:
            svc.decline_application(db, row, user=user, note=payload.note)
            db.commit()
        except svc.SubscriptionError as exc:
            db.rollback()
            raise HTTPException(409, str(exc)) from exc
        write_audit(db, user, "subscription_application.decline", "subscription_application", str(row.id),
                    f"{row.reference}: {payload.note}"[:240])
        return svc.application_dict(db, row)

    # ---------------------------------------------------------------- accounts (staff)

    def _group(db: Session, group_id: int) -> VehicleGroup:
        group = db.get(VehicleGroup, group_id)
        if group is None:
            raise HTTPException(404, "Account not found")
        return group

    @router.get("/vehicle-groups/{group_id}/subscriptions")
    def group_subscriptions(group_id: int, db: Session = Depends(get_db), _: User = Depends(require("subscribers.view"))):
        group = _group(db, group_id)
        rows = db.scalars(select(Subscription).where(Subscription.group_id == group.id)
                          .order_by(Subscription.id.desc()).limit(200)).all()
        return {"summary": svc.account_summary(db, group), "subscriptions": [svc.subscription_dict(r) for r in rows]}

    @router.post("/vehicle-groups/{group_id}/payment-link")
    def payment_link(group_id: int, payload: dict = Body(default_factory=dict), db: Session = Depends(get_db),
                     user: User = Depends(require("subscribers.manage"))):
        group = _group(db, group_id)
        token = svc.ensure_portal_token(db, group, regenerate=bool((payload or {}).get("regenerate")))
        db.commit()
        write_audit(db, user, "vehicle_group.payment_link", "vehicle_group", str(group.id),
                    "regenerated" if (payload or {}).get("regenerate") else "shown")
        base = _portal_base(db)
        return {"token": token, "path": f"/m/{token}", "url": f"{base}/m/{token}" if base else ""}

    @router.delete("/vehicle-groups/{group_id}/payment-link")
    def revoke_payment_link(group_id: int, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
        group = _group(db, group_id)
        group.portal_token = ""
        db.commit()
        write_audit(db, user, "vehicle_group.payment_link_revoke", "vehicle_group", str(group.id), group.name)
        return {"ok": True}

    @router.post("/vehicle-groups/{group_id}/subscriptions")
    def desk_payment(group_id: int, payload: DeskPaymentIn, db: Session = Depends(get_db),
                     user: User = Depends(require_any("subscribers.manage", "payments.create"))):
        group = _group(db, group_id)
        try:
            result = svc.record_desk_payment(db, group, plan_id=payload.plan_id, units=payload.units, cars=payload.cars,
                                             user=user, method=payload.method, reference=payload.reference,
                                             amount=payload.amount, note=payload.note)
        except (svc.SubscriptionError, ValueError) as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from exc
        sub = result["subscription"]
        write_audit(db, user, "subscription.desk_payment", "subscription", str(sub["id"]),
                    f"{group.name}: {sub['plan_name']} {sub['cars']} car(s) x {sub['units']} {sub['unit']} "
                    f"{sub['currency']} {sub['amount']} {payload.method}")
        return result

    # ---------------------------------------------------------------- staff notifications

    @router.get("/staff-notifications")
    def list_notifications(unread: bool = Query(default=False), db: Session = Depends(get_db),
                           _: User = Depends(require("subscribers.view"))):
        return notes.list_notifications(db, unread_only=unread)

    @router.post("/staff-notifications/read")
    def read_notifications(payload: dict = Body(default_factory=dict), db: Session = Depends(get_db),
                           user: User = Depends(require("subscribers.view"))):
        ids = [int(i) for i in (payload or {}).get("ids") or []]
        return {"marked": notes.mark_read(db, ids, user_id=user.id)}

    return router
