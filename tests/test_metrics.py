"""GET /metrics, and the limit it helps to watch: one Site Service process per site."""

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path

import pytest

from app.services import decision_loop, metrics

REPO = Path(__file__).resolve().parents[1]
LINE = re.compile(r'^[a-z_]+(\{[a-z]+="[^"]*"(,[a-z]+="[^"]*")*\})? -?[0-9.e+-]+$')


def _values() -> dict[str, float]:
    text = metrics.render()
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    assert lines and all(LINE.match(line) for line in lines), text
    return {line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1]) for line in lines}


def test_the_numbers_asked_for_are_there(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=2, max_overflow=3)
    monkeypatch.setattr("app.db.engine", engine)

    async def decision(fail=False):
        await asyncio.sleep(0.02)
        assert _values()["zirp_lane_decisions_running"] == 1
        if fail:
            raise RuntimeError("no")

    before = dict(metrics._counts)
    asyncio.run(decision_loop.decide(decision()))
    with pytest.raises(RuntimeError):
        asyncio.run(decision_loop.decide(decision(fail=True)))
    with engine.connect():
        values = _values()
    assert (values["zirp_db_connections_in_use"], values["zirp_db_connections_limit"]) == (1, 5)
    assert values["zirp_lane_decisions_running"] == 0
    assert values['zirp_lane_decisions_total{result="done"}'] == before["done"] + 1
    assert values['zirp_lane_decisions_total{result="failed"}'] == before["failed"] + 1
    assert values['zirp_lane_decision_seconds{quantile="1"}'] >= 0.015
    for name in ('zirp_queue_depth{queue="plate-events"}', "zirp_disk_free_ratio", "zirp_disk_free_bytes"):
        assert name in values
    assert values["zirp_metrics_unreadable"] == 0
    assert 0 < values["zirp_disk_free_ratio"] <= 1


def test_one_unreadable_group_does_not_hide_the_others(monkeypatch):
    def broken():
        raise OSError("C:\\secret place")
        yield

    monkeypatch.setattr(metrics, "GROUPS", (broken, *metrics.GROUPS))
    values = _values()
    assert values["zirp_metrics_unreadable"] == 1 and "zirp_disk_free_ratio" in values
    assert "secret" not in metrics.render()


def test_metrics_need_a_sign_in_and_are_not_on_the_internet():
    from fastapi.testclient import TestClient

    from app.api_main import app
    from app.services.public_ingress import is_public_path

    client = TestClient(app)          # no lifespan: only the answer of the guard matters
    assert client.get("/metrics").status_code == 401
    assert not is_public_path("/metrics", "GET")
    route = next(r for r in app.routes if getattr(r, "path", "") == "/metrics")
    app.dependency_overrides.update({d.call: (lambda: None) for d in route.dependant.dependencies})
    try:
        answer = client.get("/metrics")
    finally:
        app.dependency_overrides.clear()
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/plain")
    assert "zirp_queue_depth" in answer.text


def test_the_site_service_starts_exactly_one_worker():
    """Sign-in limits, lane stays, plate votes and the decision loop live in the process: see docs/architecture.md."""
    tree = ast.parse((REPO / "app" / "site_service.py").read_text(encoding="utf-8"))
    workers = [k.value.value for node in ast.walk(tree) if isinstance(node, ast.Call) for k in node.keywords if k.arg == "workers"]
    assert len(workers) == 2 and set(workers) == {1}
    assert "One Site Server, one process" in (REPO / "docs" / "architecture.md").read_text(encoding="utf-8")
