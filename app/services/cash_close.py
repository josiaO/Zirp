"""The daily close: whoever took cash counts it, and another person approves the count.

A close covers the cash its person or kiosk took and nobody had counted before.
Which payments those are is written down, one row each, and the database takes a
payment only once: no payment can be missing from every close or be in two, also
when one is stored in the very moment of the count.

COUNTED becomes APPROVED, and then the database refuses any change (triggers,
see app/models/cash.py). A correction is a new row that names the one it
corrects and needs an approval of its own; until then the approved one counts.
Every amount comes from app/services/figures.
See docs/architecture/manager-view-design.md, "Daily close".
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import HTTPException
from sqlalchemy import insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.models import CashClose, CashClosePayment, KioskDevice, Site, User
from app.models.cash import APPROVED, COUNTED
from app.services import figures
from app.services.audit import write_audit
from app.services.site_policy import as_site_local, format_money, format_when, site_policy

APPROVE = "cash.approve"
LARGEST = Decimal("9999999999.99")
WAITING_SHOWN = 100


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _utc(when: datetime | None) -> datetime | None:
    return when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)


def _amount(value: Any) -> Decimal:
    try:
        found = Decimal(str(value).strip())
    except InvalidOperation:
        found = Decimal("NaN")
    if not found.is_finite() or found < 0 or found > LARGEST or found != found.quantize(Decimal("0.01")):
        raise _error(400, "bad_amount", "Give the counted amount as a number, 0 or more.")
    return found


def _may(user: User, *wanted: str) -> bool:
    from app.security import user_permissions
    return bool(user_permissions(user) & {"*", *wanted})


def _sites(db: Session) -> list[Site]:
    return list(db.scalars(select(Site).where(Site.enabled.is_(True)).order_by(Site.id)))


def _key(user_id: int | None, kiosk_id: int | None) -> str:
    return f"kiosk:{kiosk_id}" if kiosk_id else f"person:{user_id}" if user_id else "nobody"


def _who(who: str, user: User) -> tuple[int | None, int | None]:
    """(person, kiosk) from "me", "person:5", "kiosk:2" or "nobody" (cash stored without a name)."""
    kind, _, number = str(who or "me").partition(":")
    if kind == "me" and not number:
        return user.id, None
    if kind == "nobody" and not number:
        return None, None
    if kind in ("person", "kiosk") and number.isdigit() and 0 < int(number) < 2**31:
        return (int(number), None) if kind == "person" else (None, int(number))
    raise _error(400, "bad_who", "Say whose cash was counted.")


# ---------------------------------------------------------------- the actions

def count(db: Session, user: User, amount: Any, *, who: str = "me", note: str = "", site: int | None = None,
          now: datetime | None = None) -> CashClose:
    """Store a count of all cash this person or kiosk took and nobody has counted yet."""
    now, counted, note = now or datetime.now(timezone.utc), _amount(amount), " ".join(str(note or "").split())[:400]
    person, kiosk = _who(who, user)
    rows = _sites(db)
    if kiosk is not None:
        device = db.get(KioskDevice, kiosk)
        if device is None:
            raise _error(404, "device_not_found", "No kiosk device with that id.")
        if not _may(user, APPROVE, "payments.cash_exceptions"):
            raise _error(403, "not_yours", "Only a supervisor counts a kiosk's cash box.")
        site = device.site_id
    else:
        if person != user.id:
            if not _may(user, APPROVE):
                raise _error(403, "not_yours", "You can only count your own cash.")
            if person is not None and db.get(User, person) is None:
                raise _error(404, "person_not_found", "There is no such person.")
            if len(note) < 5:
                raise _error(400, "reason_required", "Say why you count for somebody else (at least a few words).")
        site = site or (rows[0].id if rows else 1)
        if site not in {row.id for row in rows}:
            raise _error(404, "site_not_found", "There is no such site.")
    only = site if len(rows) > 1 else None
    # A second later: a payment of this very moment belongs in this count.
    found = figures.uncounted(db, now + timedelta(seconds=1), person=person, kiosk=kiosk, site=only)
    if not found.payments and kiosk is None:
        raise _error(409, "nothing_to_count", "There is no cash to count: everything taken so far is already in a close.")
    row = CashClose(site_id=site, user_id=person, kiosk_device_id=kiosk, period_start=found.since, closed_at=now, counted_at=now,
                    payments_count=len(found.payments), expected_amount=found.amount, change_due=found.change, counted_amount=counted,
                    counted_by=user.id, note=note, currency=str(site_policy(db).get("currency") or "TZS")[:8])
    db.add(row)
    try:
        db.flush()
        if found.payments:
            db.execute(insert(CashClosePayment), [{"transaction_id": number, "close_id": row.id} for number in found.payments])
    except IntegrityError as exc:
        db.rollback()
        raise _error(409, "counted_meanwhile", "This cash was counted just now by somebody else. Look at the list again.") from exc
    write_audit(db, user, "cash.count", "cash_close", str(row.id),
                f"{_key(person, kiosk)} counted {row.counted_amount} expected {row.expected_amount}")
    db.commit()
    return row


def _find(db: Session, close_id: int) -> CashClose:
    row = db.get(CashClose, close_id)
    if row is None:
        raise _error(404, "close_not_found", "There is no such close.")
    return row


def _corrected(db: Session, row: CashClose) -> bool:
    return db.scalar(select(CashClose.id).where(CashClose.corrects_id == row.id)) is not None


def _refusal(user: User, row: CashClose) -> str | None:
    """Why this person may not approve this count."""
    if row.user_id == user.id:
        return "Somebody else has to approve the count of your own cash."
    if row.counted_by == user.id:
        return "You entered this count, so somebody else has to approve it."
    return None


def approve(db: Session, user: User, close_id: int, *, now: datetime | None = None) -> CashClose:
    row = _find(db, close_id)
    refusal = _refusal(user, row)
    if refusal:
        raise _error(403, "same_person", refusal)
    if _corrected(db, row):
        raise _error(409, "corrected", "This count was corrected. Approve the correction instead.")
    # Decided by the database: of two people who press the button together, one approves.
    done = db.execute(update(CashClose).where(CashClose.id == row.id, CashClose.state == COUNTED)
                      .values(state=APPROVED, approved_by=user.id, approved_at=now or datetime.now(timezone.utc)))
    if not done.rowcount:
        db.rollback()
        raise _error(409, "already_approved", "This count is already approved.")
    write_audit(db, user, "cash.approve", "cash_close", str(row.id), f"counted {row.counted_amount} expected {row.expected_amount}")
    db.commit()
    db.refresh(row)
    return row


def correct(db: Session, user: User, close_id: int, amount: Any, reason: str, *, now: datetime | None = None) -> CashClose:
    """A new row for the same cash with another counted amount. The old one stays as it was."""
    old, counted, reason = _find(db, close_id), _amount(amount), " ".join(str(reason or "").split())[:400]
    if len(reason) < 5:
        raise _error(400, "reason_required", "Say why (at least a few words): it stays with the correction.")
    if old.user_id == user.id:
        raise _error(403, "same_person", "Somebody else has to correct the count of your own cash.")
    row = CashClose(site_id=old.site_id, user_id=old.user_id, kiosk_device_id=old.kiosk_device_id, period_start=old.period_start,
                    closed_at=old.closed_at, counted_at=now or datetime.now(timezone.utc), payments_count=old.payments_count,
                    expected_amount=old.expected_amount, change_due=old.change_due, counted_amount=counted, counted_by=user.id,
                    note=reason, currency=old.currency, corrects_id=old.id, root_id=old.root_id or old.id)
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _error(409, "corrected", "This count was already corrected. Correct the newest one.") from exc
    write_audit(db, user, "cash.correct", "cash_close", str(row.id), f"corrects {old.id}: {old.counted_amount} to {row.counted_amount}")
    db.commit()
    return row


# ---------------------------------------------------------------- the day

def _names(db: Session) -> tuple[dict[int, str], dict[int, str]]:
    return (dict(db.execute(select(User.id, User.username)).all()),
            {number: name or "Kiosk" for number, name in db.execute(select(KioskDevice.id, KioskDevice.name)).all()})


def between(db: Session, start: datetime, end: datetime, site: int | None = None, *more: Any) -> tuple[list[CashClose], set[int], set[int]]:
    """Every count made in a period, the ids of those that count, and the ids nobody corrected.

    A correction belongs to the moment of the count it corrects. Until it is approved, the approved one before it counts.
    """
    rows = list(db.scalars(select(CashClose).where(
        *more, *(() if site is None else (CashClose.site_id == site,)), CashClose.closed_at >= start, CashClose.closed_at < end)
        .order_by(CashClose.closed_at, CashClose.root_id.is_not(None), CashClose.id)))
    chains: dict[int, list[CashClose]] = {}
    for row in rows:
        chains.setdefault(row.root_id or row.id, []).append(row)
    valid = {(next((row for row in reversed(chain) if row.state == APPROVED), None) or chain[-1]).id for chain in chains.values()}
    return rows, valid, {chain[-1].id for chain in chains.values()}


def namer(db: Session) -> tuple[Any, dict[int, str]]:
    """(the name of whose cash a close is, every person's name)"""
    people, kiosks = _names(db)
    return lambda row: (kiosks.get(row.kiosk_device_id, "Kiosk") if row.kiosk_device_id else people.get(row.user_id, "") or figures.NO_OPERATOR), people


def report(db: Session, user: User, day: date | None = None, *, site: int | None = None, now: datetime | None = None) -> dict[str, Any]:
    """One day's closes, what waits for approval, and who took cash and has not counted it.

    Without ``cash.approve`` a person sees only their own closes. Nobody is told
    what is expected of them before they have counted.
    """
    now, policy = now or datetime.now(timezone.utc), site_policy(db)
    rows, all_of_it, me = _sites(db), _may(user, APPROVE), user.id
    if site is not None and site not in {row.id for row in rows}:
        raise _error(404, "site_not_found", "There is no such site.")
    today = as_site_local(now, policy)
    day = day or today.date()
    try:
        first = datetime(day.year, day.month, day.day, tzinfo=today.tzinfo)
        start, end = first.astimezone(timezone.utc), (first + timedelta(days=1)).astimezone(timezone.utc)
    except OverflowError as exc:
        raise _error(400, "bad_day", "There is no such day.") from exc
    name, people = namer(db)
    several = len(rows) > 1
    site_names = {row.id: row.name for row in rows}

    mine = () if all_of_it else (CashClose.user_id == me,)
    here = () if site is None else (CashClose.site_id == site,)
    of_day, valid, newest = between(db, start, end, site, *mine)
    later = aliased(CashClose)
    waiting = list(db.scalars(select(CashClose).where(
        *mine, *here, CashClose.state == COUNTED, or_(CashClose.closed_at < start, CashClose.closed_at >= end),
        ~select(later.id).where(later.corrects_id == CashClose.id).exists()).order_by(CashClose.closed_at.desc()).limit(WAITING_SHOWN)))
    newest |= {row.id for row in waiting}

    money = lambda amount: {"value": float(amount), "label": format_money(amount, policy)}  # noqa: E731

    def view(row: CashClose) -> dict[str, Any]:
        difference = row.counted_amount - row.expected_amount
        open_row = row.state == COUNTED and row.id in newest
        status = "waiting" if open_row else "approved" if row.id in valid else "corrected"
        return {
            "id": row.id, "who": _key(row.user_id, row.kiosk_device_id), "name": name(row),
            "site": site_names.get(row.site_id) if several else None, "state": row.state, "status": status, "counts": row.id in valid, "corrects": row.corrects_id,
            "since_label": format_when(row.period_start, policy) if row.period_start else None, "until_label": format_when(row.closed_at, policy),
            "payments": row.payments_count, "expected": money(row.expected_amount), "counted": money(row.counted_amount),
            "difference": money(difference), "change_due": money(row.change_due), "note": row.note,
            "counted_by": people.get(row.counted_by) or "", "counted_label": format_when(row.counted_at, policy),
            "approved_by": people.get(row.approved_by) or "", "approved_label": format_when(row.approved_at, policy) if row.approved_at else None,
            "may_approve": all_of_it and open_row and _refusal(user, row) is None, "refusal": _refusal(user, row) if all_of_it and open_row else None,
            "may_correct": all_of_it and row.id in newest and row.user_id != me}

    uncounted = []
    for place in rows:
        if site is not None and place.id != site:
            continue
        for held in figures.cash_held(db, now, place.id if several else None):
            own = held.user_id is not None and held.user_id == me
            if held.count and (own or all_of_it):
                uncounted.append({
                    "who": "me" if own else _key(held.user_id, held.kiosk_id), "name": held.name, "own": own, "site_id": place.id,
                    "site": place.name if several else None, "payments": held.count, "since_label": format_when(held.since, policy),
                    "counted_before": held.counted, "expected": None if own else money(held.uncounted)})
    totals = [row for row in of_day if row.id in valid]
    expected, counted = (sum((getattr(row, part) for row in totals), Decimal(0)) for part in ("expected_amount", "counted_amount"))
    return {
        "day": day.isoformat(), "today": today.date().isoformat(), "currency": policy.get("currency"), "all": all_of_it,
        "uncounted": uncounted, "closes": [view(row) for row in of_day], "waiting": [view(row) for row in waiting],
        "totals": {"closes": len(totals), "expected": money(expected), "counted": money(counted), "difference": money(counted - expected),
                   "to_approve": sum(1 for row in of_day if row.state == COUNTED and row.id in newest)},
    }


def one(db: Session, user: User, row: CashClose) -> dict[str, Any]:
    """The close itself, as the day's list shows it."""
    body = report(db, user, as_site_local(_utc(row.closed_at), site_policy(db)).date())
    return next(found for found in body["closes"] if found["id"] == row.id)
