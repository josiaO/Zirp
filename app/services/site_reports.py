"""The daily-close report and the monthly report, for a screen, a CSV file or a PDF.

Every number comes from app/services/figures, app/services/cash_close and the
Manager view, so a report says what the pages say. Here they are only put into
tables. A table that splits money or cars has a total row, and that row is
added up from the rows above it: tests/test_site_reports.py compares it with
the total of the whole period.

No plate and nothing that somebody typed is in these reports.
See docs/architecture/manager-view-design.md, "Reports".
"""

from __future__ import annotations

import csv
import io
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterator

from sqlalchemy.orm import Session

from app.models import CashClose, Subscription
from app.services import cash_close, figures, manager_view
from app.services.kiosk_lookup import format_stay
from app.services.site_policy import as_site_local, format_when, site_policy

NO_GATE = "No gate recorded"
VISITORS = {"CASUAL": "Casual", "SUBSCRIBER": "Subscriber", "VISITOR": "Visitor", "STAFF": "Staff"}


class Stay(int):
    """Seconds, shown as hours and minutes."""


@dataclass
class Section:
    title: str
    columns: list[str]
    rows: list[list[Any]]           # Decimal is money, Stay a duration, int a number, None nothing
    total: list[Any] | None = None
    note: str = ""


@dataclass
class Report:
    id: str
    title: str
    site: str
    period: str
    file: str                       # the file's name without its ending
    made: str
    currency: str
    sections: list[Section] = field(default_factory=list)


class BadPeriod(ValueError):
    """There is no such day or month, or it has not begun."""


def _total(rows: list[list[Any]], *, skip: tuple[int, ...] = ()) -> list[Any]:
    """The rows added up, under the word Total. Texts, durations and the ``skip`` columns stay empty."""
    out: list[Any] = ["Total"]
    for place in range(1, len(rows[0]) if rows else 0):
        values = [row[place] for row in rows if row[place] is not None]
        adds = place not in skip and values and all(isinstance(value, (int, Decimal)) and not isinstance(value, Stay) for value in values)
        out.append(sum(values[1:], values[0]) if adds else None)
    return out


def _split(title: str, first: str, rows: list[list[Any]], *more: str, note: str = "") -> Section:
    return Section(title, [first, *more], rows, _total(rows) if rows else None, note)


@contextmanager
def _one_moment(db: Session) -> Iterator[Session]:
    """All questions of one report see the database as it was at one moment.

    A payment stored while the report is made is then in every table or in none.
    """
    engine = db.get_bind()
    if engine.dialect.name != "postgresql":
        yield db
        return
    with Session(engine.engine.execution_options(isolation_level="REPEATABLE READ")) as snapshot:
        yield snapshot


# ------------------------------------------------------------------ periods

@dataclass(frozen=True)
class _Period:
    local_start: datetime
    days: int
    start: datetime
    end: datetime
    before: datetime                # the period to compare with: from here ...
    before_until: datetime          # ... to here, as far as this one has got
    running: bool


def _midnight(day: date, now: datetime, policy: dict[str, Any]) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=as_site_local(now, policy).tzinfo)


def _period(first: date, following: date, before: date, before_end: date, now: datetime, policy: dict[str, Any]) -> _Period:
    start, end, earlier, until = (_midnight(day, now, policy) for day in (first, following, before, before_end))
    local_now = as_site_local(now, policy)
    if start > local_now:
        raise BadPeriod("This period has not begun yet.")
    running = local_now < end
    if running:                     # a shorter month ends before the same day of this one
        until = min(earlier + (local_now - start), until)
    return _Period(start, (following - first).days, *(when.astimezone(timezone.utc) for when in (start, end, earlier, until)), running)


def _of_day(day: date | None, now: datetime, policy: dict[str, Any]) -> _Period:
    day = day or as_site_local(now, policy).date()
    try:
        week, one = day - timedelta(days=7), timedelta(days=1)
        return _period(day, day + one, week, week + one, now, policy)
    except OverflowError as exc:
        raise BadPeriod("There is no such day.") from exc


def _of_month(month: str | None, now: datetime, policy: dict[str, Any]) -> _Period:
    try:
        first = datetime.strptime(month or as_site_local(now, policy).strftime("%Y-%m"), "%Y-%m").date()
        return _period(first, (first + timedelta(days=32)).replace(day=1), (first - timedelta(days=1)).replace(day=1), first, now, policy)
    except BadPeriod:
        raise
    except (ValueError, OverflowError) as exc:
        raise BadPeriod("There is no such month.") from exc


# ------------------------------------------------------------------- tables

class _Maker:
    def __init__(self, db: Session, period: _Period, site: int | None, now: datetime, policy: dict[str, Any]) -> None:
        self.db, self.period, self.now, self.policy = db, period, now, policy
        self.places = manager_view.sites(db)
        self.only = manager_view.only(self.places, site)
        self.gates = manager_view.gate_names(db)
        self.words = manager_view.Words(policy, now)
        self.takings = figures.takings(db, period.start, period.end, self.only, gates=True)
        self.leaks = manager_view.leaks(db, self.words, {"start": period.start, "end": period.end}, self.only, self.gates)

    def site_name(self) -> str:
        shown = [manager_view.site_name(row, self.policy) for row in self.places if self.only is None or row.id == self.only]
        return shown[0] if len(shown) == 1 else "All sites"

    def glance(self, this: str, before: str) -> Section:
        db, site, p = self.db, self.only, self.period

        def column(start: datetime, end: datetime) -> list[Any]:
            money, left = figures.collected(db, start, end, site), figures.exits(db, start, end, site)
            back = figures.reversed_payments(db, start, end, site)
            return [money.amount, money.count, figures.entries(db, start, end, site), left.count, None if left.average_stay is None else Stay(left.average_stay),
                    left.free, left.unpaid, left.unpaid_amount, figures.manual_opens(db, start, end, site), figures.failed_payments(db, start, end, site),
                    back.count, back.amount]
        names = ["Money collected", "Payments", "Cars entered", "Cars exited", "Average stay", "Left with no fee", "Left without paying in full",
                 "Still owed by those", "Opened by hand", "Mobile payments that failed", "Payments taken back by the provider", "Amount taken back, not subtracted above"]
        now, then = column(p.start, p.end), column(p.before, p.before_until)
        return Section("At a glance", ["", this, before], [list(row) for row in zip(names, now, then)],
                       note="The period is still running. It is compared with the earlier one up to the same time." if p.running else "")

    def money(self) -> list[Section]:
        rows = lambda parts: [[str(name), part.count, part.amount] for name, part in  # noqa: E731
                              sorted(parts.items(), key=lambda item: (-item[1].amount, str(item[0]))) if part.count]
        gate = lambda row: "Subscriptions" if row.kind == figures.SUBSCRIPTIONS else self.gates.get(row.gate_id) or NO_GATE  # noqa: E731
        return [_split("Money by method", "Method", rows(self.takings.by_method()), "Payments", "Amount"),
                _split("Money by who took it", "Person or kiosk", rows(self.takings.by_taker()), "Payments", "Amount"),
                _split("Money by entry gate", "Gate", rows(self.takings.by(gate)), "Payments", "Amount",
                       note="Money belongs to the gate the car came in by.")]

    def cars(self) -> list[Section]:
        p = self.period
        gates = [[row["name"], row["entries"], row["exits"]] for row in manager_view.gate_traffic(self.db, p.start, p.end, self.only, self.gates)]
        kinds = [[VISITORS.get(kind, kind.replace("_", " ").capitalize()), count]
                 for kind, count in figures.visitors(self.db, p.start, p.end, self.only).items()]
        return [_split("Entries and exits by gate", "Gate", gates, "Entries", "Exits"), _split("Who parked", "Kind", kinds, "Entries")]

    def leak_tables(self) -> list[Section]:
        found = self.leaks
        gates = [[row["name"], row["free"], row["manual"], row["unpaid"]] for row in found["by_gate"]]
        people = [[row["name"], row["count"]] for row in found["by_person"]]
        return [_split("Cars that left without the money, by gate", "Gate", gates, "No fee", "Opened by hand", "Not paid in full"),
                _split("Opened by hand, by person", "Person", people, "Times")]

    def cash_taken(self) -> Section:
        rows = [[name, approved + waiting + open_, approved, waiting, open_] for name, (open_, waiting, approved) in
                figures.cash_by_close(self.db, self.period.start, self.period.end, self.only).items()]
        rows.sort(key=lambda row: (-row[1], row[0]))
        return _split("Cash taken, and where it stands now", "Person or kiosk", rows, "Taken", "Approved", "Waiting for approval", "Not counted",
                      note="Approved: this cash is in a daily close that a second person approved.")

    def closes(self) -> tuple[list[CashClose], set[int], set[int]]:
        return cash_close.between(self.db, self.period.start, self.period.end, self.only)


def _close_rows(maker: _Maker) -> Section:
    rows, valid, newest = maker.closes()
    name, people = cash_close.namer(maker.db)
    listed, counted = [], []
    for row in rows:
        waits = row.state == cash_close.COUNTED and row.id in newest
        status = ("Waiting for approval" if waits else "Approved") if row.id in valid else "Correction, waiting for approval" if waits else "Corrected"
        line = [name(row), row.payments_count, row.expected_amount, row.counted_amount, row.counted_amount - row.expected_amount, status,
                people.get(row.counted_by) or "", people.get(row.approved_by) or ""]
        listed.append(line)
        if row.id in valid:
            counted.append(line)
    return Section("Counts made on this day", ["Person or kiosk", "Payments", "Expected", "Counted", "Difference", "Status", "Counted by", "Approved by"],
                   listed, _total(counted) if counted else None,
                   note="A count covers all cash since the count before it, also of earlier days. The total leaves out counts that were corrected.")


def _close_sums(maker: _Maker) -> Section:
    rows, valid, _newest = maker.closes()
    name, _people = cash_close.namer(maker.db)
    sums: dict[str, list[Any]] = {}
    for row in rows:
        if row.id in valid:
            line = sums.setdefault(name(row), [0, Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), 0])
            for place, value in enumerate((1, row.expected_amount, row.counted_amount, row.counted_amount - row.expected_amount,
                                           int(row.state == cash_close.COUNTED))):
                line[place] += value
    return _split("Daily closes of the month", "Person or kiosk", [[who, *line] for who, line in sorted(sums.items())],
                  "Closes", "Expected", "Counted", "Difference", "Not approved yet")


def _day_rows(maker: _Maker) -> Section:
    db, p, site = maker.db, maker.period, maker.only
    edges = figures.edges(p.local_start, timedelta(days=1), p.days)
    find = figures.bucket_of(edges)
    money, count, stays = [Decimal("0.00")] * p.days, [0] * p.days, [[0, 0] for _ in range(p.days)]
    for slot, part in figures.takings(db, p.start, p.end, site).by(lambda row: row.slot).items():
        if (day := find(slot)) is not None:
            money[day] += part.amount
            count[day] += part.count
    for slot, (many, seconds) in figures.stays(db, p.start, p.end, site).items():
        if (day := find(slot)) is not None:
            stays[day][0] += many
            stays[day][1] += seconds
    traffic = figures.traffic(db, edges, site)
    today = as_site_local(maker.now, maker.policy).date()
    rows = []
    for index in range(p.days):
        day = (p.local_start + timedelta(days=index)).date()
        if day > today:
            break
        many, seconds = stays[index]
        rows.append([f"{day.isoformat()} {manager_view.WEEKDAYS[day.weekday()][:3]}", traffic.entries[index], traffic.exits[index],
                     Stay(seconds // many) if many else None, count[index], money[index]])
    return _split("Day by day", "Day", rows, "Entries", "Exits", "Average stay", "Payments", "Collected")


def _subscriptions(maker: _Maker) -> Section:
    p, sold = maker.period, maker.takings.by_kind()[figures.SUBSCRIPTIONS]
    count = lambda kind: figures.count(maker.db, Subscription, figures.subscriptions(kind, p.start, p.end, maker.now, maker.only))  # noqa: E731
    return Section("Subscriptions", ["", "Number", "Amount"], [
        ["Paid this month, part of the money collected", sold.count, sold.amount], ["New customers this month", count("new"), None],
        ["Active now", count("active"), None], ["Ending within 14 days", count("ending"), None],
        ["Ended in the last 30 days, not renewed", count("ended"), None]])


# ------------------------------------------------------------------ reports

def _report(maker: _Maker, kind: str, title: str, period: str, file: str, sections: list[Section]) -> Report:
    until = f", so far (until {format_when(maker.now, maker.policy)})" if maker.period.running else ""
    return Report(kind, title, maker.site_name(), period + until, file, format_when(maker.now, maker.policy, zone=True),
                  str(maker.policy.get("currency") or "TZS"), sections)


def daily_close(db: Session, day: date | None = None, site: int | None = None, now: datetime | None = None) -> Report:
    with _one_moment(db) as db:
        now, policy = now or datetime.now(timezone.utc), site_policy(db)
        maker = _Maker(db, _of_day(day, now, policy), site, now, policy)
        shown = maker.period.local_start.date()
        week = (shown - timedelta(days=7)).isoformat()
        return _report(maker, "daily-close", "Daily close", f"{manager_view.WEEKDAYS[shown.weekday()]} {shown.isoformat()}", f"daily-close-{shown.isoformat()}",
                       [maker.glance("This day", f"A week before ({week})"), *maker.money(), maker.cash_taken(), _close_rows(maker), *maker.cars(), *maker.leak_tables()])


def monthly(db: Session, month: str | None = None, site: int | None = None, now: datetime | None = None) -> Report:
    with _one_moment(db) as db:
        now, policy = now or datetime.now(timezone.utc), site_policy(db)
        maker = _Maker(db, _of_month(month, now, policy), site, now, policy)
        shown = maker.period.local_start
        return _report(maker, "monthly", "Monthly report", shown.strftime("%B %Y"), f"monthly-{shown:%Y-%m}",
                       [maker.glance("This month", "The month before"), _day_rows(maker), *maker.money(), maker.cash_taken(), _close_sums(maker), *maker.cars(),
                        *maker.leak_tables(), _subscriptions(maker)])


# -------------------------------------------------------------------- forms

def text_of(value: Any) -> str:
    """A cell for reading. Cents are shown where there are any, so a column adds up as it stands."""
    if value is None:
        return ""
    if isinstance(value, Stay):
        return format_stay(int(value))
    if isinstance(value, Decimal):
        return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"
    return f"{value:,}" if isinstance(value, int) else str(value)


def is_number(section: Section, place: int) -> bool:
    values = [row[place] for row in section.rows if row[place] is not None]
    return bool(values) and all(isinstance(value, (int, Decimal)) for value in values)


def as_screen(report: Report) -> dict[str, Any]:
    return {"id": report.id, "title": report.title, "site": report.site, "period": report.period, "made": report.made, "currency": report.currency,
            "sections": [{"title": part.title, "note": part.note,
                          "columns": [{"label": label, "number": is_number(part, place)} for place, label in enumerate(part.columns)],
                          "rows": [[text_of(value) for value in row] for row in part.rows],
                          "total": None if part.total is None else [text_of(value) for value in part.total]} for part in report.sections]}


def safe_cell(value: Any) -> Any:
    """A name that begins like a formula would run when a spreadsheet opens the file."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def as_csv(report: Report) -> bytes:
    """One file with every table, an empty line between them. Marked as UTF-8, so that Excel shows every name."""
    def cell(value: Any) -> Any:
        if isinstance(value, Stay):
            return format_stay(int(value))
        return "" if value is None else safe_cell(value)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows([[report.title, safe_cell(report.site)], ["Period", report.period], ["Made", report.made], ["Currency", report.currency]])
    for part in report.sections:
        writer.writerows([[], [part.title], part.columns, *([cell(value) for value in row] for row in part.rows)])
        if part.total is not None:
            writer.writerow([cell(value) for value in part.total])
        if part.note:
            writer.writerow([part.note])
    return buffer.getvalue().encode("utf-8-sig")
