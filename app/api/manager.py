"""The Manager view (app/services/manager_view.py). These routes read, and one of them writes who looked."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.api.module_routes import ModuleRoute
from app.db import get_db
from app.models import User
from app.security import require
from app.services import manager_items, manager_view
from app.services.cache import TtlCache

Period = Literal["today", "7d", "30d", "week", "month"]
Kind = Literal[tuple(manager_items.KINDS)]
LARGEST_ID = 2**31 - 1

# Said on the page as "data as of": a number is never older than this.
cache = TtlCache(ttl_seconds=20.0, maxsize=32)
TRENDS_SECONDS = 300.0


def register() -> APIRouter:
    router = APIRouter(route_class=ModuleRoute)

    def answer(key: str, make, seconds: float | None = None):
        try:
            return cache.get_or_set(key, make, seconds)
        except LookupError as exc:
            raise HTTPException(404, "There is no such site") from exc

    @router.get("/manager/summary")
    def summary(period: Period = "today", site: int | None = Query(None, ge=1, le=LARGEST_ID), db: Session = Depends(get_db),
                _: User = Depends(require("manager.view"))):
        return answer(f"summary:{period}:{site}", lambda: {**manager_view.summary(db, period, site), "help": manager_items.HELP})

    @router.get("/manager/trends")
    def trends(days: Literal["30", "90"] = "30", site: int | None = Query(None, ge=1, le=LARGEST_ID), db: Session = Depends(get_db),
               _: User = Depends(require("manager.view"))):
        return answer(f"trends:{days}:{site}", lambda: {**manager_view.trends(db, int(days), site), "help": manager_items.HELP}, TRENDS_SECONDS)

    @router.get("/manager/items")
    def items(kind: Kind, period: Period = "today", site: int | None = Query(None, ge=1, le=LARGEST_ID),
              page: int = Query(1, ge=1, le=100_000), db: Session = Depends(get_db), _: User = Depends(require("manager.view"))):
        """The list behind a number, 50 at a time and without plates."""
        try:
            return manager_items.items(db, kind, period, site, page)
        except LookupError as exc:
            raise HTTPException(404, "There is no such site") from exc

    @router.get("/manager/items/{kind}/{number}")
    def item(response: Response, kind: Kind, number: int = Path(ge=1, le=LARGEST_ID), db: Session = Depends(get_db),
             user: User = Depends(require("manager.plates"))):
        """One item, with its plate and photo. Who looked is written down first."""
        from app.services.audit import write_audit

        found = manager_items.item(db, kind, number)
        if found is None:
            raise HTTPException(404, "This item is not on that list any more")
        write_audit(db, user, "manager.item_view", kind, str(number), "opened with its plate and photo")
        response.headers["Cache-Control"] = "no-store"
        return found

    return router
