"""What every number means: the one place where money and visits are counted.

The desk's Dashboard, the reports and their CSV files all call this module, so
the same day shows the same total everywhere. The definitions are those of
docs/architecture/manager-view-design.md.

* A period includes its start and not its end. Both are UTC moments; the
  caller works them out in site time.
* Test visits, test payments and cancelled entries (the car turned away before
  the barrier opened) never count.
* The database does the counting, in groups. Times are grouped in quarters of an
  hour, which every time zone's midnight falls on, and put in the site's hours
  or days here: that stays right on the day the clocks change.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable

from sqlalchemy import BigInteger, and_, case, func, or_, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.functions import FunctionElement

from app.domain.parking_engine import ENTRY_CANCELLED
from app.models import KioskDevice, ManualOpenEvent, ParkingSession, PaymentIntent, PaymentTransaction, User
from app.services.simulation import OPEN_STATUSES

SLOT_SECONDS = 900
CASH, MOBILE, CARD, BANK, OTHER = "Cash", "Mobile money", "Card", "Bank", "Other"
NO_OPERATOR = "No operator (phone or system)"
PARKING, SUBSCRIPTIONS = "PARKING", "SUBSCRIPTION"
_METHODS = {
    "CASH": CASH, "KIOSK_CASH": CASH, "OPERATOR_CASH": CASH, "KIOSK": CASH,
    "MOBILE_MONEY": MOBILE, "MOBILE": MOBILE, "CLICKPESA": MOBILE, "MOBILE_AT_OFFICE": MOBILE,
    "CARD": CARD, "BANK": BANK, "CHEQUE": BANK,
}
# Taken by hand or by a kiosk: a request that ends without money there is a driver who changed their mind.
_NOT_ONLINE = ("kiosk_manual", "kiosk_cash", "desk", "simulated")
_FAILED = ("FAILED", "CANCELLED", "EXPIRED", "MISMATCH")


class _epoch(FunctionElement):
    """Seconds since 1970, whole."""
    type = BigInteger()
    inherit_cache = True


@compiles(_epoch)
def _epoch_postgresql(element, compiler, **kw):
    return f"CAST(floor(extract(epoch FROM {compiler.process(element.clauses, **kw)})) AS BIGINT)"


@compiles(_epoch, "sqlite")
def _epoch_sqlite(element, compiler, **kw):
    return f"CAST(strftime('%s', {compiler.process(element.clauses, **kw)}) AS INTEGER)"


def slot_of(column):
    """The quarter of an hour a moment is in, to group by."""
    return _epoch(column).op("/")(SLOT_SECONDS)


def slot_time(slot: int) -> datetime:
    return datetime.fromtimestamp(int(slot) * SLOT_SECONDS, timezone.utc)


def bucket_of(edges: list[datetime]) -> Callable[[int], int | None]:
    """From a slot to the hour or day it is in. ``edges``: each one's start, and the end of the last."""
    marks = [edge.timestamp() for edge in edges]

    def find(slot: int) -> int | None:
        index = bisect_right(marks, int(slot) * SLOT_SECONDS) - 1
        return index if 0 <= index < len(marks) - 1 else None
    return find


def method_name(method: str | None) -> str:
    """The five names people see. Sold at the office (``DESK_CASH``) is still cash."""
    return _METHODS.get(str(method or "").strip().upper().removeprefix("DESK_"), OTHER)


# ------------------------------------------------------------------- money

@dataclass
class Sum:
    count: int = 0
    amount: Decimal = Decimal("0.00")

    def add(self, count: int, amount: Decimal) -> None:
        self.count += count
        self.amount += amount


@dataclass(frozen=True)
class _Row:
    slot: int
    method: str
    kind: str
    taker: str
    count: int
    amount: Decimal


class Takings:
    """The money collected in one period. Every split is made from the same rows, so each adds up to the total."""

    def __init__(self, rows: Iterable[_Row]) -> None:
        self.rows = list(rows)
        self.total = Sum()
        for row in self.rows:
            self.total.add(row.count, row.amount)

    def by(self, key: Callable[[_Row], Any]) -> dict[Any, Sum]:
        out: dict[Any, Sum] = {}
        for row in self.rows:
            out.setdefault(key(row), Sum()).add(row.count, row.amount)
        return out

    def by_method(self) -> dict[str, Sum]:
        found = self.by(lambda row: row.method)
        return dict(sorted(found.items(), key=lambda item: (-item[1].amount, item[0])))

    def by_taker(self) -> dict[str, Sum]:
        return dict(sorted(self.by(lambda row: row.taker).items()))

    def by_kind(self) -> dict[str, Sum]:
        return {PARKING: Sum(), SUBSCRIPTIONS: Sum(), **self.by(lambda row: row.kind)}


def counted_payments(start: datetime, end: datetime) -> tuple:
    """Collected: money a payment brought in, at the moment it was confirmed."""
    return (PaymentTransaction.status == "SUCCEEDED", PaymentTransaction.is_test.is_not(True),
            PaymentTransaction.confirmed_at >= start, PaymentTransaction.confirmed_at < end)


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def collected(db: Session, start: datetime, end: datetime) -> Sum:
    """Only the total, for a period that is compared with another."""
    count, amount = db.execute(
        select(func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount)).where(*counted_payments(start, end))
    ).one()
    return Sum(int(count or 0), _money(amount))


def takings(db: Session, start: datetime, end: datetime) -> Takings:
    slot = slot_of(PaymentTransaction.confirmed_at).label("slot")
    kind = PaymentTransaction.extra["kind"].as_string().label("kind")
    kiosk = case((PaymentTransaction.provider_id == "kiosk_cash",
                  func.coalesce(PaymentTransaction.extra["device_id"].as_string(), "")), else_=None).label("kiosk")
    found = db.execute(
        select(slot, PaymentTransaction.method, kind, PaymentTransaction.operator_id, kiosk,
               func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount))
        .where(*counted_payments(start, end))
        .group_by(slot, PaymentTransaction.method, kind, PaymentTransaction.operator_id, kiosk)
    ).all()
    people = dict(db.execute(select(User.id, User.username)).all()) if found else {}
    kiosks = dict(db.execute(select(KioskDevice.device_id, KioskDevice.name)).all()) if found else {}

    def taker(operator_id: int | None, device: str | None) -> str:
        if device is not None:
            return kiosks.get(device) or device or "Kiosk"
        return people.get(operator_id) or NO_OPERATOR

    return Takings(
        _Row(int(at), method_name(method), SUBSCRIPTIONS if what == SUBSCRIPTIONS else PARKING,
             taker(operator_id, device), int(count), _money(amount))
        for at, method, what, operator_id, device, count, amount in found
    )


def reversed_payments(db: Session, start: datetime, end: datetime) -> Sum:
    """Money the provider reported as taken back, by the time of that report. Not subtracted from ``collected``."""
    count, amount = db.execute(
        select(func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount)).where(
            PaymentTransaction.is_test.is_not(True),
            PaymentTransaction.reversed_at >= start, PaymentTransaction.reversed_at < end)
    ).one()
    return Sum(int(count or 0), _money(amount))


def failed_payments(db: Session, start: datetime, end: datetime) -> int:
    """Mobile prompts sent in the period that brought no money: refused, not answered in time, or a wrong amount."""
    return int(db.scalar(
        select(func.count(PaymentIntent.id)).where(
            PaymentIntent.status.in_(_FAILED), PaymentIntent.provider_id.not_in(_NOT_ONLINE),
            PaymentIntent.created_at >= start, PaymentIntent.created_at < end)
    ) or 0)


# ------------------------------------------------------------------ visits

_OPEN = ParkingSession.status.in_(tuple(sorted(OPEN_STATUSES)))
_REAL = (ParkingSession.simulated.is_not(True), ParkingSession.lifecycle != ENTRY_CANCELLED)
_KIND = func.upper(func.coalesce(func.nullif(ParkingSession.parker_kind, ""), "CASUAL"))
_CASUAL = _KIND == "CASUAL"
_OWES = ParkingSession.amount_due > ParkingSession.amount_paid
_NOT_PAID = and_(_CASUAL, or_(ParkingSession.status != "PAID", _OWES))


def entered(start: datetime, end: datetime) -> tuple:
    return (*_REAL, ParkingSession.entry_time >= start, ParkingSession.entry_time < end)


def left(start: datetime, end: datetime) -> tuple:
    return (*_REAL, ParkingSession.exit_time >= start, ParkingSession.exit_time < end)


def entries(db: Session, start: datetime, end: datetime) -> int:
    return int(db.scalar(select(func.count(ParkingSession.id)).where(*entered(start, end))) or 0)


@dataclass(frozen=True)
class Exits:
    count: int
    by_supervisor: int          # part of ``count``: closed by a person, the lane saw nobody leave
    free: int                   # casual, and the fee was zero
    unpaid: int                 # casual, and the fee was higher than what was paid
    unpaid_amount: Decimal
    average_stay: int | None    # seconds, without the visits a supervisor closed


def exits(db: Session, start: datetime, end: datetime) -> Exits:
    by_supervisor = ParkingSession.closed_by_supervisor.is_(True)
    stay = _epoch(ParkingSession.exit_time) - _epoch(ParkingSession.entry_time)
    unpaid = and_(_CASUAL, _OWES)

    def many(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

    count, closed, free, owing, amount, average = db.execute(
        select(func.count(ParkingSession.id), many(by_supervisor), many(and_(_CASUAL, ParkingSession.amount_due <= 0)),
               many(unpaid),
               func.sum(case((unpaid, ParkingSession.amount_due - ParkingSession.amount_paid), else_=0)),
               func.avg(case((and_(ParkingSession.closed_by_supervisor.is_not(True), stay >= 0), stay), else_=None)))
        .where(*left(start, end))
    ).one()
    return Exits(int(count or 0), int(closed), int(free), int(owing), _money(amount),
                 int(average) if average is not None else None)


@dataclass(frozen=True)
class Inside:
    count: int
    casual: int
    unpaid: int      # casual and not fully paid; the fee may not be fixed yet


def inside_now(db: Session) -> Inside:
    count, casual, unpaid = db.execute(
        select(func.count(ParkingSession.id), func.sum(case((_CASUAL, 1), else_=0)),
               func.sum(case((_NOT_PAID, 1), else_=0))).where(_OPEN, *_REAL)
    ).one()
    return Inside(int(count or 0), int(casual or 0), int(unpaid or 0))


@dataclass(frozen=True)
class Traffic:
    entries: list[int]
    exits: list[int]
    inside: list[int]           # at the end of each hour or day
    kinds: dict[str, int]       # entries by visitor kind, most first


def traffic(db: Session, edges: list[datetime]) -> Traffic:
    """Entries, exits and cars inside for each hour or day between ``edges``.

    A visit with no exit time that is no longer open was closed without a
    recorded exit: it counts as an entry, and not as inside for ever.
    """
    start, end = edges[0], edges[-1]
    size, find = len(edges) - 1, bucket_of(edges)
    came, gone, stayed = [0] * size, [0] * size, [0] * size
    kinds: dict[str, int] = {}
    slot, known = slot_of(ParkingSession.entry_time).label("slot"), or_(ParkingSession.exit_time.is_not(None), _OPEN).label("known")
    kind = _KIND.label("kind")
    for at, what, still_known, count in db.execute(
        select(slot, kind, known, func.count(ParkingSession.id)).where(*entered(start, end)).group_by(slot, kind, known)
    ).all():
        index = find(at)
        if index is None:
            continue
        came[index] += count
        kinds[what] = kinds.get(what, 0) + count
        if still_known:
            stayed[index] += count
    slot = slot_of(ParkingSession.exit_time).label("slot")
    for at, count in db.execute(
        select(slot, func.count(ParkingSession.id)).where(*left(start, end)).group_by(slot)
    ).all():
        index = find(at)
        if index is not None:
            gone[index] += count
    # Already inside when the period began: those that left after that moment, and those that never did.
    before = (*_REAL, ParkingSession.entry_time < start)
    now = sum(int(db.scalar(select(func.count(ParkingSession.id)).where(*before, *more)) or 0) for more in (
        (ParkingSession.exit_time >= start,), (ParkingSession.exit_time.is_(None), _OPEN)))
    inside = []
    for index in range(size):
        now += stayed[index] - gone[index]
        inside.append(now)
    return Traffic(came, gone, inside, dict(sorted(kinds.items(), key=lambda item: (-item[1], item[0]))))


def manual_opens(db: Session, start: datetime, end: datetime) -> int:
    """Openings that Zirp did not authorise itself."""
    return int(db.scalar(select(func.count(ManualOpenEvent.id)).where(
        ManualOpenEvent.created_at >= start, ManualOpenEvent.created_at < end)) or 0)


def edges(local_start: datetime, step: timedelta, count: int) -> list[datetime]:
    """The start of each hour or day of a period, by the site's clock, and the end of the last one."""
    return [(local_start + step * i).astimezone(timezone.utc) for i in range(count + 1)]
