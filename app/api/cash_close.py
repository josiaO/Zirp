"""Routes of the daily close (app/services/cash_close.py)."""

from __future__ import annotations

from datetime import date as Day
from decimal import Decimal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.module_routes import ModuleRoute
from app.db import get_db
from app.models import User
from app.security import require, require_any
from app.services import cash_close

LARGEST_ID = 2**31 - 1


class Count(BaseModel):
    counted_amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    note: str = Field("", max_length=400)
    who: str = Field("me", max_length=20)       # "me"; for a supervisor also "person:5", "kiosk:2", "nobody"
    site: int | None = Field(None, ge=1, le=LARGEST_ID)


class Correction(BaseModel):
    counted_amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    reason: str = Field(max_length=400)


def register() -> APIRouter:
    router = APIRouter(route_class=ModuleRoute)

    @router.get("/cash-closes")
    def closes(day: Day | None = None, site: int | None = Query(None, ge=1, le=LARGEST_ID), db: Session = Depends(get_db),
               user: User = Depends(require_any("payments.create", cash_close.APPROVE))):
        """One day at the site: what was counted, what waits for approval, and who has not counted."""
        return cash_close.report(db, user, day, site=site)

    @router.post("/cash-closes")
    def count(payload: Count, db: Session = Depends(get_db), user: User = Depends(require_any("payments.create", cash_close.APPROVE))):
        return cash_close.one(db, user, cash_close.count(db, user, payload.counted_amount, who=payload.who, note=payload.note, site=payload.site))

    @router.post("/cash-closes/{close_id}/approve")
    def approve(close_id: int = Path(ge=1, le=LARGEST_ID), db: Session = Depends(get_db), user: User = Depends(require(cash_close.APPROVE))):
        return cash_close.one(db, user, cash_close.approve(db, user, close_id))

    @router.post("/cash-closes/{close_id}/correct")
    def correct(payload: Correction, close_id: int = Path(ge=1, le=LARGEST_ID), db: Session = Depends(get_db),
                user: User = Depends(require(cash_close.APPROVE))):
        return cash_close.one(db, user, cash_close.correct(db, user, close_id, payload.counted_amount, payload.reason))

    return router
