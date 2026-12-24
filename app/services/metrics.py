"""``GET /metrics``: how the Site Service is doing, in the Prometheus text format.

For diagnosis: what is waiting, how long a lane decision takes, how much of the
database pool is in use, how much disk is left. Numbers only: no plates, names,
addresses or settings. Each group is read on its own; one that cannot be read is
left out and counted in ``zirp_metrics_unreadable``.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Iterable

_decisions: deque[float] = deque(maxlen=500)
_counts = {"done": 0, "failed": 0, "running": 0}
_lock = threading.Lock()


def decision_started() -> None:
    with _lock:
        _counts["running"] += 1


def decision_ended(seconds: float, *, ok: bool) -> None:
    with _lock:
        _counts["running"] -= 1
        _counts["done" if ok else "failed"] += 1
        _decisions.append(seconds)


Sample = tuple[dict[str, str], float]


def _quantiles(values: Iterable[float], scale: float = 1.0, **labels: str) -> list[Sample]:
    ordered = sorted(values)
    if not ordered:
        return []
    return [({**labels, "quantile": str(q)}, scale * ordered[min(len(ordered) - 1, int(q * len(ordered)))]) for q in (0.5, 0.95, 1)]


def _queues():
    from app.services import queues

    box = queues.parking_outbox().snapshot()
    waiting: list[Sample] = [({"queue": "plate-events"}, box["depth"])]
    for queue in (queues.VIDEO_FRAMES, queues.AI_FRAMES, queues.PARKING_EVENTS, queues.GATE_COMMANDS):
        waiting.append(({"queue": queue.name}, queue.depth()))
    yield "zirp_queue_depth", "gauge", "Work waiting in this process", waiting
    yield "zirp_plate_events_given_up", "gauge", "Plate events set aside after repeated failures", [({}, box["dead_letter"])]


def _lane_decisions():
    with _lock:
        values, counts = list(_decisions), dict(_counts)
    yield ("zirp_lane_decision_seconds", "gauge", "Whole lane decisions (lookups, receipt and barrier command), last 500",
           _quantiles(values))
    yield "zirp_lane_decisions_total", "counter", "Lane decisions since start", [
        ({"result": "done"}, counts["done"]), ({"result": "failed"}, counts["failed"])]
    yield "zirp_lane_decisions_running", "gauge", "Lane decisions under way", [({}, counts["running"])]
    from app.services import health, lane_timing

    yield ("zirp_barrier_command_seconds", "gauge", "Barrier commands, last 80",
           _quantiles(list(health._gate_latencies), 0.001))
    seen: list[Sample] = []
    for camera, stages in lane_timing.durations().items():
        seen += _quantiles(stages.get("gate_requested", ()), 0.001, camera=str(camera))
    yield "zirp_seen_to_barrier_seconds", "gauge", "From the first picture of the car to the barrier command", seen


def _database():
    from app.db import engine
    from app.services import health

    pool = engine.pool
    if hasattr(pool, "_max_overflow"):           # the PostgreSQL pool; a development SQLite file has none to run out of
        yield "zirp_db_connections_in_use", "gauge", "Database connections checked out of the pool", [({}, pool.checkedout())]
        yield ("zirp_db_connections_limit", "gauge", "The most the pool gives out at once",
               [({}, pool.size() + max(0, pool._max_overflow))])
    yield "zirp_db_query_seconds", "gauge", "Database statements, last 200", _quantiles(list(health._db_latencies), 0.001)


def _disk():
    from app.services.retention import disk_state

    state = disk_state()
    yield "zirp_disk_free_ratio", "gauge", "Free share of the fullest disk Zirp writes to", [({}, state["percent"] / 100)]
    yield "zirp_disk_free_bytes", "gauge", "Free space on that disk", [({}, state["free_bytes"])]


def _event_loop():
    from app.services import loop_monitor

    stats = loop_monitor.stats()
    if stats.get("samples"):
        yield "zirp_event_loop_lag_seconds", "gauge", "How late the main loop wakes up, last 5 minutes", [
            ({"quantile": "0.5"}, stats["p50_ms"] / 1000), ({"quantile": "0.95"}, stats["p95_ms"] / 1000),
            ({"quantile": "1"}, stats["max_ms"] / 1000)]
        yield "zirp_event_loop_stalls_total", "counter", "Stalls over 250 ms since start", [({}, stats["stalls_over_250ms"])]


GROUPS = (_queues, _lane_decisions, _database, _disk, _event_loop)


def render() -> str:
    lines: list[str] = []
    unreadable = 0

    def write(name: str, kind: str, text: str, samples: list[Sample]) -> None:
        if not samples:
            return
        lines.extend((f"# HELP {name} {text}", f"# TYPE {name} {kind}"))
        for labels, value in samples:
            inside = ",".join(f'{key}="{text_}"' for key, text_ in labels.items())
            lines.append(f"{name}{{{inside}}} {value:g}" if inside else f"{name} {value:.10g}")

    for group in GROUPS:
        try:
            for metric in list(group()):
                write(*metric)
        except Exception:
            unreadable += 1
    write("zirp_metrics_unreadable", "gauge", "Groups of numbers that could not be read", [({}, unreadable)])
    return "\n".join(lines) + "\n"
