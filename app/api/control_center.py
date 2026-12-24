"""Settings -> Integrations and Settings -> Advanced (app/services/control_center)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import oauth2_scheme, require
from app.services import step_up


class ControlUpdate(BaseModel):
    changes: dict[str, Any]
    confirmed: bool = False


class ControlTest(BaseModel):
    group: str
    to: str = ""


CHANNELS = {"sms": "sms", "email": "email", "webhook": "webhook"}


async def _print_test() -> dict[str, Any]:
    """A test ticket on the network printer, whichever printer the lanes use now."""
    from app.db import run_db, short_session
    from app.infrastructure.hardware.printers import EscPosPrinterAdapter
    from app.services.ticket_settings import sample_document

    def document():
        with short_session() as db:
            return sample_document(db)

    printed = await EscPosPrinterAdapter().print_receipt(await run_db(document))
    if printed.ok:
        return {"ok": True, "message": f"{printed.message}. Check that the ticket came out."}
    if printed.status == "NOT_CONFIGURED":
        return {"ok": False, "error": "Type the printer's address first and save."}
    return {"ok": False, "error": "The printer did not answer. Check its address, its cable and that it is switched on."}


def register() -> APIRouter:
    router = APIRouter()

    @router.get("/settings/control")
    def get_control(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        from app.services import control_center

        return control_center.view(db)

    @router.patch("/settings/control")
    def patch_control(payload: ControlUpdate, db: Session = Depends(get_db),
                      user: User = Depends(require("settings.manage")), token: str | None = Depends(oauth2_scheme)):
        from app.services import control_center
        from app.services.audit import key_change, write_audit

        if any(control_center.needs_password(name) for name in payload.changes):
            step_up.demand(db, token, user)
        before = control_center.in_force(db)
        try:
            changed = control_center.save(db, payload.changes, confirmed=payload.confirmed)
        except control_center.NeedsConfirmation as exc:
            raise HTTPException(409, "Please confirm. " + " ".join(exc.cautions)) from exc
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            db.rollback()
            raise HTTPException(500, "The settings file on this server could not be written. Nothing was changed.") from exc
        if changed:
            # Secret values are never written down, only their fingerprints.
            values = control_center.in_force(db)
            write_audit(db, user, "settings.control", "site", "advanced", ", ".join(
                f"{name} ({key_change(before[name], values[name])})" if control_center.is_secret(name)
                else f"{name}={values[name]}" for name in changed)[:2000])
            db.commit()
            protected = [name for name in changed if control_center.needs_password(name)]
            if protected:
                from app.services.owner_alerts import tell

                tell(db, user, "protected settings changed", protected)
        return {**control_center.view(db), "saved": changed}

    @router.post("/settings/control/test")
    async def test_control(payload: ControlTest, db: Session = Depends(get_db), user: User = Depends(require("settings.manage")),
                           token: str | None = Depends(oauth2_scheme)):
        import asyncio

        from app.services.alerts import send_test

        if payload.group == "ai":
            from app.services.ai_review import test_connection

            return await test_connection()
        if payload.group == "printer":
            return await _print_test()

        channel = CHANNELS.get(payload.group)
        if channel is None:
            raise HTTPException(400, "There is no test for this group.")
        # These send a message to whatever address was typed.
        await asyncio.to_thread(step_up.demand, db, token, user)
        step_up.limit(user, "test", step_up.TESTS_A_MINUTE)
        try:
            return await asyncio.to_thread(send_test, channel, payload.to)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    return router
