"""Printable parking, money, and plate-accuracy reports for a date range."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import (
    AuditLog,
    Gate,
    GateCommandRecord,
    KioskDevice,
    ParkingSession,
    PaymentTransaction,
    RegisteredVehicle,
    User,
)
from app.services import figures, manager_view
from app.services.kiosk_lookup import format_stay
from app.services.site_policy import as_site_local, as_site_utc, format_money, format_when, site_policy
from app.services.site_reports import Report, Section, safe_cell

# Staff who work with the cars themselves see plates in the reports.
PLATE_READERS = ("dashboard.view", "fees.view", "payments.view")
REPORT_READERS = (*PLATE_READERS, "reports.view")
METHODS = (figures.CASH, figures.MOBILE, figures.CARD, figures.BANK, figures.OTHER)

# Payments listed on a screen, and in a file.
SCREEN_PAYMENTS = 500
FILE_PAYMENTS = 200_000
HIDDEN = "Hidden"


def _aware(dt: datetime, policy: dict | None = None) -> datetime:
    if dt.tzinfo is None:
        return as_site_utc(dt, policy)
    return dt.astimezone(timezone.utc)


def default_range(now: datetime | None = None, policy: dict | None = None) -> tuple[datetime, datetime]:
    end_local = as_site_local(now or datetime.now(timezone.utc), policy)
    start_local = end_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return as_site_utc(start_local, policy), as_site_utc(end_local, policy)


def parse_range(start: datetime | None, end: datetime | None, policy: dict | None = None) -> tuple[datetime, datetime]:
    default_start, default_end = default_range(policy=policy)
    start_at = _aware(start, policy) if start else default_start
    end_at = _aware(end, policy) if end else default_end
    if end_at < start_at:
        start_at, end_at = end_at, start_at
    # A date-only end lands at midnight; include that whole day.
    if end and end.hour == 0 and end.minute == 0 and end.second == 0 and end.microsecond == 0:
        end_at = end_at + timedelta(days=1)
    return start_at, end_at


class UnknownChoice(ValueError):
    """A site, gate, person or method that does not exist."""


def _people(db: Session) -> list[dict]:
    """Everyone who can have taken money, as the filter names them. A kiosk's own account is not a person."""
    kiosks = db.execute(select(KioskDevice.id, KioskDevice.name, KioskDevice.device_id, KioskDevice.user_id)).all()
    machines = {user for _id, _name, _device, user in kiosks}
    people = db.execute(select(User.id, User.username).order_by(User.username)).all()
    return [*({"key": f"person:{number}", "name": name} for number, name in people if number not in machines),
            *({"key": f"kiosk:{number}", "name": name or device} for number, name, device, _user in kiosks),
            {"key": "nobody", "name": figures.NO_OPERATOR}]


def options(db: Session, *, site_reports: bool) -> dict:
    """What the report page can choose from. ``today`` is the site's day, not the visitor's."""
    policy, gates = site_policy(db), manager_view.gate_names(db)
    places = manager_view.sites(db)
    of_site = dict(db.execute(select(Gate.id, Gate.site_id)).all())
    return {
        "today": as_site_local(datetime.now(timezone.utc), policy).date().isoformat(),
        "sites": [{"id": row.id, "name": manager_view.site_name(row, policy)} for row in places],
        "gates": [{"id": number, "name": name, "site": of_site.get(number)} for number, name in sorted(gates.items(), key=lambda item: item[1])],
        "people": _people(db), "methods": list(METHODS), "site_reports": site_reports,
    }


def _chosen(db: Session, site: int | None, gate: int | None, taker: str | None, method: str | None) -> tuple[int | None, str]:
    """The site to keep to, and the filters in words."""
    places, words = manager_view.sites(db), []
    try:
        only = manager_view.only(places, site)
    except LookupError as exc:
        raise UnknownChoice("There is no such site.") from exc
    if only is not None:
        words.append(f"Site: {next(row.name for row in places if row.id == only)}")
    if gate is not None:
        name = manager_view.gate_names(db).get(gate)
        if name is None:
            raise UnknownChoice("There is no such gate.")
        words.append(f"Gate: {name}")
    if taker:
        name = next((row["name"] for row in _people(db) if row["key"] == taker), None)
        if name is None:
            raise UnknownChoice("There is no such person or kiosk.")
        words.append(f"Taken by: {name}")
    if method:
        if method not in METHODS:
            raise UnknownChoice("There is no such payment method.")
        words.append(f"Method: {method}")
    return only, " · ".join(words)


def report_summary(db: Session, start: datetime | None = None, end: datetime | None = None, *,
                   payments_limit: int = SCREEN_PAYMENTS, plates: bool = True, site: int | None = None, gate: int | None = None,
                   taker: str | None = None, method: str | None = None) -> dict:
    """Every total is counted by app/services/figures, as on the Dashboard.

    The list of payments is the newest ``payments_limit`` of them; the totals
    are of all. Without ``plates`` no plate leaves here, and neither does what
    people typed about a manual action, which may name one.

    ``site`` and ``gate`` narrow cars and money: a payment belongs to the gate
    its car came in by. ``taker`` and ``method`` narrow the money only.
    """
    policy = site_policy(db)
    start_at, end_at = parse_range(start, end, policy)
    currency = str(policy.get("currency") or "TZS")

    site, chosen = _chosen(db, site, gate, taker, method)
    more = figures.chosen(db, gate=gate, taker=taker, method=method)

    entries = figures.entries(db, start_at, end_at, site, gate=gate)
    left = figures.exits(db, start_at, end_at, site, gate=gate)
    inside = figures.inside_now(db, site, gate=gate)
    takings = figures.takings(db, start_at, end_at, site, more=more)
    collected = float(takings.total.amount)
    by_method = [{"method": name, "count": part.count, "amount": float(part.amount), "label": format_money(part.amount, policy)}
                 for name, part in takings.by_method().items()]
    subscriptions = takings.by_kind()[figures.SUBSCRIPTIONS]
    reversed_ = figures.reversed_payments(db, start_at, end_at, site, more=more)

    payments = [
        {
            "when": as_site_local(row.confirmed_at, policy).isoformat() if row.confirmed_at else "",
            "session_id": row.session_id,
            "method": row.method,
            "amount": float(row.amount or 0),
            "currency": row.currency or currency,
            "status": row.status,
        }
        for row in db.scalars(
            select(PaymentTransaction)
            .where(*figures.counted_payments(start_at, end_at, site), *more)
            .order_by(PaymentTransaction.id.desc())
            .limit(payments_limit)
        ).all()
    ]
    average_stay = left.average_stay

    day_totals: dict[str, figures.Sum] = {}
    for slot, part in takings.by(lambda row: row.slot).items():
        day = as_site_local(figures.slot_time(slot), policy).date().isoformat()
        day_totals.setdefault(day, figures.Sum()).add(part.count, part.amount)

    outstanding_rows = []
    for row in db.scalars(
        select(ParkingSession)
        .where(*figures.inside(site, gate))
        .order_by(ParkingSession.entry_time)
    ).all():
        due = float(row.amount_due or 0)
        paid = float(row.amount_paid or 0)
        remaining = max(0.0, due - paid)
        if row.parker_kind != "CASUAL" and remaining <= 0:
            continue
        start = row.entry_time
        if start and start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        seconds = int((datetime.now(timezone.utc) - start).total_seconds()) if start else 0
        outstanding_rows.append({
            "plate": row.plate,
            "kind": row.parker_kind or "CASUAL",
            "since": as_site_local(row.entry_time, policy).isoformat() if row.entry_time else "",
            "stay": format_stay(seconds),
            "due": due,
            "paid": paid,
            "remaining": remaining,
            "note": "Fee still open" if remaining > 0 else "Inside — fee not closed yet",
        })

    accuracy = _accuracy(db, start_at, end_at, site, gate)
    exceptions = _exceptions(db, start_at, end_at)
    unfiltered = "The filters do not apply to this list." if chosen else None
    cars_only = "Taken by and method apply to the money only." if taker or method else None
    counted = None if len(payments) == takings.total.count else (
        f"Only the newest {len(payments):,} of {takings.total.count:,} payments are listed. The totals are of all of them.")
    seasons = _seasons(db)
    if not plates:
        for row in (*outstanding_rows, *seasons):
            row["plate"] = HIDDEN
        for row in exceptions:
            row["detail"] = HIDDEN

    sections = [
        {
            "title": "Visits",
            "rows": [
                {"label": "Cars entered", "value": str(entries)},
                {"label": "Cars exited", "value": str(left.count)},
                {"label": "Still inside now", "value": str(inside.count)},
                {"label": "Casual visits still unpaid", "value": str(inside.unpaid)},
                {"label": "Average stay of cars that left", "value": format_stay(average_stay) if average_stay is not None else "—"},
                {"label": "Casual exits with no fee", "value": str(left.free)},
                {"label": "Casual exits not fully paid", "value": f"{left.unpaid} · {format_money(left.unpaid_amount, policy)}"},
                {"label": "Closed by a supervisor", "value": str(left.by_supervisor)},
            ],
        },
        {
            "title": "Money collected",
            "rows": [{"label": "Total", "value": format_money(collected, policy)}] + [
                {"label": item["method"], "value": f"{item['count']} payments · {item['label']}"}
                for item in by_method
            ] + [
                {"label": label, "value": f"{part.count} payments · {format_money(part.amount, policy)}"}
                for label, part in (("Subscriptions, part of the total", subscriptions),
                                    ("Taken back by the provider, not subtracted", reversed_)) if part.count
            ],
        },
        {
            "title": "Plate reading",
            "rows": accuracy["summary_rows"],
        },
    ]
    reports = [
        _sheet("overview", "Overview", [], [], sections, note=cars_only),
        _sheet("payments", "Payments", [
            {"key": "when", "label": "When"},
            {"key": "session_id", "label": "Session"},
            {"key": "method", "label": "Method"},
            {"key": "amount", "label": "Amount"},
            {"key": "currency", "label": "Currency"},
            {"key": "status", "label": "Status"},
        ], payments, note=counted),
        _sheet("outstanding", "Cars still inside or owing", [
            {"key": "plate", "label": "Plate"},
            {"key": "kind", "label": "Kind"},
            {"key": "since", "label": "Entered"},
            {"key": "stay", "label": "Time inside"},
            {"key": "due", "label": "Due"},
            {"key": "paid", "label": "Paid"},
            {"key": "remaining", "label": "Still to pay"},
            {"key": "note", "label": "Note"},
        ], outstanding_rows, note=cars_only),
        _sheet("daily", "Takings by day", [
            {"key": "day", "label": "Day"},
            {"key": "count", "label": "Payments"},
            {"key": "amount", "label": "Amount"},
        ], [
            {"day": day, "count": part.count, "amount": float(part.amount)}
            for day, part in sorted(day_totals.items())
        ]),
        _sheet("operators", "Cash by operator", [
            {"key": "operator", "label": "Operator"},
            {"key": "count", "label": "Payments"},
            {"key": "amount", "label": "Amount"},
        ], [
            {"operator": name, "count": part.count, "amount": float(part.amount)}
            for name, part in takings.by_taker().items()
        ]),
        _sheet("accuracy", "Plate reading accuracy", [
            {"key": "label", "label": "Measure"},
            {"key": "value", "label": "Value"},
        ], [{"label": row["label"], "value": row["value"]} for row in accuracy["summary_rows"]], note=cars_only),
        _sheet("exceptions", "Manual actions and plate corrections", [
            {"key": "when", "label": "When"},
            {"key": "action", "label": "Action"},
            {"key": "detail", "label": "Detail"},
        ], exceptions, note=unfiltered),
        _sheet("seasons", "Season and registered plates", [
            {"key": "plate", "label": "Plate"},
            {"key": "owner", "label": "Owner"},
            {"key": "plan", "label": "Plan"},
            {"key": "valid_from", "label": "Starts"},
            {"key": "valid_until", "label": "Ends"},
            {"key": "state", "label": "State"},
        ], seasons, note=unfiltered),
    ]
    for sheet in reports:
        sheet["filters"] = chosen
    return {
        "ok": True,
        "currency": currency,
        "filters": chosen,
        "period": f"{format_when(start_at, policy)} to {format_when(end_at, policy)}",
        "start": start_at.isoformat(),
        "end": end_at.isoformat(),
        "entries": entries,
        "exits": left.count,
        "still_inside": inside.count,
        "unpaid_casual": inside.unpaid,
        "average_stay_seconds": average_stay or 0,
        "collected": collected,
        "collected_label": format_money(collected, policy),
        "by_method": by_method,
        "payments": payments,
        "payments_total": takings.total.count,
        "sections": sections,
        "reports": reports,
        "accuracy": accuracy["rates"],
    }


def _sheet(report_id: str, title: str, columns: list[dict], rows: list[dict], sections: list | None = None,
           note: str | None = None) -> dict:
    return {
        "id": report_id,
        "title": title,
        "columns": columns,
        "rows": rows,
        "sections": sections or [],
        "note": note or "",
    }


def _accuracy(db: Session, start_at: datetime, end_at: datetime, site: int | None = None, gate: int | None = None) -> dict:
    found = figures.accuracy(db, start_at, end_at, site, gate=gate)
    reads, both, agreed, disagreed, corrected, held = (
        found.reads, found.paired, found.agreed, found.disagreed, found.corrected, found.held)
    agreement = f"{round(100 * agreed / both)}% of {both}" if both else "No paired reads in this period"
    correction = f"{corrected} of {reads}" if reads else "No reads in this period"
    rows = [
        {"label": "Camera reads stored", "value": str(reads)},
        {"label": "Native and local agreed", "value": agreement},
        {"label": "Reads that disagreed", "value": str(disagreed)},
        {"label": "Operator corrections", "value": correction},
        {"label": "Still waiting for a person to confirm", "value": str(held)},
    ]
    return {
        "summary_rows": rows,
        "rates": {
            "reads": reads,
            "paired": both,
            "agreed": agreed,
            "disagreed": disagreed,
            "corrected": corrected,
            "held": held,
        },
    }


def _exceptions(db: Session, start_at: datetime, end_at: datetime) -> list[dict]:
    rows = []
    for row in db.scalars(
        select(AuditLog)
        .where(
            AuditLog.created_at >= start_at,
            AuditLog.created_at < end_at,
            AuditLog.action.in_(("plate.correct", "barrier.open", "payments.create")),
        )
        .order_by(AuditLog.id.desc())
        .limit(300)
    ).all():
        rows.append({
            "when": row.created_at.isoformat() if row.created_at else "",
            "action": row.action,
            "detail": row.detail or row.target_id or "",
        })
    for row in db.scalars(
        select(GateCommandRecord)
        .where(
            GateCommandRecord.created_at >= start_at,
            GateCommandRecord.created_at < end_at,
            GateCommandRecord.automatic.is_(False),
        )
        .order_by(GateCommandRecord.id.desc())
        .limit(200)
    ).all():
        rows.append({
            "when": row.created_at.isoformat() if row.created_at else "",
            "action": "manual barrier",
            "detail": row.reason or row.message or "",
        })
    rows.sort(key=lambda item: item["when"], reverse=True)
    return rows[:300]


def _seasons(db: Session) -> list[dict]:
    now = datetime.now(timezone.utc)
    soon = now + timedelta(days=14)
    listed = []
    for row in db.scalars(
        select(RegisteredVehicle)
        .options(joinedload(RegisteredVehicle.plan))
        .order_by(RegisteredVehicle.plate)
    ).all():
        until = row.valid_until
        if until and until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if until is None:
            state = "No end date"
        elif until < now:
            state = "Expired"
        elif until <= soon:
            state = "Ends within 14 days"
        else:
            state = "Active"
        listed.append({
            "plate": row.plate,
            "owner": row.owner_name or "",
            "plan": row.plan.name if row.plan else "",
            "valid_from": row.valid_from.date().isoformat() if row.valid_from else "",
            "valid_until": until.date().isoformat() if until else "",
            "state": state,
        })
    return listed


def report_by_id(summary: dict, kind: str) -> dict:
    wanted = (kind or "payments").strip().lower()
    for report in summary.get("reports") or []:
        if report.get("id") == wanted:
            return report
    raise KeyError(wanted)


def table_csv(report: dict) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    if report.get("sections") and not report.get("columns"):
        writer.writerow(["section", "label", "value"])
        for section in report["sections"]:
            for row in section.get("rows") or []:
                writer.writerow([section.get("title") or "", safe_cell(row.get("label") or ""), row.get("value") or ""])
        writer.writerows([line] for line in (report.get("filters"), report.get("note")) if line)
        return buffer.getvalue()
    columns = report.get("columns") or []
    writer.writerow([column["label"] for column in columns])
    for row in report.get("rows") or []:
        writer.writerow([safe_cell(row.get(column["key"], "")) for column in columns])
    writer.writerows([line] for line in (report.get("filters"), report.get("note")) if line)
    return buffer.getvalue()


def as_report(db: Session, summary: dict, sheet: dict) -> Report:
    """One of these lists in the form the PDF is made from."""
    from decimal import Decimal

    policy = site_policy(db)
    cell = lambda value: Decimal(str(value)).quantize(Decimal("0.01")) if isinstance(value, float) else value  # noqa: E731
    parts = [Section(part["title"], ["", ""], [[row["label"], row["value"]] for row in part["rows"]]) for part in sheet["sections"]]
    if sheet["columns"]:
        parts.append(Section(sheet["title"], [column["label"] for column in sheet["columns"]],
                             [[cell(row.get(column["key"])) for column in sheet["columns"]] for row in sheet["rows"]]))
    parts[-1].note = sheet["note"]
    place = summary["period"] + (f" · {summary['filters']}" if summary["filters"] else "")
    return Report(sheet["id"], sheet["title"], str(policy.get("name") or "Parking"), place, sheet["id"],
                  format_when(datetime.now(timezone.utc), policy, zone=True), summary["currency"], parts)


def report_csv(summary: dict) -> str:
    return table_csv(report_by_id(summary, "payments"))
