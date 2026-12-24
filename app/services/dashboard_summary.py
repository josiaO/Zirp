"""The dashboard's summary for one period: traffic, money, gate health.

Everything is read from PostgreSQL (the site's one source of truth), in site
local time. A period is "today", "yesterday", "7d" or "30d"; today and
yesterday break down by hour, the longer periods by day. Each headline figure
comes with the same figure for the period before, cut at the same point (today
so far is compared with yesterday up to the same time), so a change means a
real change and not a shorter day. What counts as an entry, as money and so on
is defined in app/services/figures.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models import (
    AccessDecision,
    Camera,
    GateCommandRecord,
)
from app.services import figures
from app.services.kiosk_lookup import format_stay
from app.services.site_policy import as_site_local, format_money, site_policy

PERIODS = ("today", "yesterday", "7d", "30d")
MANAGER_PERIODS = ("today", "7d", "30d", "week", "month")      # this week from Monday, this month from the 1st
CONNECTED_CAMERA_STATES = ("SDK_CONNECTED", "VIDEO_CONNECTED")


def period_bounds(period: str, now: datetime, policy: dict) -> dict[str, Any]:
    """Start, end and bucket size of ``period`` in UTC, with the period before it."""
    period = period if period in (*PERIODS, *MANAGER_PERIODS) else "today"
    local_now = as_site_local(now, policy)
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        start, step, buckets = midnight, timedelta(hours=1), 24
    elif period == "yesterday":
        start, step, buckets = midnight - timedelta(days=1), timedelta(hours=1), 24
    elif period == "week":
        start, step, buckets = midnight - timedelta(days=midnight.weekday()), timedelta(days=1), 7
    elif period == "month":
        start = midnight.replace(day=1)
        step, buckets = timedelta(days=1), ((start + timedelta(days=32)).replace(day=1) - start).days
    else:
        days = 7 if period == "7d" else 30
        start, step, buckets = midnight - timedelta(days=days - 1), timedelta(days=1), days
    end = start + step * buckets
    # Compare like with like: a period still running is compared with the
    # period before up to the same point.
    elapsed = min(local_now, end) - start
    previous_start = (start - timedelta(days=1)).replace(day=1) if period == "month" else start - (end - start)
    return {
        "period": period,
        "start": start.astimezone(timezone.utc),
        "end": end.astimezone(timezone.utc),
        "until": min(local_now, end).astimezone(timezone.utc),
        "step": step,
        "buckets": buckets,
        "previous_start": previous_start.astimezone(timezone.utc),
        # A shorter month ends before the same day of this one.
        "previous_until": min(previous_start + elapsed, start).astimezone(timezone.utc),
        "local_start": start,
    }


def _labels(bounds: dict) -> list[str]:
    start = bounds["local_start"]
    if bounds["step"] == timedelta(hours=1):
        return [f"{hour:02d}" for hour in range(bounds["buckets"])]
    return [(start + timedelta(days=i)).strftime("%d %b") for i in range(bounds["buckets"])]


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
    edges = figures.edges(b["local_start"], b["step"], n)
    find = figures.bucket_of(edges)
    current = max(0, sum(1 for edge in edges[:-1] if edge < until) - 1) if until > start else -1

    # ---- Traffic and money: app/services/figures says what counts -----------
    traffic = figures.traffic(db, edges)
    now_inside = figures.inside_now(db)
    takings = figures.takings(db, start, end)
    revenue = [0.0] * n
    for slot, bucket in takings.by(lambda row: row.slot).items():
        i = find(slot)
        if i is not None:
            revenue[i] += float(bucket.amount)

    # ---- Gates and health ----------------------------------------------------
    decisions = {"opened_automatically": 0, "opened_by_operator": 0, "held": 0}
    latency_sum = [0] * n
    latency_count = [0] * n
    slot = figures.slot_of(AccessDecision.created_at).label("slot")
    timed = AccessDecision.latency_ms > 0
    for at, opened, automatic, count, timed_count, timed_sum in db.execute(
        select(slot, AccessDecision.barrier_opened, AccessDecision.automatic, func.count(AccessDecision.id),
               func.sum(case((timed, 1), else_=0)), func.sum(case((timed, AccessDecision.latency_ms), else_=0)))
        .where(AccessDecision.created_at >= start, AccessDecision.created_at < end)
        .group_by(slot, AccessDecision.barrier_opened, AccessDecision.automatic)
    ).all():
        decisions[("opened_automatically" if automatic else "opened_by_operator") if opened else "held"] += count
        i = find(at)
        if i is not None:
            latency_sum[i] += int(timed_sum or 0)
            latency_count[i] += int(timed_count or 0)
    decision_ms = [
        (round(latency_sum[i] / latency_count[i]) if latency_count[i] else None) for i in range(n)
    ]
    commands: Counter[str] = Counter()
    for state, ok, count in db.execute(
        select(GateCommandRecord.state, GateCommandRecord.ok, func.count(GateCommandRecord.id)).where(
            GateCommandRecord.created_at >= start, GateCommandRecord.created_at < end,
            GateCommandRecord.dry_run.is_(False)).group_by(GateCommandRecord.state, GateCommandRecord.ok)
    ).all():
        commands["worked" if ok or state == "ACCEPTED" else "failed"] += count
    cameras = list(db.scalars(select(Camera).where(Camera.enabled.is_(True))).all())
    cameras_online = sum(1 for c in cameras if c.status in CONNECTED_CAMERA_STATES)

    # ---- Headline figures, each against the period before ------------------
    prev_start, prev_until = b["previous_start"], b["previous_until"]
    entries_total, revenue_total = sum(traffic.entries), float(takings.total.amount)
    left, left_before = figures.exits(db, start, end), figures.exits(db, prev_start, prev_until)
    entries_before = figures.entries(db, prev_start, prev_until)
    revenue_before = float(figures.collected(db, prev_start, prev_until).amount)
    stay = left.average_stay
    busiest = max(range(n), key=lambda i: traffic.entries[i]) if entries_total else None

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
            "inside_now": now_inside.count,
            "unpaid_inside": now_inside.unpaid,
            "entries": {"value": entries_total, **_change(entries_total, entries_before)},
            "exits": {"value": left.count, **_change(left.count, left_before.count)},
            "revenue": {"value": revenue_total, "label": format_money(revenue_total, policy),
                        **_change(revenue_total, revenue_before)},
            "average_stay": {"value": stay, "label": format_stay(stay) if stay is not None else "—",
                             **_change(float(stay or 0), float(left_before.average_stay or 0))},
            "busiest": labels[busiest] if busiest is not None else "",
        },
        "traffic": {"entries": traffic.entries, "exits": traffic.exits,
                    # The hours and days still to come are not drawn.
                    "inside": [count if i <= current else None for i, count in enumerate(traffic.inside)]},
        "visitors": [{"kind": kind, "count": count} for kind, count in traffic.kinds.items()],
        "money": {
            "revenue": [round(value, 2) for value in revenue],
            "methods": [{"method": name, "count": v.count, "amount": float(v.amount),
                         "label": format_money(v.amount, policy)} for name, v in takings.by_method().items()],
            "failed": figures.failed_payments(db, start, end),
        },
        "health": {
            "decisions": decisions,
            "decision_ms": decision_ms,
            "gate_commands": {"worked": commands["worked"], "failed": commands["failed"]},
            "manual_opens": figures.manual_opens(db, start, end),
            "cameras": {"online": cameras_online, "enabled": len(cameras)},
        },
    }
