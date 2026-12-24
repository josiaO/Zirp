"""Settings -> Owner digest (app/services/digest.py). Every change needs the password again: the e-mail holds the site's money."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import require
from app.services import digest, step_up
from app.services.step_up import require_confirmed


class Recipient(BaseModel):
    to: str = Field(max_length=300)
    name: str = Field("", max_length=80)
    enabled: bool = True


class DigestUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily: bool | None = None
    weekly: bool | None = None
    time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int | None = Field(None, ge=0, le=6)
    recipients: list[Recipient] | None = None
    link: str | None = Field(None, max_length=200)


class Sample(BaseModel):
    to: str | None = Field(None, max_length=300)


def register() -> APIRouter:
    router = APIRouter()

    @router.get("/settings/digest")
    def get_digest(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        return digest.view(db)

    @router.patch("/settings/digest")
    def patch_digest(payload: DigestUpdate, db: Session = Depends(get_db), user: User = Depends(require_confirmed("settings.manage"))):
        from app.services.audit import write_audit
        from app.services.owner_alerts import tell

        before = digest.read(db)
        try:
            changed = digest.save(db, payload.model_dump(exclude_none=True))
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from exc
        if changed:
            db.commit()
            write_audit(db, user, "settings.digest", "site_setting", digest.KEY,
                        f"changed: {', '.join(changed)}; {len(digest.active(digest.read(db)))} recipients")
            db.commit()
            # Those who were removed hear about it too.
            tell(db, user, "owner digest changed", changed, also_to=[row for row in before["recipients"] if row.get("enabled", True)])
        return digest.view(db)

    @router.post("/settings/digest/sample")
    def sample(payload: Sample, db: Session = Depends(get_db), user: User = Depends(require_confirmed("settings.manage"))):
        from app.services.audit import write_audit

        step_up.limit(user, "test", step_up.TESTS_A_MINUTE)
        try:
            result = digest.send_sample(db, payload.to)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        write_audit(db, user, "settings.digest_sample", "site_setting", digest.KEY, "sent" if result["ok"] else "not sent")
        db.commit()
        return result

    return router
