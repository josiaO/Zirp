"""The dashboard's summary for one period: traffic, money, gate health.

Everything is read from PostgreSQL (the site's one source of truth), in site
local time. A period is "today", "yesterday", "7d" or "30d"; today and
yesterday break down by hour, the longer periods by day. Each headline figure
comes with the same figure for the period before, cut at the same point (today
so far is compared with yesterday up to the same time), so a change means a
real change and not a shorter day.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    AccessDecision,
    Camera,
    GateCommandRecord,
    ManualOpenEvent,
    ParkingSession,
    PaymentTransaction,
)
from app.services.kiosk_lookup import format_stay
from app.services.simulation import OPEN_STATUSES
from app.services.site_policy import as_site_local, format_money, site_policy

PERIODS = ("today", "yesterday", "7d", "30d")
CONNECTED_CAMERA_STATES = ("SDK_CONNECTED", "VIDEO_CONNECTED")
METHOD_NAMES = {
    "CASH": "Cash", "KIOSK_CASH": "Cash", "OPERATOR_CASH": "Cash",
    "MOBILE_MONEY": "Mobile money", "CLICKPESA": "Mobile money", "MOBILE": "Mobile money",
    "CARD": "Card", "SUBSCRIPTION": "Subscription",
}


def period_bounds(period: str, now: datetime, policy: dict) -> dict[str, Any]:
    """Start, end and bucket size of ``period`` in UTC, with the period before it."""
    period = period if period in PERIODS else "today"
    local_now = as_site_local(now, policy)
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        start, step, buckets = midnight, timedelta(hours=1), 24
    elif period == "yesterday":
        start, step, buckets = midnight - timedelta(days=1), timedelta(hours=1), 24
    else:
        days = 7 if period == "7d" else 30
        start, step, buckets = midnight - timedelta(days=days - 1), timedelta(days=1), days
    end = start + step * buckets
    # Compare like with like: a period still running is compared with the
    # period before up to the same point.
    elapsed = min(local_now, end) - start
    previous_start = start - (end - start)
    return {
        "period": period,
        "start": start.astimezone(timezone.utc),
        "end": end.astimezone(timezone.utc),
        "until": min(local_now, end).astimezone(timezone.utc),
        "step": step,
        "buckets": buckets,
        "previous_start": previous_start.astimezone(timezone.utc),
        "previous_until": (previous_start + elapsed).astimezone(timezone.utc),
        "local_start": start,
    }


def _bucket(when: datetime | None, bounds: dict) -> int | None:
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    index = int((when - bounds["start"]) // bounds["step"])
    return index if 0 <= index < bounds["buckets"] else None


def _labels(bounds: dict) -> list[str]:
    start = bounds["local_start"]
    if bounds["step"] == timedelta(hours=1):
        return [f"{hour:02d}" for hour in range(bounds["buckets"])]
    return [(start + timedelta(days=i)).strftime("%d %b") for i in range(bounds["buckets"])]


def _count(db: Session, column, start: datetime, until: datetime) -> int:
    return int(db.scalar(select(func.count()).select_from(column.class_).where(column >= start, column < until)) or 0)


def _revenue(db: Session, start: datetime, until: datetime) -> float:
    return float(db.scalar(
        select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
            PaymentTransaction.status == "SUCCEEDED",
            PaymentTransaction.confirmed_at >= start,
            PaymentTransaction.confirmed_at < until,
        )
    ) or 0)


def _average_stay(db: Session, start: datetime, until: datetime) -> int | None:
    rows = db.execute(
        select(ParkingSession.entry_time, ParkingSession.exit_time).where(
            ParkingSession.exit_time >= start, ParkingSession.exit_time < until,
        )
    ).all()
    stays = [(_aware(exit_at) - _aware(entry_at)).total_seconds() for entry_at, exit_at in rows if entry_at and exit_at]
    stays = [s for s in stays if s >= 0]
    return int(sum(stays) / len(stays)) if stays else None


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _change(now_value: float, before: float) -> dict[str, Any]:
    if before <= 0:
        return {"before": before, "percent": None}
    return {"before": before, "percent": round((now_value - before) * 100.0 / before)}


def dashboard_summary(db: Session, period: str = "today", now: datetime | None = None) -> dict[str, Any]:
    policy = site_policy(db)
    now = now or datetime.now(timezone.utc)
    b = period_bounds(period, now, policy)
    start, end, until = b["start"], b["end"], b["until"]
    labels = _labels(b)
    n = b["buckets"]
    current = _bucket(until - timedelta(microseconds=1), b) if until > start else -1
    current = n - 1 if current is None else current

    # ---- Traffic ------------------------------------------------------------
    entries = [0] * n
    exits = [0] * n
    kinds: Counter[str] = Counter()
    for entry_at, kind in db.execute(
        select(ParkingSession.entry_time, ParkingSession.parker_kind).where(
            ParkingSession.entry_time >= start, ParkingSession.entry_time < end)
    ).all():
        i = _bucket(entry_at, b)
        if i is not None:
            entries[i] += 1
            kinds[(kind or "CASUAL").upper()] += 1
    for (exit_at,) in db.execute(
        select(ParkingSession.exit_time).where(ParkingSession.exit_time >= start, ParkingSession.exit_time < end)
    ).all():
        i = _bucket(exit_at, b)
        if i is not None:
            exits[i] += 1

    # Cars inside at the end of each hour/day. A visit with no exit time that
    # is no longer open was closed without a recorded exit: it is left out
    # rather than counted inside for ever.
    inside: list[int | None] = [0] * n
    stays = db.execute(
        select(ParkingSession.entry_time, ParkingSession.exit_time, ParkingSession.status).where(
            ParkingSession.entry_time < end,
            or_(ParkingSession.exit_time >= start,
                and_(ParkingSession.exit_time.is_(None), ParkingSession.status.in_(tuple(OPEN_STATUSES)))),
        )
    ).all()
    for i in range(n):
        if i > current:
            inside[i] = None
            continue
        edge = min(start + b["step"] * (i + 1), until)
        inside[i] = sum(
            1 for entry_at, exit_at, _status in stays
            if entry_at and _aware(entry_at) < edge and (exit_at is None or _aware(exit_at) >= edge)
        )
    inside_now = int(db.scalar(
        select(func.count(ParkingSession.id)).where(ParkingSession.status.in_(tuple(OPEN_STATUSES)))
    ) or 0)
    unpaid_inside = int(db.scalar(
        select(func.count(ParkingSession.id)).where(
            ParkingSession.status.in_(("ACTIVE", "OPEN", "WAITING_RECEIPT")),
            ParkingSession.parker_kind == "CASUAL",
        )
    ) or 0)

    # ---- Money ------------------------------------------------------------
    revenue = [0.0] * n
    methods: dict[str, dict[str, float]] = defaultdict(lambda: {"count": 0, "amount": 0.0})
    for confirmed_at, amount, method in db.execute(
        select(PaymentTransaction.confirmed_at, PaymentTransaction.amount, PaymentTransaction.method).where(
            PaymentTransaction.status == "SUCCEEDED",
            PaymentTransaction.confirmed_at >= start, PaymentTransaction.confirmed_at < end)
    ).all():
        i = _bucket(confirmed_at, b)
        if i is None:
            continue
        value = float(amount or 0)
        revenue[i] += value
        name = METHOD_NAMES.get(str(method or "").upper(), str(method or "Other").replace("_", " ").capitalize())
        methods[name]["count"] += 1
        methods[name]["amount"] += value
    failed_payments = int(db.scalar(
        select(func.count(PaymentTransaction.id)).where(
            PaymentTransaction.status.in_(("FAILED", "CANCELLED", "MISMATCH")),
            PaymentTransaction.created_at >= start, PaymentTransaction.created_at < end)
    ) or 0)

    # ---- Gates and health ----------------------------------------------------
    decisions = {"opened_automatically": 0, "opened_by_operator": 0, "held": 0}
    latency_sum = [0] * n
    latency_count = [0] * n
    for created_at, opened, automatic, latency in db.execute(
        select(AccessDecision.created_at, AccessDecision.barrier_opened, AccessDecision.automatic,
               AccessDecision.latency_ms).where(AccessDecision.created_at >= start, AccessDecision.created_at < end)
    ).all():
        if opened:
            decisions["opened_automatically" if automatic else "opened_by_operator"] += 1
        else:
            decisions["held"] += 1
        i = _bucket(created_at, b)
        if i is not None and latency and latency > 0:
            latency_sum[i] += int(latency)
            latency_count[i] += 1
    decision_ms = [
        (round(latency_sum[i] / latency_count[i]) if latency_count[i] else None) for i in range(n)
    ]
    commands: Counter[str] = Counter()
    for state, ok in db.execute(
        select(GateCommandRecord.state, GateCommandRecord.ok).where(
            GateCommandRecord.created_at >= start, GateCommandRecord.created_at < end,
            GateCommandRecord.dry_run.is_(False))
    ).all():
        commands["worked" if ok or state == "ACCEPTED" else "failed"] += 1
    manual_opens = _count(db, ManualOpenEvent.created_at, start, end)
    cameras = list(db.scalars(select(Camera).where(Camera.enabled.is_(True))).all())
    cameras_online = sum(1 for c in cameras if c.status in CONNECTED_CAMERA_STATES)

    # ---- Headline figures, each against the period before ------------------
    prev_start, prev_until = b["previous_start"], b["previous_until"]
    entries_total, exits_total, revenue_total = sum(entries), sum(exits), sum(revenue)
    entries_before = _count(db, ParkingSession.entry_time, prev_start, prev_until)
    exits_before = _count(db, ParkingSession.exit_time, prev_start, prev_until)
    revenue_before = _revenue(db, prev_start, prev_until)
    stay = _average_stay(db, start, until)
    stay_before = _average_stay(db, prev_start, prev_until)
    busiest = max(range(n), key=lambda i: entries[i]) if entries_total else None

    return {
        "period": b["period"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "generated_at": now.isoformat(),
        "currency": policy.get("currency"),
        "labels": labels,
        "bucket": "hour" if b["step"] == timedelta(hours=1) else "day",
        "current_bucket": current,
        "figures": {
            "inside_now": inside_now,
            "unpaid_inside": unpaid_inside,
            "entries": {"value": entries_total, **_change(entries_total, entries_before)},
            "exits": {"value": exits_total, **_change(exits_total, exits_before)},
            "revenue": {"value": revenue_total, "label": format_money(revenue_total, policy),
                        **_change(revenue_total, revenue_before)},
            "average_stay": {"value": stay, "label": format_stay(stay) if stay is not None else "—",
                             **_change(float(stay or 0), float(stay_before or 0))},
            "busiest": labels[busiest] if busiest is not None else "",
        },
        "traffic": {"entries": entries, "exits": exits, "inside": inside},
        "visitors": [{"kind": kind, "count": count} for kind, count in kinds.most_common()],
        "money": {
            "revenue": [round(value, 2) for value in revenue],
            "methods": sorted(
                ({"method": name, "count": int(v["count"]), "amount": round(v["amount"], 2),
                  "label": format_money(v["amount"], policy)} for name, v in methods.items()),
                key=lambda row: -row["amount"],
            ),
            "failed": failed_payments,
        },
        "health": {
            "decisions": decisions,
            "decision_ms": decision_ms,
            "gate_commands": {"worked": commands["worked"], "failed": commands["failed"]},
            "manual_opens": manual_opens,
            "cameras": {"online": cameras_online, "enabled": len(cameras)},
        },
    }
