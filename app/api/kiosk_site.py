"""Settings -> Kiosks, and what the kiosks collect from it (app/services/kiosk_site)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import require

from .module_routes import ModuleRoute


class KioskOptions(BaseModel):
    options: dict[str, Any]


def register() -> APIRouter:
    from app.services import kiosk_site as svc
    from app.services.audit import write_audit

    router = APIRouter(route_class=ModuleRoute)
    manage = require("settings.manage")

    def media(folder: str, name: str) -> FileResponse:
        path = svc.find(folder, name)
        if path is None:
            raise HTTPException(404, "No file has been uploaded for this one.")
        return FileResponse(path, media_type=svc.MEDIA_TYPES[path.suffix], filename=path.name, headers={"Cache-Control": "no-store"})

    @router.get("/kiosk/v1/site")
    def kiosk_site(db: Session = Depends(get_db), _: User = Depends(require("kiosk.lookup"))) -> dict[str, Any]:
        return svc.for_kiosk(db)

    @router.get("/kiosk/v1/site/media/{folder}/{name}")
    def kiosk_site_media(folder: str, name: str, _: User = Depends(require("kiosk.lookup"))):
        return media(folder, name)

    @router.get("/settings/kiosks")
    def get_kiosk_settings(db: Session = Depends(get_db), _: User = Depends(manage)) -> dict[str, Any]:
        return svc.for_desk(db)

    @router.put("/settings/kiosks")
    def put_kiosk_settings(payload: KioskOptions, db: Session = Depends(get_db), user: User = Depends(manage)) -> dict[str, Any]:
        try:
            changed = svc.save_options(db, payload.options)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if changed:
            write_audit(db, user, "settings.kiosks", "site", "kiosks", ", ".join(changed))
        return svc.for_desk(db)

    @router.get("/settings/kiosks/media/{folder}/{name}")
    def get_kiosk_media(folder: str, name: str, _: User = Depends(manage)):
        return media(folder, name)

    @router.post("/settings/kiosks/media/{folder}/{name}")
    def upload_kiosk_media(folder: str, name: str, file: UploadFile = File(...), db: Session = Depends(get_db),
                           user: User = Depends(manage)) -> dict[str, Any]:
        path = svc.save_file(folder, name, file.file.read(svc.MAX_BYTES + 1))
        write_audit(db, user, "settings.kiosk_voice", "site", f"{folder}/{name}", f"uploaded {path.name}")
        return svc.for_desk(db)

    @router.delete("/settings/kiosks/media/{folder}/{name}")
    def delete_kiosk_media(folder: str, name: str, db: Session = Depends(get_db), user: User = Depends(manage)) -> dict[str, Any]:
        if svc.delete_file(folder, name):
            write_audit(db, user, "settings.kiosk_voice", "site", f"{folder}/{name}", "removed")
        return svc.for_desk(db)

    return router
