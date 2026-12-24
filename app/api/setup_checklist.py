"""The health and setup checklist (app/services/setup_checklist.py)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Gate, User
from app.security import require
from app.services import setup_checklist


class BarrierAnswer(BaseModel):
    gate_id: int
    side: Literal["ENTRY", "EXIT"]
    moved: bool


def register() -> APIRouter:
    router = APIRouter()

    @router.get("/setup/checklist")
    def read(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        return setup_checklist.checklist(db)

    @router.post("/setup/checklist/barrier")
    def barrier(payload: BarrierAnswer, db: Session = Depends(get_db), user: User = Depends(require("gates.open"))):
        """Whether somebody saw this barrier open. Moves nothing."""
        from app.services.audit import write_audit

        gate = db.get(Gate, payload.gate_id)
        if gate is None:
            raise HTTPException(404, "Gate not found")
        try:
            setup_checklist.save_barrier_answer(db, gate, payload.side, payload.moved, user.username)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        write_audit(db, user, "gate.test", "gate", str(gate.id),
                    f"{payload.side.lower()} barrier {'seen opening' if payload.moved else 'did not open'} in a test")
        db.commit()
        return {"ok": True}

    return router
