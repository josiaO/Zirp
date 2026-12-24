"""What every number means: the one place where money and visits are counted.

The desk's Dashboard, the reports and their CSV files all call this module, so
the same day shows the same total everywhere. The definitions are those of
docs/architecture/manager-view-design.md.

* A period includes its start and not its end. Both are UTC moments; the
  caller works them out in site time.
* Test visits, test payments and cancelled entries (the car turned away before
  the barrier opened) never count.
* ``site`` keeps to one of the sites in this database; None is all of them.
  Money belongs to the site and the entry gate of its visit.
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

from sqlalchemy import BigInteger, Numeric, String, and_, case, cast, func, or_, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.functions import FunctionElement

from app.domain.parking_engine import ENTRY_CANCELLED
from app.domain.site import DEFAULT_SITE_ID
from app.domain.subscriptions import ACTIVE as SUBSCRIBED
from app.models import (AccessDecision, AuditLog, CashClose, CashClosePayment, Gate, GateCommandRecord, KioskDevice, ManualOpenEvent, ParkingSession, PaymentIntent, PaymentTransaction,
                        Subscription, User, VehicleCapture)
from app.models.cash import APPROVED as CLOSE_APPROVED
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
_CASH_CODES = tuple(prefix + code for code, name in _METHODS.items() if name == CASH for prefix in ("", "DESK_"))
UNUSUAL_PERCENT = 30
WAITING_AFTER = timedelta(minutes=15)
MISMATCH_KEPT = timedelta(days=30)
TYPICAL_FEE_DAYS, TYPICAL_FEE_VISITS = 30, 20
REPEAT_DAYS, REPEAT_TIMES = 30, 3
ENDING_WITHIN, ENDED_WITHIN = timedelta(days=14), timedelta(days=30)
CASH_WITHOUT_A_CLOSE = timedelta(days=30)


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
    gate_id: int | None = None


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


def _of_site(row, site: int | None, *, bought) -> tuple:
    """The payment (or prompt) of a visit, or else of a subscription, at this site. Anything else is the first site's."""
    if site is None:
        return ()
    # A visit of its own: the query around it may already have the visits in it.
    visits = aliased(ParkingSession)
    visit = select(visits.site_id).where(visits.id == row.session_id).correlate(row).scalar_subquery()
    account = select(func.min(Subscription.site_id)).where(bought == row.id).correlate(row).scalar_subquery()
    return (func.coalesce(visit, account, DEFAULT_SITE_ID) == site,)


def counted_payments(start: datetime, end: datetime, site: int | None = None) -> tuple:
    """Collected: money a payment brought in, at the moment it was confirmed."""
    return (PaymentTransaction.status == "SUCCEEDED", PaymentTransaction.is_test.is_not(True),
            PaymentTransaction.confirmed_at >= start, PaymentTransaction.confirmed_at < end,
            *_of_site(PaymentTransaction, site, bought=Subscription.transaction_id))


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def collected(db: Session, start: datetime, end: datetime, site: int | None = None) -> Sum:
    """Only the total, for a period that is compared with another."""
    count, amount = db.execute(
        select(func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount)).where(*counted_payments(start, end, site))
    ).one()
    return Sum(int(count or 0), _money(amount))


def chosen(db: Session, *, gate: int | None = None, taker: str | None = None, method: str | None = None) -> tuple:
    """Payments of one entry gate, one person or kiosk ("person:5", "kiosk:2", "nobody") and one of the five methods."""
    out: list[Any] = []
    if gate is not None:
        visits = aliased(ParkingSession)
        out.append(PaymentTransaction.session_id.in_(select(visits.id).where(func.coalesce(visits.entry_gate_id, visits.gate_id) == gate)))
    if taker:
        kind, _, number = taker.partition(":")
        in_kiosk = func.coalesce(PaymentTransaction.provider_id, "") == "kiosk_cash"
        if kind == "kiosk":
            out += [in_kiosk, PaymentTransaction.extra["device_id"].as_string() == (db.scalar(select(KioskDevice.device_id).where(KioskDevice.id == int(number))) or "")]
        else:
            out += [~in_kiosk, PaymentTransaction.operator_id.is_(None) if kind == "nobody" else PaymentTransaction.operator_id == int(number)]
    if method:
        written = func.upper(func.trim(func.coalesce(PaymentTransaction.method, "")))
        codes = [prefix + code for code, name in _METHODS.items() if method == OTHER or name == method for prefix in ("", "DESK_")]
        out.append(written.not_in(codes) if method == OTHER else written.in_(codes))
    return tuple(out)


def takings(db: Session, start: datetime, end: datetime, site: int | None = None, *, gates: bool = False, more: tuple = ()) -> Takings:
    """With ``gates`` each row has the gate its visit came in by (None without a visit) in place of its time. ``more``: see ``chosen``."""
    slot = (_GATE if gates else slot_of(PaymentTransaction.confirmed_at)).label("slot")
    kind = PaymentTransaction.extra["kind"].as_string().label("kind")
    kiosk = case((PaymentTransaction.provider_id == "kiosk_cash",
                  func.coalesce(PaymentTransaction.extra["device_id"].as_string(), "")), else_=None).label("kiosk")
    groups = [slot, PaymentTransaction.method, kind, PaymentTransaction.operator_id, kiosk]
    query = select(func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount), *groups)
    if gates:
        query = query.outerjoin(ParkingSession, ParkingSession.id == PaymentTransaction.session_id)
    found = db.execute(query.where(*counted_payments(start, end, site), *more).group_by(*groups)).all()
    taker = _takers(db)
    return Takings(
        _Row(0 if gates else int(at), method_name(method), SUBSCRIPTIONS if what == SUBSCRIPTIONS else PARKING,
             taker(operator_id, device), int(count), _money(amount), at if gates else None)
        for count, amount, at, method, what, operator_id, device in found
    )


def _takers(db: Session) -> Callable[[int | None, str | None], str]:
    people = dict(db.execute(select(User.id, User.username)).all())
    kiosks = dict(db.execute(select(KioskDevice.device_id, KioskDevice.name)).all())

    def name(operator_id: int | None, device: str | None) -> str:
        """The kiosk for its own cash, else the person who was signed in."""
        if device is not None:
            return kiosks.get(device) or device or "Kiosk"
        return people.get(operator_id) or NO_OPERATOR
    return name


def cash_by_close(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    """The cash collected in a period by who took it: not counted, counted and waiting, in an approved close.

    A correction keeps the payments with the first count, so any approved row of the chain makes them approved.
    """
    approved = select(func.coalesce(CashClose.root_id, CashClose.id)).where(CashClose.state == CLOSE_APPROVED)
    state = case((CashClosePayment.close_id.is_(None), 0), (CashClosePayment.close_id.in_(approved), 2), else_=1).label("state")
    kiosk = case((_IN_KIOSK, func.coalesce(PaymentTransaction.extra["device_id"].as_string(), "")), else_=None).label("kiosk")
    name, found = _takers(db), {}
    for person, device, place, amount in db.execute(
            select(PaymentTransaction.operator_id, kiosk, state, func.sum(PaymentTransaction.amount))
            .outerjoin(CashClosePayment, CashClosePayment.transaction_id == PaymentTransaction.id)
            .where(*counted_payments(start, end, site), _IS_CASH).group_by(PaymentTransaction.operator_id, kiosk, state)).all():
        found.setdefault(name(person, device), [Decimal("0.00")] * 3)[place] += _money(amount)
    return {who: tuple(parts) for who, parts in found.items()}


def taken_back(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (PaymentTransaction.is_test.is_not(True),
            PaymentTransaction.reversed_at >= start, PaymentTransaction.reversed_at < end,
            *_of_site(PaymentTransaction, site, bought=Subscription.transaction_id))


def reversed_payments(db: Session, start: datetime, end: datetime, site: int | None = None, *, more: tuple = ()) -> Sum:
    """Money the provider reported as taken back, by the time of that report. Not subtracted from ``collected``."""
    count, amount = db.execute(
        select(func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount)).where(*taken_back(start, end, site), *more)
    ).one()
    return Sum(int(count or 0), _money(amount))


def failed(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (PaymentIntent.status.in_(_FAILED), PaymentIntent.provider_id.not_in(_NOT_ONLINE),
            PaymentIntent.created_at >= start, PaymentIntent.created_at < end,
            *_of_site(PaymentIntent, site, bought=Subscription.intent_id))


def failed_payments(db: Session, start: datetime, end: datetime, site: int | None = None) -> int:
    """Mobile prompts sent in the period that brought no money: refused, not answered in time, or a wrong amount."""
    return int(db.scalar(select(func.count(PaymentIntent.id)).where(*failed(start, end, site))) or 0)


def waiting(db: Session, now: datetime, site: int | None = None) -> tuple:
    """Payments a person has to look at: a mobile prompt still open after a quarter of an hour, an amount that did not
    match in the last 30 days (nothing closes those), and the kiosk cash cases."""
    from app.services.kiosk_cash import list_exceptions

    online = PaymentIntent.provider_id.not_in(_NOT_ONLINE)
    cases = [case_["id"] for case_ in list_exceptions(db)]
    return (or_(and_(online, PaymentIntent.status == "PENDING", PaymentIntent.created_at < now - WAITING_AFTER),
                and_(online, PaymentIntent.status == "MISMATCH", PaymentIntent.created_at >= now - MISMATCH_KEPT),
                PaymentIntent.id.in_(cases)),
            *_of_site(PaymentIntent, site, bought=Subscription.intent_id))


def money_by_slot(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[int, tuple[Decimal, Decimal]]:
    """Only the amounts, for a long line: all of it, and the part that is not subscriptions."""
    slot = slot_of(PaymentTransaction.confirmed_at).label("slot")
    parking = case((func.coalesce(PaymentTransaction.extra["kind"].as_string(), "") != SUBSCRIPTIONS, PaymentTransaction.amount), else_=0)
    return {int(at): (_money(amount), _money(without)) for at, amount, without in db.execute(
        select(slot, func.sum(PaymentTransaction.amount), func.sum(parking))
        .where(*counted_payments(start, end, site)).group_by(slot)).all()}


def usual(before: list[Any]) -> Any | None:
    """The usual figure for a weekday: the average of the same weekday in the four weeks before. None if one has no data."""
    return sum(before) / 4 if len(before) == 4 and all(value > 0 for value in before) else None


def unusual_days(days: list[Any], finished: int) -> list[bool]:
    """Which of ``days`` (the oldest first) are more than 30% away from their usual weekday. Only finished days can be."""
    marks = []
    for index, value in enumerate(days):
        normal = usual([days[index - 7 * week] for week in range(1, 5)]) if 28 <= index < finished else None
        marks.append(normal is not None and abs(value - normal) * 100 > normal * UNUSUAL_PERCENT)
    return marks


@dataclass(frozen=True)
class Held:
    """Cash one person or kiosk took and no approved close covers yet."""
    name: str
    amount: Decimal
    count: int                  # payments nobody has counted yet
    since: datetime             # the last count, or the oldest day looked at
    counted: bool               # there was a count before
    waiting: Decimal = Decimal("0.00")      # part of ``amount``: counted, and not approved yet
    user_id: int | None = None
    kiosk_id: int | None = None

    @property
    def uncounted(self) -> Decimal:
        return self.amount - self.waiting


@dataclass(frozen=True)
class Uncounted:
    """The payments the next close of one person or kiosk will cover."""
    payments: list[int]
    amount: Decimal
    change: Decimal
    since: datetime


_IS_CASH = func.upper(func.trim(PaymentTransaction.method)).in_(_CASH_CODES)
_IN_KIOSK = PaymentTransaction.provider_id == "kiosk_cash"
_NOT_COUNTED = ~select(CashClosePayment.close_id).where(CashClosePayment.transaction_id == PaymentTransaction.id).exists()
# A kiosk keeps the whole note, and the attendant gives the change out of their own float.
_NOTE = func.coalesce(cast(PaymentTransaction.extra["note_value"].as_string(), Numeric(14, 2)), PaymentTransaction.amount)
_CHANGE = func.coalesce(cast(PaymentTransaction.extra["change_due"].as_string(), Numeric(14, 2)), 0)


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _last_counts(db: Session, site: int | None) -> dict[tuple[int | None, int | None], tuple[datetime, datetime]]:
    """For everyone who was counted before: the last count, and from when to look for payments it did not have.

    A day further back than the count, for a payment that was stored while the
    count ran; what is in a close already is left out by its row there.
    """
    found = {}
    for person, kiosk, last, first, rows, starts in db.execute(
            select(CashClose.user_id, CashClose.kiosk_device_id, func.max(CashClose.closed_at), func.min(CashClose.period_start),
                   func.count(CashClose.id), func.count(CashClose.period_start))
            .where(CashClose.root_id.is_(None), *(() if site is None else (CashClose.site_id == site,)))
            .group_by(CashClose.user_id, CashClose.kiosk_device_id)).all():
        look = _aware(last) - timedelta(days=1)
        found[person, kiosk] = _aware(last), max(look, _aware(first)) if starts == rows else look
    return found


def _taken_by(person: int | None, device: str | None) -> tuple:
    if device is not None:
        return _IN_KIOSK, PaymentTransaction.extra["device_id"].as_string() == device
    return _IS_CASH, ~_IN_KIOSK, PaymentTransaction.operator_id.is_(None) if person is None else PaymentTransaction.operator_id == person


def uncounted(db: Session, now: datetime, *, person: int | None = None, kiosk: int | None = None, site: int | None = None) -> Uncounted:
    device = None if kiosk is None else db.scalar(select(KioskDevice.device_id).where(KioskDevice.id == kiosk)) or ""
    never = now - CASH_WITHOUT_A_CLOSE
    last, look = _last_counts(db, site).get((person, kiosk), (never, never))
    rows = db.execute(select(PaymentTransaction.id, _NOTE if kiosk else PaymentTransaction.amount, _CHANGE).where(
        *counted_payments(look, now, site), *_taken_by(person, device), _NOT_COUNTED).order_by(PaymentTransaction.id)).all()
    return Uncounted([number for number, _a, _c in rows], _money(sum((_money(amount) for _n, amount, _c in rows), Decimal(0))),
                     _money(sum((_money(change) for _n, _a, change in rows), Decimal(0))) if kiosk else Decimal("0.00"), last)


def cash_held(db: Session, now: datetime, site: int | None = None) -> list[Held]:
    """Cash at risk: taken since that person's or kiosk's last approved close, the most first.

    Whoever was never counted is shown with the last 30 days.
    """
    never, last = now - CASH_WITHOUT_A_CLOSE, _last_counts(db, site)
    approved = aliased(CashClose)
    waiting = {(person, kiosk): _money(amount) for person, kiosk, amount in db.execute(
        select(CashClose.user_id, CashClose.kiosk_device_id, func.sum(CashClose.expected_amount))
        .where(CashClose.root_id.is_(None), CashClose.state != CLOSE_APPROVED, *(() if site is None else (CashClose.site_id == site,)),
               ~select(approved.id).where(approved.root_id == CashClose.id, approved.state == CLOSE_APPROVED).exists())
        .group_by(CashClose.user_id, CashClose.kiosk_device_id)).all()}
    total = lambda note: select(func.count(PaymentTransaction.id), func.sum(note))  # noqa: E731
    found: dict[tuple[int | None, int | None], tuple[int, Decimal]] = {}
    people = [person for person, kiosk in last if kiosk is None]
    # Those who were never counted, in one go.
    counted_one = PaymentTransaction.operator_id.in_([person for person in people if person is not None])
    others = [or_(~counted_one, PaymentTransaction.operator_id.is_(None))] + ([PaymentTransaction.operator_id.is_not(None)] if None in people else [])
    for person, count, amount in db.execute(
            select(PaymentTransaction.operator_id, func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount))
            .where(*counted_payments(never, now, site), _IS_CASH, ~_IN_KIOSK, *others).group_by(PaymentTransaction.operator_id)).all():
        found[person, None] = int(count), _money(amount)
    for person in people:
        count, amount = db.execute(total(PaymentTransaction.amount).where(
            *counted_payments(last[person, None][1], now, site), *_taken_by(person, None), _NOT_COUNTED)).one()
        found[person, None] = int(count or 0), _money(amount)
    kiosks = {row.id: row for row in db.scalars(select(KioskDevice))}
    for number, row in kiosks.items():
        count, amount = db.execute(total(_NOTE).where(
            *counted_payments(last.get((None, number), (never, never))[1], now, site), *_taken_by(None, row.device_id), _NOT_COUNTED)).one()
        found[None, number] = int(count or 0), _money(amount)
    names = dict(db.execute(select(User.id, User.username)).all())
    held = []
    for (person, kiosk), (count, amount) in found.items():
        open_count = waiting.get((person, kiosk), Decimal("0.00"))
        name = (kiosks[kiosk].name or kiosks[kiosk].device_id) if kiosk else names.get(person) or NO_OPERATOR
        since = last.get((person, kiosk))
        held.append(Held(name, amount + open_count, count, since[0] if since else never, since is not None, open_count, person, kiosk))
    return sorted((row for row in held if row.count or row.waiting), key=lambda row: (-row.amount, row.name))


# ------------------------------------------------------------------ visits

_OPEN = ParkingSession.status.in_(tuple(sorted(OPEN_STATUSES)))
_REAL = (ParkingSession.simulated.is_not(True), ParkingSession.lifecycle != ENTRY_CANCELLED)
_KIND = func.upper(func.coalesce(func.nullif(ParkingSession.parker_kind, ""), "CASUAL"))
_CASUAL = _KIND == "CASUAL"
_OWES = ParkingSession.amount_due > ParkingSession.amount_paid
_NOT_PAID = and_(_CASUAL, or_(ParkingSession.status != "PAID", _OWES))
_GATE = func.coalesce(ParkingSession.entry_gate_id, ParkingSession.gate_id)
_EXIT_GATE = func.coalesce(ParkingSession.exit_gate_id, ParkingSession.gate_id)
_FREE = and_(_CASUAL, ParkingSession.amount_due <= 0)
_UNPAID = and_(_CASUAL, _OWES)
_STAY = _epoch(ParkingSession.exit_time) - _epoch(ParkingSession.entry_time)


def _visits_of(site: int | None, gate: int | None = None, passed=None) -> tuple:
    """``passed``: which gate is meant, the one of the entry unless told otherwise."""
    return (*(() if site is None else (ParkingSession.site_id == site,)),
            *(() if gate is None else ((_GATE if passed is None else passed) == gate,)))


def entered(start: datetime, end: datetime, site: int | None = None, gate: int | None = None) -> tuple:
    return (*_REAL, ParkingSession.entry_time >= start, ParkingSession.entry_time < end, *_visits_of(site, gate))


def left(start: datetime, end: datetime, site: int | None = None, gate: int | None = None) -> tuple:
    return (*_REAL, ParkingSession.exit_time >= start, ParkingSession.exit_time < end, *_visits_of(site, gate, _EXIT_GATE))


def left_free(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (*left(start, end, site), _FREE)


def left_unpaid(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (*left(start, end, site), _UNPAID)


def inside(site: int | None = None, gate: int | None = None) -> tuple:
    return (_OPEN, *_REAL, *_visits_of(site, gate))


def inside_unpaid(site: int | None = None) -> tuple:
    return (*inside(site), _NOT_PAID)


def no_exit(now: datetime, hours: int, site: int | None = None) -> tuple:
    """Entry without exit: casual, and inside longer than the site's own limit."""
    return (*inside(site), _CASUAL, ParkingSession.entry_time < now - timedelta(hours=hours))


def entries(db: Session, start: datetime, end: datetime, site: int | None = None, *, casual: bool = False, gate: int | None = None) -> int:
    return int(db.scalar(select(func.count(ParkingSession.id)).where(*entered(start, end, site, gate), *([_CASUAL] if casual else []))) or 0)


@dataclass(frozen=True)
class Exits:
    count: int
    by_supervisor: int          # part of ``count``: closed by a person, the lane saw nobody leave
    free: int                   # casual, and the fee was zero
    unpaid: int                 # casual, and the fee was higher than what was paid
    unpaid_amount: Decimal
    average_stay: int | None    # seconds, without the visits a supervisor closed


def exits(db: Session, start: datetime, end: datetime, site: int | None = None, *, gate: int | None = None) -> Exits:
    by_supervisor, stay, unpaid = ParkingSession.closed_by_supervisor.is_(True), _STAY, _UNPAID

    def many(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

    count, closed, free, owing, amount, average = db.execute(
        select(func.count(ParkingSession.id), many(by_supervisor), many(_FREE),
               many(unpaid),
               func.sum(case((unpaid, ParkingSession.amount_due - ParkingSession.amount_paid), else_=0)),
               func.avg(case((and_(ParkingSession.closed_by_supervisor.is_not(True), stay >= 0), stay), else_=None)))
        .where(*left(start, end, site, gate))
    ).one()
    return Exits(int(count or 0), int(closed), int(free), int(owing), _money(amount),
                 int(average) if average is not None else None)


@dataclass(frozen=True)
class Inside:
    count: int
    casual: int
    unpaid: int      # casual and not fully paid; the fee may not be fixed yet


def inside_now(db: Session, site: int | None = None, *, gate: int | None = None) -> Inside:
    count, casual, unpaid = db.execute(
        select(func.count(ParkingSession.id), func.sum(case((_CASUAL, 1), else_=0)),
               func.sum(case((_NOT_PAID, 1), else_=0))).where(*inside(site, gate))
    ).one()
    return Inside(int(count or 0), int(casual or 0), int(unpaid or 0))


@dataclass(frozen=True)
class Traffic:
    entries: list[int]
    exits: list[int]
    inside: list[int]           # at the end of each hour or day
    kinds: dict[str, int]       # entries by visitor kind, most first
    casual: list[int]           # part of ``entries``


def traffic(db: Session, edges: list[datetime], site: int | None = None) -> Traffic:
    """Entries, exits and cars inside for each hour or day between ``edges``.

    A visit with no exit time that is no longer open was closed without a
    recorded exit: it counts as an entry, and not as inside for ever.
    """
    start, end = edges[0], edges[-1]
    size, find = len(edges) - 1, bucket_of(edges)
    came, gone, stayed, casual = [0] * size, [0] * size, [0] * size, [0] * size
    kinds: dict[str, int] = {}
    slot, known = slot_of(ParkingSession.entry_time).label("slot"), or_(ParkingSession.exit_time.is_not(None), _OPEN).label("known")
    kind = _KIND.label("kind")
    for at, what, still_known, count in db.execute(
        select(slot, kind, known, func.count(ParkingSession.id)).where(*entered(start, end, site)).group_by(slot, kind, known)
    ).all():
        index = find(at)
        if index is None:
            continue
        came[index] += count
        kinds[what] = kinds.get(what, 0) + count
        if what == "CASUAL":
            casual[index] += count
        if still_known:
            stayed[index] += count
    slot = slot_of(ParkingSession.exit_time).label("slot")
    for at, count in db.execute(
        select(slot, func.count(ParkingSession.id)).where(*left(start, end, site)).group_by(slot)
    ).all():
        index = find(at)
        if index is not None:
            gone[index] += count
    # Already inside when the period began: those that left after that moment, and those that never did.
    before = (*_REAL, ParkingSession.entry_time < start, *_visits_of(site))
    now = sum(int(db.scalar(select(func.count(ParkingSession.id)).where(*before, *more)) or 0) for more in (
        (ParkingSession.exit_time >= start,), (ParkingSession.exit_time.is_(None), _OPEN)))
    present = []
    for index in range(size):
        now += stayed[index] - gone[index]
        present.append(now)
    return Traffic(came, gone, present, dict(sorted(kinds.items(), key=lambda item: (-item[1], item[0]))), casual)


def visitors(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[str, int]:
    """Entries by visitor kind, most first."""
    kind = _KIND.label("kind")
    found = db.execute(select(kind, func.count(ParkingSession.id)).where(*entered(start, end, site)).group_by(kind)).all()
    return dict(sorted(((what, int(count)) for what, count in found), key=lambda item: (-item[1], item[0])))


def by_gate(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[int | None, tuple[int, int]]:
    """Entries by the gate a car came in by, and exits by the gate it left by. None: no gate was recorded."""
    found: dict[int | None, list[int]] = {}
    for place, gate, conditions in ((0, _GATE, entered(start, end, site)), (1, _EXIT_GATE, left(start, end, site))):
        for number, count in db.execute(select(gate, func.count(ParkingSession.id)).where(*conditions).group_by(gate)).all():
            found.setdefault(number, [0, 0])[place] = int(count)
    return {number: (came, gone) for number, (came, gone) in found.items()}


def decisions(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[str, int]:
    """What the gates decided, and the barrier commands that failed."""
    here = lambda model: () if site is None else (model.gate_id.in_(select(Gate.id).where(Gate.site_id == site)),)  # noqa: E731
    out = {"opened_automatically": 0, "opened_by_operator": 0, "held": 0}
    for opened, automatic, count in db.execute(
        select(AccessDecision.barrier_opened, AccessDecision.automatic, func.count(AccessDecision.id))
        .where(AccessDecision.created_at >= start, AccessDecision.created_at < end, *here(AccessDecision))
        .group_by(AccessDecision.barrier_opened, AccessDecision.automatic)).all():
        out[("opened_automatically" if automatic else "opened_by_operator") if opened else "held"] += int(count)
    failed_commands = db.scalar(select(func.count(GateCommandRecord.id)).where(
        GateCommandRecord.created_at >= start, GateCommandRecord.created_at < end, GateCommandRecord.dry_run.is_(False),
        GateCommandRecord.ok.is_not(True), GateCommandRecord.state != "ACCEPTED", *here(GateCommandRecord)))
    return {**out, "commands_failed": int(failed_commands or 0)}


def stays(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[int, tuple[int, int]]:
    """By quarter of an hour of the exit: how many stays, and their seconds together. Without the supervisor's closes."""
    slot = slot_of(ParkingSession.exit_time).label("slot")
    return {int(at): (int(count), int(seconds or 0)) for at, count, seconds in db.execute(
        select(slot, func.count(ParkingSession.id), func.sum(_STAY))
        .where(*left(start, end, site), ParkingSession.closed_by_supervisor.is_not(True), _STAY >= 0).group_by(slot)).all()}


# ------------------------------------------------------------ where money could leak

def opened_by_hand(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (ManualOpenEvent.created_at >= start, ManualOpenEvent.created_at < end,
            *(() if site is None else (ManualOpenEvent.site_id == site,)))


def manual_opens(db: Session, start: datetime, end: datetime, site: int | None = None) -> int:
    """Openings that Zirp did not authorise itself."""
    return int(db.scalar(select(func.count(ManualOpenEvent.id)).where(*opened_by_hand(start, end, site))) or 0)


@dataclass(frozen=True)
class Leak:
    """One way out without (all of) the money, counted once and split by who, gate and hour."""
    slot: int
    gate_id: int | None
    who: str
    reason: str
    count: int
    amount: Decimal             # known money: owed at that moment
    unknown: int                # part of ``count``: nobody knows what was owed


def opened_by_hand_split(db: Session, start: datetime, end: datetime, site: int | None = None) -> list[Leak]:
    slot = slot_of(ManualOpenEvent.created_at).label("slot")
    who = [slot, ManualOpenEvent.gate_id, ManualOpenEvent.operator_name, ManualOpenEvent.source, ManualOpenEvent.reason]
    return [
        Leak(int(at), gate, name or "", f"{source}\n{reason}", int(count), _money(owed), int(unknown))
        for at, gate, name, source, reason, count, owed, unknown in db.execute(
            select(*who, func.count(ManualOpenEvent.id), func.sum(ManualOpenEvent.amount_owed),
                   func.sum(case((ManualOpenEvent.session_id.is_(None), 1), else_=0)))
            .where(*opened_by_hand(start, end, site)).group_by(*who)).all()]


def left_split(db: Session, start: datetime, end: datetime, site: int | None = None, *, free_seconds: int = 0) -> tuple[list[Leak], list[Leak]]:
    """``left_free`` and ``left_unpaid`` by gate and hour, in one reading. ``unknown``: stayed longer than the free time, yet no fee."""
    slot, free = slot_of(ParkingSession.exit_time).label("slot"), case((_FREE, 1), else_=0).label("free")
    split: tuple[list[Leak], list[Leak]] = ([], [])
    for at, gate, no_fee, count, owed, long in db.execute(
        select(slot, _EXIT_GATE, free, func.count(ParkingSession.id),
               func.sum(case((_OWES, ParkingSession.amount_due - ParkingSession.amount_paid), else_=0)),
               func.sum(case((_STAY > free_seconds, 1), else_=0)))
        .where(*left(start, end, site), or_(_FREE, _UNPAID)).group_by(slot, _EXIT_GATE, free)
    ).all():
        split[0 if no_fee else 1].append(Leak(int(at), gate, "", "", int(count), _money(owed), int(long) if no_fee else 0))
    return split


def typical_fee(db: Session, now: datetime, site: int | None = None) -> Decimal | None:
    """The middle one of the casual fees paid in the last 30 days. None with fewer than 20."""
    fees = db.execute(
        select(ParkingSession.amount_paid, func.count(ParkingSession.id))
        .where(*left(now - timedelta(days=TYPICAL_FEE_DAYS), now, site), _CASUAL, ParkingSession.amount_paid > 0)
        .group_by(ParkingSession.amount_paid).order_by(ParkingSession.amount_paid)).all()
    total = sum(count for _fee, count in fees)
    if total < TYPICAL_FEE_VISITS:
        return None
    passed = 0
    for fee, count in fees:
        passed += count
        if passed * 2 >= total:
            return _money(fee)
    return None


def often_by_hand(now: datetime, site: int | None = None):
    """One row per plate opened by hand three or more times in 30 days: the newest opening, and how many."""
    return (select(func.max(ManualOpenEvent.id).label("id"), func.count(ManualOpenEvent.id).label("times"),
                   func.max(ManualOpenEvent.created_at).label("last"))
            .where(*opened_by_hand(now - timedelta(days=REPEAT_DAYS), now, site), ManualOpenEvent.plate != "")
            .group_by(ManualOpenEvent.site_id, ManualOpenEvent.plate).having(func.count(ManualOpenEvent.id) >= REPEAT_TIMES))


# ---------------------------------------------------------------- plate reading

def _text(*path: str):
    """A field of the read's own notes as text; true is ``true`` on PostgreSQL and ``1`` on SQLite."""
    field = VehicleCapture.bbox[path if len(path) > 1 else path[0]]
    return func.upper(func.trim(func.coalesce(cast(field.as_string(), String), "")))


def reads(start: datetime, end: datetime, site: int | None = None, gate: int | None = None) -> tuple:
    return (VehicleCapture.created_at >= start, VehicleCapture.created_at < end, *(() if gate is None else (VehicleCapture.gate_id == gate,)),
            *(() if site is None else (VehicleCapture.gate_id.in_(select(Gate.id).where(Gate.site_id == site)),)))


def corrected(start: datetime, end: datetime, site: int | None = None) -> tuple:
    return (*reads(start, end, site), _text("operator_plate") != "")


def reads_by_gate(db: Session, start: datetime, end: datetime, site: int | None = None) -> dict[int | None, tuple[int, int]]:
    """All reads, and those a person corrected."""
    return {gate: (int(count), int(fixed or 0)) for gate, count, fixed in db.execute(
        select(VehicleCapture.gate_id, func.count(VehicleCapture.id), func.sum(case((_text("operator_plate") != "", 1), else_=0)))
        .where(*reads(start, end, site)).group_by(VehicleCapture.gate_id)).all()}


@dataclass(frozen=True)
class Accuracy:
    reads: int
    paired: int                 # read by the camera and by Zirp
    agreed: int
    disagreed: int
    corrected: int
    held: int


def accuracy(db: Session, start: datetime, end: datetime, site: int | None = None, *, gate: int | None = None) -> Accuracy:
    camera = func.coalesce(func.nullif(_text("fusion", "native_plate"), ""), _text("native_plate"))
    zirp = func.coalesce(func.nullif(_text("fusion", "local_plate"), ""), _text("local_plate"))
    yes = lambda *path: _text(*path).in_(("TRUE", "1"))  # noqa: E731
    both = and_(camera != "", zirp != "")
    many = lambda condition: func.sum(case((condition, 1), else_=0))  # noqa: E731
    row = db.execute(select(
        func.count(VehicleCapture.id), many(both), many(and_(both, camera == zirp)),
        many(or_(and_(both, camera != zirp), and_(~both, yes("fusion", "disagreed")))),
        many(_text("operator_plate") != ""), many(or_(yes("needs_review"), yes("pending_confirmation"))),
    ).where(*reads(start, end, site, gate))).one()
    return Accuracy(*(int(value or 0) for value in row))


# What the exit writes in the audit log when a scanned ticket opened the barrier.
QR_ACTION, QR_OPENED = "exit.qr_scan", "opened=yes"


def ticket_exits(start: datetime, end: datetime, gates: Iterable[int] | None = None) -> tuple:
    return (AuditLog.action == QR_ACTION, AuditLog.created_at >= start, AuditLog.created_at < end,
            AuditLog.detail.like(f"%{QR_OPENED}"),
            *(() if gates is None else (or_(*(AuditLog.detail.like(f"gate={int(gate)} %") for gate in gates), AuditLog.id < 0),)))


# ---------------------------------------------------------------- subscriptions

def _bought(*more) -> tuple:
    return (Subscription.state == SUBSCRIBED, *more)


def _another(*conditions):
    """Whether the same account has another paid period like this."""
    other = aliased(Subscription)
    return select(other.id).where(other.group_id == Subscription.group_id, other.state == SUBSCRIBED,
                                  other.id != Subscription.id, *(condition(other) for condition in conditions)).exists()


def subscriptions(kind: str, start: datetime, end: datetime, now: datetime, site: int | None = None) -> tuple:
    """``active`` now, ``new`` in the period (the account's first), ``ending`` within 14 days, ``ended`` in the last 30 without renewal."""
    here = () if site is None else (Subscription.site_id == site,)
    later = ~_another(lambda other: other.ends_at > Subscription.ends_at)
    if kind == "active":
        return _bought(Subscription.starts_at <= now, Subscription.ends_at > now, *here)
    if kind == "new":
        return _bought(Subscription.activated_at >= start, Subscription.activated_at < end,
                       ~_another(lambda other: other.id < Subscription.id), *here)
    if kind == "ending":
        return _bought(Subscription.ends_at > now, Subscription.ends_at <= now + ENDING_WITHIN, later, *here)
    if kind == "ended":
        return _bought(Subscription.ends_at <= now, Subscription.ends_at > now - ENDED_WITHIN, later, *here)
    raise ValueError(kind)


def count(db: Session, model, conditions: tuple) -> int:
    return int(db.scalar(select(func.count(model.id)).where(*conditions)) or 0)


def edges(local_start: datetime, step: timedelta, count: int) -> list[datetime]:
    """The start of each hour or day of a period, by the site's clock, and the end of the last one."""
    return [(local_start + step * i).astimezone(timezone.utc) for i in range(count + 1)]
