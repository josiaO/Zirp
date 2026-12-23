"""Settings -> Integrations: the status cards, and the internet address of the payment pages."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import require
from app.services import public_access, step_up
from app.services.step_up import require_confirmed


def register() -> APIRouter:
    router = APIRouter()

    @router.get("/api/public/reach/{question}")
    def reach(question: str):
        """Lets this server recognise itself behind its public address (public_access.run_check)."""
        answer = public_access.answer_to(question)
        if answer is None:
            raise HTTPException(404, "Not Found")
        return {"answer": answer}

    @router.get("/settings/integrations")
    def overview(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        from app.services.integrations_overview import cards

        return {"cards": cards(db)}

    @router.get("/settings/public-access")
    def get_access(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        return public_access.view(db)

    @router.post("/settings/public-access/check")
    def check_access(db: Session = Depends(get_db), user: User = Depends(require("settings.manage"))):
        step_up.limit(user, "test", step_up.TESTS_A_MINUTE)
        return {"result": public_access.check(db), **public_access.view(db)}

    @router.post("/settings/public-access/lock")
    def lock_access(request: Request, db: Session = Depends(get_db), user: User = Depends(require_confirmed("settings.manage"))):
        from app.services.audit import write_audit
        from app.services.owner_alerts import tell

        try:
            changed = public_access.lock(db, request.headers.get("host") or "")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, "The settings file on this server could not be written. Nothing was changed.") from exc
        if changed:
            write_audit(db, user, "settings.control", "site", "advanced", "public_ingress_hosts: public address limited to the payment pages")
            db.commit()
            tell(db, user, "protected settings changed", ["public_ingress_hosts"])
        return public_access.view(db)

    return router
