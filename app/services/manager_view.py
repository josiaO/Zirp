"""The Manager view: is the money right, what needs me, is the site healthy, how busy is it.

Every number comes from app/services/figures; this module only puts them
together. Nothing here holds a plate, a photo, what somebody typed, an address
or an error text: those are for app/services/manager_items, one item at a time.
See docs/architecture/manager-view-design.md.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.site import DEFAULT_SITE_ID
from app.models import (CashClose, Gate, KioskDevice, ParkingSession, PaymentIntent, Site, Subscription,
                        SubscriptionApplication, User)
from app.models.cash import APPROVED
from app.models.alerts import MANUAL_SOURCE_ADMIT, MANUAL_SOURCE_CAMERA, MANUAL_SOURCE_GATE, MANUAL_SOURCE_UNCOMMANDED
from app.services import figures, site_health
from app.services.dashboard_summary import _change, period_bounds
from app.services.kiosk_lookup import format_stay
from app.services.site_health import ADMIN, SUPERVISOR
from app.services.site_policy import as_site_local, format_money, format_when, site_policy

LINE_DAYS = 30
FULL_PERCENT = 90
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
OTHER_REASON = "Other, in words"
OPENED = {MANUAL_SOURCE_GATE: "Opened from the desk", MANUAL_SOURCE_CAMERA: "Opened at the camera",
          MANUAL_SOURCE_ADMIT: "Let in without a ticket", MANUAL_SOURCE_UNCOMMANDED: "Barrier rose without Zirp"}


def sites(db: Session) -> list[Site]:
    return list(db.scalars(select(Site).where(Site.enabled.is_(True)).order_by(Site.id)))


def only(rows: list[Site], site: int | None) -> int | None:
    """No filter where it would change nothing: one site is the whole database."""
    if site is not None and site not in {row.id for row in rows}:
        raise LookupError(site)
    return None if len(rows) < 2 else site


def _choices(rows: list[Site], policy: dict[str, Any]) -> list[dict[str, Any]]:
    """Every site, for the page's filter: also those the filter leaves out now."""
    return [{"id": row.id, "name": site_name(row, policy)} for row in rows]


def gate_names(db: Session) -> dict[int, str]:
    """Two sites may both have a "North gate"; then the site's name is added."""
    rows = db.execute(select(Gate.id, Gate.name, Site.name).outerjoin(Site, Site.id == Gate.site_id)).all()
    seen = Counter(name for _id, name, _site in rows)
    return {number: f"{name}, {site}" if seen[name] > 1 and site else name for number, name, site in rows}


def gate_traffic(db: Session, start: datetime, end: datetime, site: int | None, gates: dict[int, str]) -> list[dict[str, Any]]:
    """Entries and exits of every gate in use, also of one where nobody passed. They add up to the totals."""
    found = figures.by_gate(db, start, end, site)
    known = set(db.scalars(select(Gate.id).where(Gate.enabled.is_(True), *(() if site is None else (Gate.site_id == site,)))))
    rows = [{"name": gates.get(number) or "No gate recorded", "entries": found.get(number, (0, 0))[0], "exits": found.get(number, (0, 0))[1]}
            for number in known | set(found)]
    return sorted(rows, key=lambda row: (row["name"] == "No gate recorded", row["name"]))


def _iso(when: datetime | None) -> str | None:
    return None if when is None else (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).isoformat()


def site_name(row: Site, policy: dict[str, Any]) -> str:
    return str(policy.get("name") or row.name) if row.id == int(policy.get("site_id") or DEFAULT_SITE_ID) else row.name


def _capacity(site: int, policy: dict[str, Any]) -> int:
    """The setting belongs to the site of the settings page."""
    return int(policy.get("capacity") or 0) if site == int(policy.get("site_id") or DEFAULT_SITE_ID) else 0


def _days(now: datetime, policy: dict[str, Any], count: int) -> tuple[datetime, list[datetime]]:
    """The last ``count`` days, today the last of them: the first one's start in site time, and all the edges."""
    start = as_site_local(now, policy).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=count - 1)
    return start, figures.edges(start, timedelta(days=1), count)


def _day_names(start: datetime, count: int) -> list[str]:
    return [(start + timedelta(days=index)).date().isoformat() for index in range(count)]


class Words:
    """Money, times and changes in the site's own way of writing."""

    def __init__(self, policy: dict[str, Any], now: datetime) -> None:
        self.policy, self.now = policy, now

    def money(self, amount: Any) -> dict[str, Any]:
        return {"value": float(amount), "label": format_money(amount, self.policy)}

    def against(self, value: Any, before: Any | None) -> dict[str, Any] | None:
        return None if before is None else {**_change(float(value), float(before)), "label": format_money(before, self.policy)}


# -------------------------------------------------------------------- money

def _splits(words: Words, takings: figures.Takings, gates: dict[int, str]) -> dict[str, Any]:
    def split(parts: dict[Any, figures.Sum]) -> list[dict[str, Any]]:
        found = sorted(parts.items(), key=lambda item: (-item[1].amount, str(item[0])))
        return [{"name": str(name), "count": part.count, **words.money(part.amount)} for name, part in found if part.count]

    def gate(row: Any) -> str:
        if row.kind == figures.SUBSCRIPTIONS:
            return "Subscriptions"
        return gates.get(row.gate_id) or "No gate recorded"

    return {"methods": split(takings.by_method()), "taken_by": split(takings.by_taker()), "gates": split(takings.by(gate))}


def _money(db: Session, words: Words, bounds: dict[str, Any], site: int | None, gates: dict[int, str]) -> dict[str, Any]:
    now, policy = words.now, words.policy

    def so_far(period: str) -> tuple[Decimal, Decimal]:
        b = period_bounds(period, now, policy)
        return figures.collected(db, b["start"], b["end"], site).amount, figures.collected(db, b["previous_start"], b["previous_until"], site).amount

    today, yesterday = so_far("today")
    local_now = as_site_local(now, policy)
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    before = [figures.collected(db, (midnight - timedelta(days=7 * week)).astimezone(timezone.utc),
                                (local_now - timedelta(days=7 * week)).astimezone(timezone.utc), site).amount for week in range(1, 5)]
    week, month = so_far("week"), so_far("month")
    takings = figures.takings(db, bounds["start"], bounds["end"], site, gates=True)
    earlier = figures.collected(db, bounds["previous_start"], bounds["previous_until"], site).amount
    held = figures.cash_held(db, now, site)
    back = figures.reversed_payments(db, bounds["start"], bounds["end"], site)

    close = db.execute(
        select(CashClose, func.coalesce(KioskDevice.name, User.username)).outerjoin(KioskDevice, KioskDevice.id == CashClose.kiosk_device_id)
        .outerjoin(User, User.id == CashClose.user_id).where(CashClose.state == APPROVED, *(() if site is None else (CashClose.site_id == site,)))
        .order_by(CashClose.closed_at.desc(), CashClose.id.desc()).limit(1)).first()
    return {
        "today": {**words.money(today), "yesterday": words.against(today, yesterday), "usual": words.against(today, figures.usual(before))},
        "week": {**words.money(week[0]), "before": words.against(*week)},
        "month": {**words.money(month[0]), "before": words.against(*month)},
        "period": {
            **words.money(takings.total.amount), "count": takings.total.count, "before": words.against(takings.total.amount, earlier),
            **_splits(words, takings, gates),
            "subscriptions": words.money(takings.by_kind()[figures.SUBSCRIPTIONS].amount),
            "reversed": {"count": back.count, **words.money(back.amount)},
            "failed": figures.failed_payments(db, bounds["start"], bounds["end"], site),
        },
        "at_risk": {
            **words.money(sum((row.amount for row in held), Decimal(0))),
            "held": [{"name": row.name, "count": row.count, "since": _iso(row.since),
                      "since_label": format_when(row.since, policy) if row.since else None, "counted_before": row.counted,
                      "waiting": words.money(row.waiting) if row.waiting else None, **words.money(row.amount)}
                     for row in held],
        },
        "last_close": None if close is None else {
            "when": _iso(close[0].closed_at), "when_label": format_when(close[0].closed_at, policy), "name": close[1] or figures.NO_OPERATOR,
            "counted": words.money(close[0].counted_amount), "expected": words.money(close[0].expected_amount),
            "difference": words.money(close[0].counted_amount - close[0].expected_amount)},
    }


def _line(db: Session, words: Words, site: int | None) -> dict[str, Any]:
    """Money of the last 30 days, and which finished days were unusual for their weekday."""
    count = LINE_DAYS + 28
    start, edges = _days(words.now, words.policy, count)
    find, days = figures.bucket_of(edges), [Decimal(0)] * count
    for slot, (amount, _parking) in figures.money_by_slot(db, edges[0], edges[-1], site).items():
        if (index := find(slot)) is not None:
            days[index] += amount
    marks = figures.unusual_days(days, count - 1)
    return {"days": _day_names(start, count)[28:], "amounts": [float(day) for day in days[28:]], "unusual": marks[28:]}


# -------------------------------------------------------------------- leaks

def _reason(text: str, times: int) -> str:
    """What somebody typed may name a car or a person. Only plain words used again and again are shown."""
    text = " ".join(text.split())
    return text if text and times >= 3 and len(text) <= 60 and not any(letter.isdigit() for letter in text) else OTHER_REASON


def _free_seconds(db: Session, site: int | None) -> int:
    """The longer of the day's and the night's free time, so that no stay is suspected by mistake."""
    from app.services.fee_engine import load_active_rules

    rules = load_active_rules(db, site_id=site or DEFAULT_SITE_ID)
    return max(int(rules.get("free_day_seconds") or 0), int(rules.get("free_night_seconds") or 0))


def leaks(db: Session, words: Words, bounds: dict[str, Any], site: int | None, gates: dict[int, str]) -> dict[str, Any]:
    start, end = bounds["start"], bounds["end"]
    free, unpaid = figures.left_split(db, start, end, site, free_seconds=_free_seconds(db, site))
    ways = {"free": free, "manual": figures.opened_by_hand_split(db, start, end, site), "unpaid": unpaid}
    fee = figures.typical_fee(db, words.now, site)

    def total(way: str) -> dict[str, Any]:
        rows = ways[way]
        found = {"count": sum(row.count for row in rows)}
        if way != "free":
            found["owed"] = words.money(sum((row.amount for row in rows), Decimal(0)))
        if way != "unpaid":
            unknown = sum(row.unknown for row in rows)
            found["without_amount"] = unknown
            found["estimate"] = None if fee is None else words.money(fee * unknown)
        return found

    by_gate: dict[str, Counter[str]] = {}
    by_hour = {way: [0] * 24 for way in ways}
    for way, rows in ways.items():
        for row in rows:
            by_gate.setdefault(gates.get(row.gate_id) or "No gate recorded", Counter())[way] += row.count
            by_hour[way][as_site_local(figures.slot_time(row.slot), words.policy).hour] += row.count
    people: Counter[str] = Counter()
    typed: Counter[str] = Counter()
    how: Counter[str] = Counter()
    for row in ways["manual"]:
        source, text = row.reason.split("\n", 1)
        people[row.who or "Nobody signed in"] += row.count
        how[OPENED.get(source, "Opened by hand")] += row.count
        typed[text.strip().lower()] += row.count
    reasons: Counter[str] = Counter()
    for text, times in typed.items():
        reasons[_reason(text, times).capitalize()] += times
    listed = lambda counts: [{"name": name, "count": times} for name, times in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]  # noqa: E731
    reads = figures.reads_by_gate(db, start, end, site)
    tickets: Counter[str] = Counter()
    for detail, times in db.execute(select(figures.AuditLog.detail, func.count(figures.AuditLog.id)).where(
            *figures.ticket_exits(start, end, _gates_of(db, site))).group_by(figures.AuditLog.detail)).all():
        number = detail.split(" ", 1)[0].removeprefix("gate=")
        tickets[gates.get(int(number)) if number.isdigit() and int(number) in gates else "No gate recorded"] += times
    return {
        "free": total("free"), "manual": total("manual"), "unpaid": total("unpaid"),
        "typical_fee": None if fee is None else words.money(fee),
        "estimate_note": "Estimates count each case with the site's typical fee. They are not money that is known to be missing."
        if fee is not None else f"No estimate: fewer than {figures.TYPICAL_FEE_VISITS} fees were paid in the last {figures.TYPICAL_FEE_DAYS} days.",
        "by_person": listed(people), "by_reason": listed(reasons), "by_way": listed(how),
        "by_gate": [{"name": name, **{way: counts[way] for way in ways}} for name, counts in sorted(by_gate.items())],
        "by_hour": by_hour,
        "plate_reading": [
            {"name": gates.get(gate) or "No gate recorded", "reads": count, "corrected": fixed, "percent": round(100 * fixed / count, 1)}
            for gate, (count, fixed) in sorted(reads.items(), key=lambda item: item[0] or 0) if count],
        "ticket_exits": listed(tickets),
    }


def _gates_of(db: Session, site: int | None) -> list[int] | None:
    return None if site is None else list(db.scalars(select(Gate.id).where(Gate.site_id == site)))


# ---------------------------------------------------------------- attention

def _attention(db: Session, words: Words, health: site_health.Health, rows: list[Site], site: int | None, hours: int) -> list[dict[str, Any]]:
    """The most serious first: a site that is down, then money, then the rest."""
    now, lines = words.now, []

    def add(kind: str, text: str, who: str, link: dict[str, Any], since: datetime | None = None, count: int = 1) -> None:
        since = since if since is None or since.tzinfo else since.replace(tzinfo=timezone.utc)
        lines.append({"kind": kind, "text": text, "who": who, "count": count, "since": _iso(since),
                      "age": site_health.ago(now - since) if since else None, "link": link})

    def listed(kind: str, model: Any, column: Any, conditions: tuple, one: str, many: str, who: str) -> None:
        count, oldest = db.execute(select(func.count(model.id), func.min(column)).where(*conditions)).one()
        if count:
            add(kind, one if count == 1 else many.format(f"{count:,}"), who, {"page": "items", "kind": kind}, oldest, count)

    shown = [row for row in rows if site is None or row.id == site]
    several = len(rows) > 1

    def problems(down: bool) -> None:
        for row in shown:
            for problem in health.sites.get(row.id, []):
                if problem.down is down:
                    text = f"{site_name(row, words.policy)}: {problem.text}" if several else problem.text
                    add("site", text, problem.who, {"page": "site", "site": row.id}, problem.since)

    problems(True)
    listed("waiting", PaymentIntent, PaymentIntent.created_at, figures.waiting(db, now, site),
           "1 payment is waiting for a decision", "{} payments are waiting for a decision", SUPERVISOR)
    repeats = figures.often_by_hand(now, site).subquery()
    count, newest = db.execute(select(func.count(repeats.c.id), func.max(repeats.c.last))).one()
    if count:
        add("often_by_hand", f"{count:,} {'car was' if count == 1 else 'cars were'} let through by hand {figures.REPEAT_TIMES} times or more in "
            f"{figures.REPEAT_DAYS} days", SUPERVISOR, {"page": "items", "kind": "often_by_hand"}, newest, count)
    listed("no_exit", ParkingSession, ParkingSession.entry_time, figures.no_exit(now, hours, site),
           f"1 car has been inside for more than {hours} hours", "{} cars have been inside for more than " + f"{hours} hours", SUPERVISOR)
    listed("applications", SubscriptionApplication, SubscriptionApplication.created_at,
           (SubscriptionApplication.status == "SUBMITTED", *(() if site is None else (SubscriptionApplication.site_id == site,))),
           "1 subscription application is waiting for an answer", "{} subscription applications are waiting for an answer", ADMIN)
    problems(False)
    for problem in health.server:
        add("server", problem.text, problem.who, {"page": "site", "site": shown[0].id if shown else None}, problem.since)
    return lines


# ---------------------------------------------------------------- the answers

def summary(db: Session, period: str = "today", site: int | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Everything on the home page. ``site``: one of several sites in this database."""
    now, policy = now or datetime.now(timezone.utc), site_policy(db)
    words, rows, gates = Words(policy, now), sites(db), gate_names(db)
    site = only(rows, site)
    bounds = period_bounds(period, now, policy)
    start, end, before, until = bounds["start"], bounds["end"], bounds["previous_start"], bounds["previous_until"]
    hours = int(policy.get("long_stay_hours") or 24)
    health = site_health.read(db, now, policy)
    lines = _attention(db, words, health, rows, site, hours)

    cards = []
    for row in rows:
        if site is not None and row.id != site:
            continue
        found, present = health.of(row.id), figures.inside_now(db, row.id if len(rows) > 1 else None)
        spaces = _capacity(row.id, policy)
        cards.append({
            "id": row.id, "name": site_name(row, policy), "status": site_health.level(found), "reason": found[0].text if found else "Everything works",
            "reasons": [problem.text for problem in found], "inside": present.count, "unpaid_inside": present.unpaid,
            "capacity": spaces or None, "full_percent": round(100 * present.count / spaces) if spaces else None,
            "stale": health.stale.get(row.id, [])})
    as_of, down = site_health.clock(now, now, policy), next((card for card in cards if card["status"] == site_health.DOWN), None)
    if down:
        text = f"{down['name']} is down. {down['reason']}"
    elif lines:
        text = f"{len(lines)} {'thing needs' if len(lines) == 1 else 'things need'} you"
    else:
        text = f"All good at {as_of}"

    came, came_before = (figures.entries(db, *when, site) for when in ((start, end), (before, until)))
    left, left_before = figures.exits(db, start, end, site), figures.exits(db, before, until, site)
    kinds = figures.subscriptions
    return {
        "period": bounds["period"], "start": _iso(start), "end": _iso(end), "site": site, "all_sites": _choices(rows, policy),
        "generated_at": _iso(now), "as_of": as_of, "currency": policy.get("currency"),
        "status": {"level": site_health.DOWN if down else site_health.ATTENTION if lines else site_health.GOOD, "text": text},
        "stale": [text for card in cards for text in card["stale"]],
        "attention": lines,
        "money": _money(db, words, bounds, site, gates),
        "line": _line(db, words, site),
        "sites": cards,
        "traffic": {
            "entries": {"value": came, **_change(came, came_before)},
            "exits": {"value": left.count, "by_supervisor": left.by_supervisor, **_change(left.count, left_before.count)},
            "average_stay": {"value": left.average_stay, "label": format_stay(left.average_stay) if left.average_stay is not None else None,
                             **_change(left.average_stay or 0, left_before.average_stay or 0)},
            "gates": gate_traffic(db, start, end, site, gates),
            "visitors": [{"kind": kind, "count": many} for kind, many in figures.visitors(db, start, end, site).items()],
            "decisions": figures.decisions(db, start, end, site),
        },
        "leaks": leaks(db, words, bounds, site, gates),
        "subscriptions": {kind: figures.count(db, Subscription, kinds(kind, start, end, now, site)) for kind in ("active", "new", "ending", "ended")},
    }


def breakdown(db: Session, period: str = "today", *, people: bool, now: datetime | None = None) -> dict[str, Any]:
    """The splits of the home page for the desk's Dashboard, from the same code.

    ``people``: also who took money and who opened by hand. Without it a person
    could read what is expected of them before they count their cash.
    """
    now, policy = now or datetime.now(timezone.utc), site_policy(db)
    words, gates, bounds = Words(policy, now), gate_names(db), period_bounds(period, now, policy)
    start, end = bounds["start"], bounds["end"]
    money, lost = _splits(words, figures.takings(db, start, end, gates=True), gates), leaks(db, words, bounds, None, gates)
    if not people:
        del money["taken_by"], lost["by_person"]
    return {"period": bounds["period"], "people": people, "gates": gate_traffic(db, start, end, None, gates), "money": money, "leaks": lost}


def trends(db: Session, days: int = 30, site: int | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Day by day, with the busiest hour and weekday. Today is in the lines, and not in what is compared."""
    now, policy = now or datetime.now(timezone.utc), site_policy(db)
    words, rows = Words(policy, now), sites(db)
    site = only(rows, site)
    # Money goes back a month further, for the usual weekdays; entries only as far as two months, to compare them.
    count, first_entry = days + 31, days + 31 - max(days, 61)
    start, edges = _days(now, policy, count)
    find = figures.bucket_of(edges)
    money, parking, stay_count, stay_seconds = [Decimal(0)] * count, [Decimal(0)] * count, [0] * count, [0] * count
    for slot, (amount, without) in figures.money_by_slot(db, edges[0], edges[-1], site).items():
        if (index := find(slot)) is not None:
            money[index] += amount
            parking[index] += without
    for slot, (many, seconds) in figures.stays(db, edges[count - days], edges[-1], site).items():
        if (index := find(slot)) is not None:
            stay_count[index] += many
            stay_seconds[index] += seconds
    # By the hour, once: the days are made from it.
    known = count - first_entry
    hourly = figures.traffic(db, figures.edges(start + timedelta(days=first_entry), timedelta(hours=1), known * 24), site)
    of_day = lambda values, day: values[(day - first_entry) * 24:(day - first_entry) * 24 + 24]  # noqa: E731
    entries, casual = ([0] * first_entry + [sum(of_day(values, day)) for day in range(first_entry, count)]
                       for values in (hourly.entries, hourly.casual))
    first, finished = count - days, count - 1

    def average(day: int) -> int | None:
        return round(stay_seconds[day] / stay_count[day]) if stay_count[day] else None

    def compared(span: int) -> dict[str, Any]:
        def pair(values: list[Any]) -> tuple[float, float]:
            return float(sum(values[finished - span:finished])), float(sum(values[finished - 2 * span:finished - span]))
        earned, came = pair(money), pair(entries)
        return {"money": {**words.money(earned[0]), "before": words.against(*earned)}, "entries": {"value": int(came[0]), **_change(*came)}}

    shown = range(first, finished)              # finished days only
    by_hour = [sum(of_day(hourly.entries, day)[hour] for day in shown) for hour in range(24)]
    weekday = [(start + timedelta(days=day)).weekday() for day in range(count)]
    by_weekday = [[entries[day] for day in shown if weekday[day] == number] for number in range(7)]
    per_weekday = [round(sum(values) / len(values), 1) if values else 0 for values in by_weekday]
    one = site or (rows[0].id if len(rows) == 1 else None)
    spaces = _capacity(one, policy) if one else 0
    inside = [round(sum(of_day(hourly.inside, day)[hour] for day in shown) / max(1, len(shown)), 1) for hour in range(24)]
    mix = figures.visitors(db, edges[first], edges[-1], site)
    return {
        "days": days, "site": site, "all_sites": _choices(rows, policy), "generated_at": _iso(now), "as_of": site_health.clock(now, now, policy), "currency": policy.get("currency"),
        "start": _iso(edges[first]), "end": _iso(edges[-1]),
        "labels": _day_names(start, count)[first:],
        "money": [float(value) for value in money[first:]],
        "unusual": figures.unusual_days(money, finished)[first:],
        "entries": entries[first:],
        "average_stay": [average(day) for day in range(first, count)],
        "money_per_entry": [round(float(parking[day]) / casual[day], 2) if casual[day] else None for day in range(first, count)],
        "week": compared(7), "month": compared(30),
        "busy": {
            "hours": by_hour, "peak_hour": max(range(24), key=lambda hour: by_hour[hour]) if any(by_hour) else None,
            "weekdays": [{"name": name, "entries": per_weekday[number]} for number, name in enumerate(WEEKDAYS)],
            "peak_day": WEEKDAYS[max(range(7), key=lambda number: per_weekday[number])] if any(per_weekday) else None,
            "inside_by_hour": inside, "capacity": spaces or None,
            "usually_full_hours": [hour for hour in range(24) if inside[hour] * 100 >= spaces * FULL_PERCENT] if spaces else None,
        },
        "visitors": [{"kind": kind, "count": many} for kind, many in mix.items()],
        "subscriptions": {
            "income": words.money(sum(money[first:], Decimal(0)) - sum(parking[first:], Decimal(0))),
            **{kind: figures.count(db, Subscription, figures.subscriptions(kind, edges[first], edges[-1], now, site))
               for kind in ("active", "new", "ending", "ended")}},
    }
