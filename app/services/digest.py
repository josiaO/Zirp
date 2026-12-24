"""The owner digest: a short daily or weekly e-mail with the numbers of the Manager view.

It covers finished days only, so what it says does not change afterwards: the
daily one is about the day before, the weekly one about the seven days before.
The money and the cars come from app/services/site_reports, the open items and
the state of the site from app/services/manager_view. No plate, no picture, no
person's name and nothing that somebody typed.

It waits in the same queue as the staff notifications. ``dedupe_key`` is
unique in the database, so a restart or a second Site Service cannot send a
day twice. A person's sample is sent at once and does not use up the day.
See docs/architecture/manager-view-design.md, "Digest".
"""

from __future__ import annotations

import json
import logging
import platform
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html import escape
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import NotificationDelivery, SiteSetting, StaffNotification
from app.services import figures, manager_view, modules, site_reports
from app.services.public_access import PORTAL_PORT
from app.services.recipient_check import checked_address
from app.services.site_policy import as_site_local, format_when, site_policy
from app.services.site_reports import text_of
from app.services.staff_notifications import OWNER_DIGEST, PENDING, RETRY, SENDING, SENT

log = logging.getLogger("smartpark")

KEY = "digest"
DAILY, WEEKLY = "daily", "weekly"
MOST_RECIPIENTS = 20
ITEMS_SHOWN = 5
RETRY_SECONDS = 300                  # after a digest could not be made
DEFAULTS: dict[str, Any] = {"daily": False, "weekly": False, "time": "07:00", "weekday": 0, "recipients": [], "link": "",
                            "daily_since": None, "weekly_since": None}
_LINK = re.compile(r"^https?://[A-Za-z0-9.\-]+(:\d{1,5})?$")
_not_before = 0.0


# ----------------------------------------------------------------- settings

def read(db: Session) -> dict[str, Any]:
    row = db.get(SiteSetting, KEY)
    saved = row.value if row is not None and isinstance(row.value, dict) else {}
    return {**DEFAULTS, **saved}


def active(cfg: dict[str, Any]) -> list[str]:
    return [row["to"] for row in cfg["recipients"] if row.get("enabled", True)]


def _recipients(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(rows) > MOST_RECIPIENTS:
        raise ValueError(f"At most {MOST_RECIPIENTS} recipients.")
    found: dict[str, dict[str, Any]] = {}
    for number, row in enumerate(rows, 1):
        try:
            to = checked_address("email", row.get("to") or "")
            if re.search(r"[,;<>\"]", to) or len(to) > 254:
                raise ValueError(f"{to!r} is not one e-mail address")
        except ValueError as exc:
            raise ValueError(f"Recipient {number}: {exc}") from exc
        found.setdefault(to.lower(), {"channel": "email", "to": to, "name": str(row.get("name") or "").strip()[:80], "enabled": bool(row.get("enabled", True))})
    return list(found.values())


def save(db: Session, changes: dict[str, Any], now: datetime | None = None) -> list[str]:
    """Store what changed and name it. Raises ValueError in words for the screen. Caller commits."""
    now = now or datetime.now(timezone.utc)
    old = read(db)
    new = {**old, **{name: value for name, value in changes.items() if name in ("daily", "weekly", "time", "weekday")}}
    if "recipients" in changes:
        new["recipients"] = _recipients(changes["recipients"])
    if "link" in changes:
        new["link"] = re.sub(r"(/admin)?/*$", "", str(changes["link"] or "").strip())
        if new["link"] and not _LINK.match(new["link"]):
            raise ValueError("The back office's address looks like http://parking-server:3000")
    changed = [name for name in DEFAULTS if new[name] != old[name]]
    # Switched on in the afternoon with a time in the morning: the first one goes out next time, not at once.
    begins = bool(active(new)) and not active(old)
    if begins or (new["daily"] and not old["daily"]):
        new["daily_since"] = now.isoformat()
    if begins or (new["weekly"] and not old["weekly"]) or new["weekday"] != old["weekday"]:
        new["weekly_since"] = now.isoformat()
    if changed:
        row = db.get(SiteSetting, KEY)
        if row is None:
            db.add(SiteSetting(key=KEY, value=new))
        else:
            row.value = new
    return changed


def link(cfg: dict[str, Any]) -> str:
    return (cfg["link"] or f"http://{platform.node() or 'localhost'}:{PORTAL_PORT}") + "/admin"


# ----------------------------------------------------------------- schedule

def _at(day: date, cfg: dict[str, Any], local: datetime) -> datetime:
    hour, minute = (int(part) for part in cfg["time"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=local.tzinfo)


def _last(kind: str, cfg: dict[str, Any], local: datetime) -> datetime:
    """The newest chosen moment that has passed."""
    step = 1 if kind == DAILY else 7
    day = local.date() - timedelta(days=0 if kind == DAILY else (local.weekday() - cfg["weekday"]) % 7)
    return _at(day if _at(day, cfg, local) <= local else day - timedelta(days=step), cfg, local)


def due(cfg: dict[str, Any], now: datetime, policy: dict[str, Any]) -> list[tuple[str, date]]:
    """Which digests should have gone out by now, with the day they belong to.

    A daily one is made up for on the same day only; a weekly one until the next.
    """
    local, found = as_site_local(now, policy), []
    for kind in (DAILY, WEEKLY):
        if not cfg[kind] or not active(cfg):
            continue
        when, since = _last(kind, cfg, local), cfg[f"{kind}_since"]
        if (kind == DAILY and when.date() != local.date()) or (since and when < datetime.fromisoformat(since)):
            continue
        found.append((kind, when.date()))
    return found


def _next(kind: str, cfg: dict[str, Any], now: datetime, policy: dict[str, Any]) -> str | None:
    if not cfg[kind] or not active(cfg):
        return None
    local = as_site_local(now, policy)
    when = _at(_last(kind, cfg, local).date() + timedelta(days=1 if kind == DAILY else 7), cfg, local)
    return f"{manager_view.WEEKDAYS[when.weekday()]} {format_when(when, policy)}"


# ------------------------------------------------------------------ content

GLANCE = ("Payments", "Cars entered", "Cars exited", "Left with no fee", "Left without paying in full", "Still owed by those", "Opened by hand")


def _compared(value: Decimal, before: Decimal, than: str) -> str:
    if before <= 0:
        return f"Nothing was collected {than}."
    percent = round((value - before) * 100 / before)
    return f"About the same as {than}." if percent == 0 else f"{abs(percent)}% {'more' if percent > 0 else 'less'} than {than}."


def _busiest(maker: site_reports.Maker) -> list[list[str]]:
    p = maker.period
    came = figures.traffic(maker.db, figures.edges(p.local_start, timedelta(hours=1), p.days * 24), maker.only).entries
    if not any(came):
        return []
    by_hour = [sum(came[hour::24]) for hour in range(24)]
    hour = max(range(24), key=lambda number: by_hour[number])
    rows = [["Busiest hour", f"{hour:02d}:00 to {(hour + 1) % 24:02d}:00, {by_hour[hour]:,} came in"]]
    if p.days > 1:
        by_day = [sum(came[day * 24:day * 24 + 24]) for day in range(p.days)]
        day = max(range(p.days), key=lambda number: by_day[number])
        rows.append(["Busiest day", f"{manager_view.WEEKDAYS[(p.local_start + timedelta(days=day)).weekday()]}, {by_day[day]:,} came in"])
    return rows


def content(db: Session, kind: str, day: date, now: datetime | None = None) -> dict[str, Any]:
    """The digest of ``day``: about the day before it, or about the seven days before it."""
    now, address = now or datetime.now(timezone.utc), link(read(db))
    with site_reports.one_moment(db) as db:
        policy = site_policy(db)
        span, week = timedelta(days=1 if kind == DAILY else 7), timedelta(days=7)
        period = site_reports.period_of(day - span, day, day - span - week, day - week, now, policy)
        maker = site_reports.Maker(db, period, None, now, policy)
        first, last = day - span, day - timedelta(days=1)
        named = lambda when: f"{manager_view.WEEKDAYS[when.weekday()]} {when.isoformat()}"  # noqa: E731
        covers = named(first) if kind == DAILY else f"{named(first)} to {named(last)}"
        before = f"the {manager_view.WEEKDAYS[first.weekday()]} before" if kind == DAILY else "the seven days before"
        money = lambda amount: f"{policy.get('currency') or 'TZS'} {text_of(amount)}"  # noqa: E731
        cell = lambda value: money(value) if isinstance(value, Decimal) else text_of(value)  # noqa: E731

        glance = {row[0]: row[1:] for row in maker.glance("", "").rows}
        earned, earlier = glance["Money collected"]
        numbers = [["Money collected", money(earned), money(earlier)], *([name, *map(cell, glance[name])] for name in GLANCE)]

        cash = maker.cash_taken().total or [None, *[Decimal(0)] * 4]
        rows, valid, _newest = maker.closes()
        counted = [row for row in rows if row.id in valid]
        difference = sum((row.counted_amount - row.expected_amount for row in counted), Decimal(0))
        boxes = [["Cash taken", money(cash[1])], ["Approved", money(cash[2])], ["Waiting for approval", money(cash[3])], ["Not counted yet", money(cash[4])],
                 ["Difference in the counts made", money(difference) if counted else "No count was made"]]

        gates = maker.cars()[0]
        state = manager_view.summary(db, "today", now=now)
        lines = [line["text"] + (f" (for {line['age']})" if line["age"] else "") for line in state["attention"]]
        more = len(lines) - ITEMS_SHOWN
        tables = [{"title": "", "columns": ["", "This day" if kind == DAILY else "These 7 days", "A week before"], "rows": numbers},
                  {"title": "Cash", "columns": [], "rows": boxes},
                  {"title": "Cars by gate", "columns": ["Gate", "Entries", "Exits"], "rows": [[text_of(value) for value in row] for row in gates.rows]},
                  {"title": "Busiest", "columns": [], "rows": _busiest(maker)}]
        return {
            "title": f"Zirp {kind} summary, {maker.site_name()}, {covers}"[:200],
            "headline": f"{money(earned)} collected. {_compared(earned, earlier, before)}",
            "tables": [table for table in tables if table["rows"]],
            "status": f"{format_when(now, policy, zone=True)}: {state['status']['text'].rstrip('.')}.",
            "items": lines[:ITEMS_SHOWN] + ([f"and {more} more"] if more > 0 else []),
            "stale": state["stale"],
            "link": address,
            "foot": ["The link opens on the site's own network, or over its VPN.",
                     "You get this because an administrator of the car park added your address under Settings, Owner digest."]}


def as_text(made: dict[str, Any]) -> str:
    """Lines instead of columns: a phone's mail program does not keep columns of plain text straight."""
    out = [made["headline"], ""]
    for table in made["tables"]:
        if table["title"]:
            out.append(table["title"])
        for name, *values in table["rows"]:
            labels = table["columns"][1:]
            if not labels:
                out.append(f"  {name}: {values[0]}")
            elif table["title"]:
                out.append(f"  {name}: " + ", ".join(f"{label.lower()} {value}" for label, value in zip(labels, values)))
            else:
                out.append(f"  {name}: {values[0]} (a week before: {values[1]})")
        out.append("")
    out += [made["status"], *(f"  - {line}" for line in made["items"])]
    if made["stale"]:
        out += ["", "Some numbers may be missing or late:", *(f"  - {line}" for line in made["stale"])]
    return "\n".join([*out, "", f"Manager view: {made['link']}", "", *made["foot"]])


def as_html(made: dict[str, Any]) -> str:
    """The same words with real tables. No picture, script or address outside the site."""
    e = escape
    side = lambda place: "left" if place == 0 else "right"  # noqa: E731

    def table(part: dict[str, Any]) -> str:
        head = "".join(f'<th style="text-align:{side(n)};padding:6px 4px;color:#5b6472;font-weight:600;font-size:12px">{e(label)}</th>'
                       for n, label in enumerate(part["columns"]))
        keep = ";white-space:nowrap" if part["columns"] else ""      # an amount stays on one line; a sentence may break
        rows = "".join("<tr>" + "".join(f'<td style="text-align:{side(n)};padding:6px 4px;border-top:1px solid #e4e7ec{keep if n else ""}">{e(value)}</td>'
                                        for n, value in enumerate(row)) + "</tr>" for row in part["rows"])
        title = f'<h2 style="font-size:15px;margin:22px 0 4px">{e(part["title"])}</h2>' if part["title"] else ""
        return f'{title}<table width="100%" cellspacing="0" style="border-collapse:collapse;font-size:14px">{f"<tr>{head}</tr>" if head else ""}{rows}</table>'

    listed = lambda lines: f'<ul style="margin:6px 0;padding-left:20px">{"".join(f"<li>{e(line)}</li>" for line in lines)}</ul>' if lines else ""  # noqa: E731
    stale = f'<p style="margin:14px 0 0">Some numbers may be missing or late:</p>{listed(made["stale"])}' if made["stale"] else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head><body style="margin:0;padding:16px;font-family:Segoe UI,Arial,sans-serif;color:#0b1e43;background:#ffffff">'
            f'<div style="max-width:560px;margin:0 auto"><p style="font-size:12px;color:#5b6472;margin:0">{e(made["title"])}</p>'
            f'<h1 style="font-size:19px;margin:6px 0 14px">{e(made["headline"])}</h1>{"".join(table(part) for part in made["tables"])}'
            f'<h2 style="font-size:15px;margin:22px 0 4px">Now</h2><p style="margin:0">{e(made["status"])}</p>{listed(made["items"])}{stale}'
            f'<p style="margin:22px 0"><a href="{e(made["link"])}" style="color:#1554c0">Open the Manager view</a></p>'
            f'<p style="font-size:12px;color:#5b6472">{"<br>".join(e(line) for line in made["foot"])}</p></div></body></html>')


# ------------------------------------------------------------------ sending

def queue_due(db: Session, now: datetime | None = None) -> int:
    """Make the digests that are due and put them in the queue, each once. Returns how many."""
    now, cfg, queued = now or datetime.now(timezone.utc), read(db), 0
    wanted = due(cfg, now, site_policy(db)) if cfg[DAILY] or cfg[WEEKLY] else []
    for kind, day in wanted:
        key = f"digest:{kind}:{day.isoformat()}"
        if db.scalar(select(StaffNotification.id).where(StaffNotification.dedupe_key == key)) or not modules.is_enabled("reports", db):
            continue
        made = content(db, kind, day, now)
        note = StaffNotification(kind=OWNER_DIGEST, title=made["title"], body=json.dumps(made), dedupe_key=key, created_at=now)
        db.add(note)
        try:
            db.flush()
        except IntegrityError:               # a second Site Service was first
            db.rollback()
            continue
        db.add_all(NotificationDelivery(notification_id=note.id, channel="email", recipient=to, text=as_text(made), status=PENDING, next_attempt_at=now)
                   for to in active(cfg))
        db.commit()
        queued += 1
    return queued


def queue_due_once() -> int:
    """For the delivery loop. After a failure it waits a few minutes, not seconds."""
    global _not_before
    from app.db import short_session

    if time.monotonic() < _not_before:
        return 0
    try:
        with short_session() as db:
            return queue_due(db)
    except Exception:
        _not_before = time.monotonic() + RETRY_SECONDS
        raise


def send_sample(db: Session, to: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """The newest digest, now, to one saved recipient or to all that are switched on."""
    from app.services import alerts

    now, cfg = now or datetime.now(timezone.utc), read(db)
    saved = {row["to"].lower(): row["to"] for row in cfg["recipients"]}
    if to is not None and to.strip().lower() not in saved:
        raise ValueError("Save this recipient first, then send the sample.")
    targets = active(cfg) if to is None else [saved[to.strip().lower()]]
    if not targets:
        raise ValueError("Add a recipient and save first.")
    kind = WEEKLY if cfg[WEEKLY] and not cfg[DAILY] else DAILY
    made = content(db, kind, as_site_local(now, site_policy(db)).date(), now)
    failed = []
    for target in targets:
        try:
            alerts.send_email(target, f"Sample: {made['title']}", as_text(made), html=as_html(made))
        except alerts.AlertSendError as exc:
            failed.append(f"{target}: {exc}")
        except Exception as exc:  # noqa: BLE001 - said on the screen, without what it holds
            log.warning("a digest sample could not be sent: %s", type(exc).__name__)
            failed.append(f"{target}: it could not be sent")
    if failed:
        return {"ok": False, "error": "\n".join(failed)}
    return {"ok": True, "message": f"Sample sent to {', '.join(targets)}. Check that it arrived."}


def view(db: Session, now: datetime | None = None) -> dict[str, Any]:
    from app.services.email_sender import missing

    now, cfg, policy = now or datetime.now(timezone.utc), read(db), site_policy(db)
    last = db.scalar(select(StaffNotification).where(StaffNotification.kind == OWNER_DIGEST).order_by(StaffNotification.id.desc()).limit(1))
    said = "None has been sent yet."
    if last is not None:
        rows = list(db.scalars(select(NotificationDelivery).where(NotificationDelivery.notification_id == last.id)))
        sent = sum(row.status == SENT for row in rows)
        said = f"Last one, {format_when(last.created_at, policy)}: sent to {sent} of {len(rows)}."
        if any(row.status in (PENDING, RETRY, SENDING) for row in rows):
            said += " Zirp is still trying the rest."
        if problem := next((row.last_error for row in rows if row.status != SENT and row.last_error), ""):
            said += " " + problem.split(": ", 1)[-1]
    empty = missing()
    return {**{name: cfg[name] for name in ("daily", "weekly", "time", "weekday", "recipients", "link")},
            "default_link": link({**cfg, "link": ""}).removesuffix("/admin"),
            "next": {kind: _next(kind, cfg, now, policy) for kind in (DAILY, WEEKLY)}, "last": said,
            "problem": f"E-mail is not set up yet: fill in \"{empty}\" under Integrations, E-mail." if empty else
            "" if modules.is_enabled("reports", db) else "The Reports module is switched off, so no digest is sent."}
