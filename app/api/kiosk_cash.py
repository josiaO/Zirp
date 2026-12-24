"""HTTP boundary for Android cash kiosks (``/kiosk/v1``) and their supervisors.

These routes are LAN only: ``app/services/public_ingress.py`` never forwards
``/kiosk`` or ``/kiosk-cash`` from the public hostname. The logic lives in
``app/services/kiosk_cash.py``; this module only maps HTTP to it.

Errors carry a machine-readable code: ``{"detail": {"code": "...", "message": "..."}}``.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import require, require_any
from app.services.public_ingress import _RateLimiter
from app.services.step_up import require_confirmed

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


class PairingRequest(BaseModel):
    name: str = Field(default="", max_length=120)
    secret: str = Field(min_length=32, max_length=200)
    app_version: str = Field(default="", max_length=40)


class HelpCall(BaseModel):
    reason: str = Field(default="help", max_length=20)
    message: str = Field(default="", max_length=300)
    plate: str = Field(default="", max_length=20)
    visit_id: int | None = None
    operation_id: str = Field(default="", max_length=36)
    screen: str = Field(default="", max_length=40)
    language: str = Field(default="", max_length=5)
    # Base64. The service checks the real sizes (photo 800 kB, voice 1.5 MB).
    photo_jpeg: str | None = Field(default=None, max_length=1_100_000)
    audio: str | None = Field(default=None, max_length=2_100_000)


class HelpAnswer(BaseModel):
    status: str = Field(pattern="^(coming|resolved)$")
    reply: str = Field(default="", max_length=200)


# Who at the desk hears kiosk help calls: operators, supervisors, admins.
HELP_DESK = ("alerts.view", "exits.confirm", "payments.cash_exceptions")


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
        return svc.device_info(_device(db, user), db)

    @router.get("/kiosk/v1/visits/lookup")
    def kiosk_visit_lookup(q: str = Query(min_length=1, max_length=1024), db: Session = Depends(get_db),
                           user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        device = _device(db, user)
        limit, window = _LOOKUP_LIMIT
        if not _lookup_limiter().allow((device.device_id, "lookup"), limit=limit, window_seconds=window):
            raise HTTPException(429, {"code": "rate_limited", "message": "Too many lookups; wait a minute."},
                                headers={"Retry-After": str(int(window))})
        return svc.lookup_visit(db, device, q)

    @router.get("/kiosk/v1/visits/{visit_id}/photo.jpg")
    def kiosk_visit_photo(visit_id: int, db: Session = Depends(get_db),
                          user: User = Depends(require("kiosk.lookup"))):
        """The entry photo of a visit the kiosk is showing."""
        from fastapi.responses import FileResponse

        from app.services.public_ingress import privacy_headers

        path = svc.visit_photo(db, _device(db, user), visit_id, "photo")
        return FileResponse(path, media_type="image/jpeg", headers=privacy_headers())

    @router.get("/kiosk/v1/visits/{visit_id}/plate.jpg")
    def kiosk_visit_plate(visit_id: int, db: Session = Depends(get_db),
                          user: User = Depends(require("kiosk.lookup"))):
        """The number-plate crop of the same capture."""
        from fastapi.responses import FileResponse

        from app.services.public_ingress import privacy_headers

        path = svc.visit_photo(db, _device(db, user), visit_id, "plate")
        return FileResponse(path, media_type="image/jpeg", headers=privacy_headers())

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

    # -- help: a driver presses Help, the desk hears it ---------------------

    @router.post("/kiosk/v1/help")
    def kiosk_help_call(payload: HelpCall, db: Session = Depends(get_db),
                        user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        from app.services import kiosk_help

        device = _device(db, user)
        if not _lookup_limiter().allow((device.device_id, "help"), limit=6, window_seconds=600):
            raise HTTPException(429, {"code": "rate_limited", "message": "Help was asked several times; the desk has it."})
        return kiosk_help.create(db, device, reason=payload.reason, message=payload.message, plate=payload.plate,
                                 visit_id=payload.visit_id, operation_id=payload.operation_id, screen=payload.screen,
                                 language=payload.language, photo_jpeg=payload.photo_jpeg, audio=payload.audio)

    @router.get("/kiosk/v1/help/{call_id}")
    def kiosk_help_status(call_id: str, db: Session = Depends(get_db),
                          user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        from app.services import kiosk_help

        return kiosk_help.for_device(db, _device(db, user), call_id)

    @router.post("/kiosk/v1/help/{call_id}/cancel")
    def kiosk_help_cancel(call_id: str, db: Session = Depends(get_db),
                          user: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        from app.services import kiosk_help

        return kiosk_help.cancel(db, _device(db, user), call_id)

    @router.get("/kiosk-cash/help")
    def desk_help_calls(include_closed: bool = False, db: Session = Depends(get_db),
                        _: User = Depends(require_any(*HELP_DESK))) -> list[dict[str, Any]]:
        from app.services import kiosk_help

        return kiosk_help.listing(db, include_closed=include_closed)

    @router.post("/kiosk-cash/help/{call_id}/answer")
    def desk_help_answer(call_id: str, payload: HelpAnswer, db: Session = Depends(get_db),
                         user: User = Depends(require_any(*HELP_DESK))) -> dict[str, Any]:
        from app.services import kiosk_help
        from app.services.audit import write_audit

        view = kiosk_help.answer(db, user, call_id, status=payload.status, reply=payload.reply)
        write_audit(db, user, f"kiosk_help.{payload.status}", "kiosk_help", call_id, view.get("device_name", ""))
        db.commit()
        return view

    @router.get("/kiosk-cash/help/{call_id}/photo.jpg")
    def desk_help_photo(call_id: str, db: Session = Depends(get_db), _: User = Depends(require_any(*HELP_DESK))):
        from fastapi.responses import FileResponse

        from app.services import kiosk_help

        return FileResponse(kiosk_help.media_path(db, call_id, "photo"), media_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    @router.get("/kiosk-cash/help/{call_id}/voice")
    def desk_help_voice(call_id: str, db: Session = Depends(get_db), _: User = Depends(require_any(*HELP_DESK))):
        from fastapi.responses import FileResponse

        from app.services import kiosk_help

        path = kiosk_help.media_path(db, call_id, "voice")
        return FileResponse(path, media_type=kiosk_help.MEDIA_TYPES.get(path.suffix, "application/octet-stream"),
                            filename=f"kiosk-help-{call_id}{path.suffix}", headers={"Cache-Control": "no-store"})

    # -- pairing: a new kiosk asks, someone approves it on the desktop -----

    @router.post("/kiosk/v1/pairing")
    def kiosk_pairing_request(request: Request, payload: PairingRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        """No sign-in: a kiosk that is not enrolled yet asks to be. Nothing happens until it is approved."""
        from app.services import kiosk_pairing

        address = str(getattr(request.client, "host", "") or "")
        if not _lookup_limiter().allow((address or "unknown", "pairing"), limit=10, window_seconds=600):
            raise HTTPException(429, {"code": "rate_limited", "message": "Too many pairing requests; wait a few minutes."})
        return kiosk_pairing.create_request(db, name=payload.name, secret=payload.secret, address=address,
                                            app_version=payload.app_version)

    @router.get("/kiosk/v1/pairing/server")
    def kiosk_pairing_server() -> dict[str, Any]:
        """Asked over the plain port by a kiosk whose address was typed, before it sends its pairing secret."""
        from app.services.kiosk_tls import kiosk_tls_info

        try:
            return {"tls": kiosk_tls_info()}
        except Exception as exc:  # noqa: BLE001 - never "no encryption" when it is only broken
            logging.getLogger("smartpark.kiosk").warning("kiosk TLS is not usable: %s", exc)
            raise HTTPException(503, {"code": "kiosk_tls_unusable", "message": "The encrypted connection for kiosks is not working "
                                      "on the Zirp PC. Its Site Service log says why (KIOSK TLS)."}) from None

    @router.get("/kiosk/v1/pairing/{request_id}")
    def kiosk_pairing_status(request_id: str, x_pairing_secret: str = Header(default=""),
                             db: Session = Depends(get_db)) -> dict[str, Any]:
        from app.services import kiosk_pairing

        return kiosk_pairing.poll(db, request_id, x_pairing_secret)

    @router.get("/kiosk-cash/pairing")
    def kiosk_pairing_waiting(db: Session = Depends(get_db), _: User = Depends(require("users.manage"))) -> dict[str, Any]:
        from app.config import settings
        from app.services import kiosk_pairing

        from app.services.kiosk_enrolment import setup_code
        from app.services.kiosk_tls import kiosk_tls_info

        port = int(settings.api_port or 8760)
        addresses = kiosk_pairing.server_addresses(port)
        try:
            code = setup_code(addresses, port, kiosk_tls_info())
        except Exception as exc:  # noqa: BLE001 - a broken certificate: no code rather than one without encryption
            logging.getLogger("smartpark.kiosk").warning("no kiosk setup code, kiosk TLS is not usable: %s", exc)
            code = ""
        return {"requests": kiosk_pairing.waiting(db), "server_addresses": addresses, "setup_code": code,
                "kiosk_tls_port": int(settings.kiosk_tls_port or 0)}

    @router.post("/kiosk-cash/pairing/{request_id}/approve")
    def kiosk_pairing_approve(request_id: str, payload: dict = Body(default_factory=dict), db: Session = Depends(get_db),
                              user: User = Depends(require_confirmed("users.manage"))) -> dict[str, Any]:
        from app.services import kiosk_pairing
        from app.services.audit import write_audit

        device = kiosk_pairing.approve(db, request_id, created_by=user.id, name=(payload or {}).get("name"))
        write_audit(db, user, "kiosk_device.pair", "kiosk_device", str(device["id"]), device["name"])
        db.commit()
        from app.services.owner_alerts import tell

        tell(db, user, f"cash kiosk \"{device['name']}\" approved")
        return device

    @router.post("/kiosk-cash/pairing/{request_id}/reject")
    def kiosk_pairing_reject(request_id: str, db: Session = Depends(get_db),
                             user: User = Depends(require("users.manage"))) -> dict[str, Any]:
        from app.services import kiosk_pairing

        kiosk_pairing.reject(db, request_id)
        return {"ok": True}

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

        from app.models import CashClose

        query = select(CashClose).where(CashClose.kiosk_device_id.is_not(None))
        if kiosk_device_id is not None:
            query = query.where(CashClose.kiosk_device_id == kiosk_device_id)
        rows = db.scalars(query.order_by(CashClose.id.desc()).limit(limit)).all()
        return [svc.collection_view(r) for r in rows]

    return router
