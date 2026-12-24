"""The desktop's Sessions list: every car inside, all visits in parts, and never the wrong car chosen."""

from __future__ import annotations

import os
from urllib.parse import parse_qs, urlsplit

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import app.desktop.main as desktop  # noqa: E402
from app.desktop import common  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def visit(n, **more):
    return {"id": n, "plate": f"TEST{n:04d}", "parker_kind": "CASUAL", "status": "ACTIVE", "receipt_status": "TAKEN",
            "entry_time": "2026-12-24T09:15:00+03:00", "exit_time": None, "currency": "TZS", "gate_id": 1, "amount_due": 1000,
            "amount_paid": 0, "due_now": 1000, "public_token": f"tok{n}", **more}


class Site:
    """Answers like the server: newest first, by part, by plate."""

    def __init__(self, inside, closed=0):
        self.inside = [visit(n) for n in inside]
        self.all = [visit(n, status="CLOSED", due_now=None) for n in range(1, closed + 1)]
        self.asked = []

    def can(self, _permission):
        return True

    def get(self, path, **_kw):
        self.asked.append(path)
        url = urlsplit(path)
        if url.path != "/sessions":
            return {}
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        rows = self.inside if query.get("open_only") else self.all
        rows = [r for r in rows if query.get("q", "") in r["plate"] and r["id"] < int(query.get("before_id", 10**9))]
        return sorted(rows, key=lambda r: -r["id"])[:int(query["limit"])]


@pytest.fixture()
def page(monkeypatch):
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    made = []

    def make(site):
        monkeypatch.setattr(desktop, "api", site)
        page = desktop.Sessions()
        made.append(page)
        page.refresh()
        return page

    yield make
    for one in made:
        one.close()


def shown(page):
    return [page.table.item(r, 0).text() for r in range(page.table.rowCount())]


def test_every_car_inside_is_listed_and_counted(page):
    site = Site(range(1, 351))
    page = page(site)
    assert len(shown(page)) == 350 and shown(page)[-1] == "TEST0001"
    assert page.count.text() == "350 inside, 350 owing"
    assert site.asked == [desktop.VISITS_INSIDE]
    assert page.older_btn.isHidden()


def test_all_visits_come_in_parts_and_a_refresh_keeps_the_older_ones(page):
    site = Site([], closed=450)
    page = page(site)
    page.which.setCurrentIndex(1)
    assert len(shown(page)) == 200 and not page.older_btn.isHidden()
    page.load_older(); page.load_older()
    assert len(shown(page)) == 450 and page.older_btn.isHidden()
    site.all.append(visit(451))
    page.refresh()
    assert len(shown(page)) == 451 and shown(page)[0] == "TEST0451" and len(set(shown(page))) == 451


def test_part_of_a_plate_narrows_the_list(page):
    page = page(Site(range(1, 40)))
    page.plate_filter.setText("test 003")
    page._list_changed()
    assert shown(page) == [f"TEST{n:04d}" for n in range(39, 29, -1)]


def test_a_car_that_left_does_not_leave_its_neighbour_chosen(page):
    site = Site([1, 2, 3])
    page = page(site)
    page._filling = True; page.table.selectRow(1); page._filling = False
    assert page.selected()["id"] == 2
    site.inside.append(visit(4))
    page.refresh()
    assert page.selected()["id"] == 2              # still the same car, one row lower
    site.inside = [r for r in site.inside if r["id"] != 2]
    page.refresh()
    assert page.selected() is None


def test_a_long_list_is_read_less_often(page):
    site = Site(range(1, desktop.LONG_LIST + 1))
    page = page(site)
    site.asked.clear()
    for _ in range(6):
        page._auto_refresh()
    assert len(site.asked) == 2


def test_an_answer_for_the_list_shown_before_is_dropped(page, monkeypatch):
    page = page(Site([1, 2], closed=5))
    waiting = []
    monkeypatch.setattr(desktop, "run_task", lambda _o, fn, done=None, **_k: waiting.append((fn, done)))
    page.refresh()                                  # inside: still on its way
    page.which.setCurrentIndex(1)                   # all visits asked
    for fn, done in reversed(waiting):
        done(fn())
    assert len(shown(page)) == 5
