"""Routes of the reports: lists with filters (app/services/reports_desk.py), the daily close and the month (site_reports.py)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Day
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.api.module_routes import ModuleRoute
from app.db import get_db
from app.models import User
from app.security import require_any, user_permissions
from app.services import reports_desk, site_reports
from app.services.cash_close import APPROVE

LARGEST_ID = 2**31 - 1
# They name what is expected of each person, so not everyone who reads a list of payments gets them.
SITE_REPORT_READERS = ("reports.view", APPROVE)
Form = Literal["json", "csv", "pdf"]


def _sees_plates(user: User) -> bool:
    """A Manager or an Owner reads the same figures without plates."""
    return bool(user_permissions(user) & {"*", *reports_desk.PLATE_READERS})


def _file(content: bytes | str, form: str, name: str) -> Response:
    kind = "application/pdf" if form == "pdf" else "text/csv; charset=utf-8"
    return Response(content, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}.{form}"', "Cache-Control": "no-store"})


def _site_report(make, form: Form):
    try:
        report = make()
    except site_reports.BadPeriod as exc:
        raise HTTPException(400, {"code": "bad_period", "message": str(exc)}) from exc
    except LookupError as exc:
        raise HTTPException(404, {"code": "site_not_found", "message": "There is no such site."}) from exc
    if form == "json":
        return site_reports.as_screen(report)
    if form == "csv":
        return _file(site_reports.as_csv(report), form, f"zirp-{report.file}")
    from app.services.report_pdf import as_pdf
    return _file(as_pdf(report), form, f"zirp-{report.file}")


@dataclass
class Asked:
    """The period and the filters of a list."""
    start: datetime | None = None
    end: datetime | None = None
    site: int | None = Query(None, ge=1, le=LARGEST_ID)
    gate: int | None = Query(None, ge=1, le=LARGEST_ID)
    taker: str | None = Query(None, max_length=20)
    method: str | None = Query(None, max_length=20)

    def summary(self, db: Session, user: User, **more) -> dict:
        try:
            return reports_desk.report_summary(db, self.start, self.end, plates=_sees_plates(user), site=self.site, gate=self.gate,
                                               taker=self.taker or None, method=self.method or None, **more)
        except reports_desk.UnknownChoice as exc:
            raise HTTPException(404, {"code": "unknown_filter", "message": str(exc)}) from exc


def register() -> APIRouter:
    router = APIRouter(route_class=ModuleRoute)
    reader, site_reader = require_any(*reports_desk.REPORT_READERS), require_any(*SITE_REPORT_READERS)

    def sheet_of(summary: dict, kind: str) -> dict:
        try:
            return reports_desk.report_by_id(summary, kind)
        except KeyError as exc:
            raise HTTPException(404, "Unknown report") from exc

    @router.get("/reports/options")
    def options(db: Session = Depends(get_db), user: User = Depends(reader)):
        """What the page can choose from: sites, gates, people and methods."""
        return reports_desk.options(db, site_reports=bool(user_permissions(user) & {"*", *SITE_REPORT_READERS}))

    @router.get("/reports/summary")
    def summary(asked: Asked = Depends(), db: Session = Depends(get_db), user: User = Depends(reader)):
        return asked.summary(db, user)

    @router.get("/reports/export.csv")
    def export_csv(kind: str = "payments", asked: Asked = Depends(), db: Session = Depends(get_db), user: User = Depends(reader)):
        sheet = sheet_of(asked.summary(db, user, payments_limit=reports_desk.FILE_PAYMENTS), kind)
        return _file(reports_desk.table_csv(sheet), "csv", f"smartpark-{sheet['id']}")

    @router.get("/reports/export.pdf")
    def export_pdf(kind: str = "overview", asked: Asked = Depends(), db: Session = Depends(get_db), user: User = Depends(reader)):
        from app.services.report_pdf import as_pdf
        found = asked.summary(db, user)
        return _file(as_pdf(reports_desk.as_report(db, found, sheet_of(found, kind))), "pdf", f"zirp-{kind.strip().lower()}")

    @router.get("/reports/payments.csv")
    def payments_csv(asked: Asked = Depends(), db: Session = Depends(get_db), user: User = Depends(reader)):
        return _file(reports_desk.report_csv(asked.summary(db, user, payments_limit=reports_desk.FILE_PAYMENTS)), "csv", "smartpark-payments")

    @router.get("/reports/daily-close")
    def daily_close(day: Day | None = None, site: int = Query(0, ge=0, le=LARGEST_ID, description="0: all sites"), format: Form = "json",
                    db: Session = Depends(get_db), _: User = Depends(site_reader)):
        return _site_report(lambda: site_reports.daily_close(db, day, site or None), format)

    @router.get("/reports/monthly")
    def monthly(month: str | None = Query(None, max_length=7), site: int = Query(0, ge=0, le=LARGEST_ID, description="0: all sites"), format: Form = "json",
                db: Session = Depends(get_db), _: User = Depends(site_reader)):
        return _site_report(lambda: site_reports.monthly(db, month, site or None), format)

    return router
