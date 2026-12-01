"""HTTP boundary for Android cash kiosks (``/kiosk/v1``) and their supervisors.

These routes are LAN only: ``app/services/public_ingress.py`` never forwards
``/kiosk`` or ``/kiosk-cash`` from the public hostname. The logic lives in
``app/services/kiosk_cash.py``; this module only maps HTTP to it.

Errors carry a machine-readable code: ``{"detail": {"code": "...", "message": "..."}}``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import require
from app.services.public_ingress import _RateLimiter

from .module_routes import ModuleRoute

_LOOKUP_LIMIT = (30, 60.0)   # per device per minute: one kiosk serves one driver at a time
_limiter = _RateLimiter()


def _lookup_limiter() -> _RateLimiter:
    return _limiter


def reset_lookup_limiter() -> None:
    _limiter.reset()


class OpenOperation(BaseModel):
    operation_id: str = Field(min_length=32, max_length=36)
    visit_id: int


class NoteReport(BaseModel):
    device_seq: int = Field(ge=1)
    denomination: int = Field(gt=0)


class CompleteOperation(BaseModel):
    reason: str = "settled"


class CashException(BaseModel):
    operation_id: str | None = Field(default=None, max_length=36)
    device_seq: int | None = Field(default=None, ge=1)
    last_known: str = Field(default="", max_length=20)
    denomination: int | None = Field(default=None, ge=0)
    detail: str = Field(default="", max_length=400)


class ResolveException(BaseModel):
    action: str
    reason: str = Field(min_length=1, max_length=400)
    amount: int | None = Field(default=None, ge=0)
    visit_id: int | None = None


class CashBoxCount(BaseModel):
    kiosk_device_id: int
    counted_amount: int = Field(ge=0)
    note: str = Field(default="", max_length=400)


def _device(db: Session, user: User):
    from app.services.kiosk_cash import device_for_user

    return device_for_user(db, user)


def register() -> APIRouter:
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse

    from app.services import kiosk_cash as svc

    router = APIRouter(route_class=ModuleRoute)

    @router.get("/kiosk/v1/device")
    def kiosk_device_info(db: Session = Depends(get_db), user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        """Who this kiosk is and where its note counter stands (read it after every sign-in)."""
        return svc.device_info(_device(db, user))

    @router.get("/kiosk/v1/visits/lookup")
    def kiosk_visit_lookup(q: str = Query(min_length=1, max_length=1024), db: Session = Depends(get_db),
                           user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        device = _device(db, user)
        limit, window = _LOOKUP_LIMIT
        if not _lookup_limiter().allow((device.device_id, "lookup"), limit=limit, window_seconds=window):
            raise HTTPException(429, {"code": "rate_limited", "message": "Too many lookups; wait a minute."},
                                headers={"Retry-After": str(int(window))})
        return svc.lookup_visit(db, device, q)

    @router.post("/kiosk/v1/cash-operations")
    def kiosk_open_operation(payload: OpenOperation, db: Session = Depends(get_db),
                             user: User = Depends(require("kiosk.cash"))):
        view, created = svc.open_operation(db, _device(db, user), operation_id=payload.operation_id,
                                           visit_id=payload.visit_id)
        return JSONResponse(view, status_code=201 if created else 200)

    @router.get("/kiosk/v1/cash-operations/{operation_id}")
    def kiosk_get_operation(operation_id: str, db: Session = Depends(get_db),
                            user: User = Depends(require("kiosk.cash"))) -> dict[str, Any]:
        device = _device(db, user)
        return svc.operation_view(db, svc._operation_for(db, device, operation_id), device)

    @router.post("/kiosk/v1/cash-operations/{operation_id}/notes")
    def kiosk_report_note(operation_id: str, payload: NoteReport, db: Session = Depends(get_db),
                          user: User = Depends(require("kiosk.cash"))) -> dict[str, Any]:
        return svc.record_note(db, _device(db, user), operation_id=operation_id, device_seq=payload.device_seq,
                               denomination=payload.denomination)

    @router.post("/kiosk/v1/cash-operations/{operation_id}/complete")
    def kiosk_complete_operation(operation_id: str, payload: CompleteOperation = Body(default_factory=CompleteOperation),
                                 db: Session = Depends(get_db),
                                 user: User = Depends(require("kiosk.cash"))) -> dict[str, Any]:
        return svc.complete_operation(db, _device(db, user), operation_id=operation_id, reason=payload.reason)

    @router.post("/kiosk/v1/cash-operations/{operation_id}/receipt")
    def kiosk_receipt(operation_id: str, db: Session = Depends(get_db),
                      user: User = Depends(require("kiosk.cash"))) -> dict[str, Any]:
        device = _device(db, user)
        return svc.receipt_for(db, svc._operation_for(db, device, operation_id))

    @router.post("/kiosk/v1/cash-exceptions")
    def kiosk_report_exception(payload: CashException, db: Session = Depends(get_db),
                               user: User = Depends(require("kiosk.cash"))) -> dict[str, Any]:
        return svc.report_exception(db, _device(db, user), operation_id=payload.operation_id,
                                    device_seq=payload.device_seq, last_known=payload.last_known,
                                    denomination=payload.denomination, detail=payload.detail)

    @router.post("/kiosk/v1/heartbeat")
    def kiosk_heartbeat(payload: dict = Body(default_factory=dict), db: Session = Depends(get_db),
                        user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        return svc.heartbeat(db, _device(db, user), payload or {})

    # -- supervisors -------------------------------------------------------

    @router.get("/kiosk-cash/exceptions")
    def cash_exceptions(db: Session = Depends(get_db),
                        _: User = Depends(require("payments.cash_exceptions"))) -> list[dict[str, Any]]:
        return svc.list_exceptions(db)

    @router.post("/kiosk-cash/exceptions/{intent_id}/resolve")
    def resolve_cash_exception(intent_id: int, payload: ResolveException, db: Session = Depends(get_db),
                               user: User = Depends(require("payments.cash_exceptions"))) -> dict[str, Any]:
        return svc.resolve_exception(db, user, intent_id=intent_id, action=payload.action, reason=payload.reason,
                                     amount=payload.amount, visit_id=payload.visit_id)

    @router.post("/kiosk-cash/collections")
    def record_cash_box_count(payload: CashBoxCount, db: Session = Depends(get_db),
                              user: User = Depends(require("payments.cash_exceptions"))) -> dict[str, Any]:
        return svc.record_collection(db, user, kiosk_device_pk=payload.kiosk_device_id,
                                     counted_amount=payload.counted_amount, note=payload.note)

    @router.get("/kiosk-cash/collections")
    def list_cash_box_counts(kiosk_device_id: int | None = None, limit: int = Query(default=50, ge=1, le=500),
                             db: Session = Depends(get_db),
                             _: User = Depends(require("payments.cash_exceptions"))) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.models import CashBoxCollection

        query = select(CashBoxCollection)
        if kiosk_device_id is not None:
            query = query.where(CashBoxCollection.kiosk_device_id == kiosk_device_id)
        rows = db.scalars(query.order_by(CashBoxCollection.id.desc()).limit(limit)).all()
        return [svc.collection_view(r) for r in rows]

    return router
