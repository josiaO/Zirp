"""The desktop's Manager page against the real routes: the same numbers, nothing but reading, and no plate before an item is opened."""

from __future__ import annotations

import os
import re
from functools import partial

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.desktop import common, i18n  # noqa: E402
from app.desktop import manager as desktop  # noqa: E402
from app.desktop.theme import APPEARANCES, apply_appearance  # noqa: E402
from app.models import AuditLog  # noqa: E402
from app.services import manager_items, manager_view  # noqa: E402
from tests.test_figures import NOW  # noqa: E402
from tests.test_manager_view import _calm_server, client, sqlite_db  # noqa: E402,F401

_APP = QApplication.instance() or QApplication([])
PLATE = re.compile(r"TEST\d+")


class Refused(Exception):
    pass


class RealRoutes:
    """The desktop's client over the real routes, as one role. It can only read: a write would be an AttributeError."""

    def __init__(self, http, headers, held):
        self.http, self.headers, self.held, self.asked = http, headers, held, []

    def can(self, permission):
        return permission in self.held

    def get(self, path, **_more):
        self.asked.append(path)
        answer = self.http.get(path, headers=self.headers)
        if answer.status_code != 200:
            raise Refused(str(answer.status_code))
        return answer.json()


def _page(client, monkeypatch, role="Manager"):  # noqa: F811
    http, tokens = client
    api = RealRoutes(http, tokens[role], {"manager.view", "reports.view", *(("manager.plates",) if role == "Manager" else ())})
    monkeypatch.setattr(desktop, "api", api)
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    for module, name in ((manager_view, "summary"), (manager_view, "trends"), (manager_items, "items"), (manager_items, "item")):
        monkeypatch.setattr(module, name, partial(getattr(module, name), now=NOW))        # the day the test data is about
    page = desktop.ManagerPage()
    page.refresh()
    return page, api


@pytest.fixture()
def manager(client, monkeypatch):  # noqa: F811
    page, api = _page(client, monkeypatch)
    yield page, api
    page.close()


def _rows(place):
    place = getattr(place, "table", place)
    return [[place.item(r, c).text() for c in range(place.columnCount()) if place.item(r, c)] for r in range(place.rowCount())]


def _texts(place):
    found = [widget.text() for kind in (QLabel, QPushButton) for widget in place.findChildren(kind)]
    return found + [text for table in place.findChildren(QTableWidget) for row in _rows(table) for text in row]


def test_the_page_shows_the_numbers_of_the_back_office(manager):
    page, api = manager
    page.set_period("month")
    assert api.asked[-1] == "/manager/summary?period=month"
    body = api.get("/manager/summary?period=month")
    money, tiles = body["money"], page.tiles
    assert page.sentence.text() == body["status"]["text"] and page.as_of.text() == f"Data as of {body['as_of']}"
    assert page.today.value.text() == money["today"]["label"] and tiles["collected"].value.text() == money["period"]["label"]
    assert tiles["at_risk"].value.text() == money["at_risk"]["label"] and tiles["month"].value.text() == money["month"]["label"]
    assert tiles["entries"].value.text() == str(body["traffic"]["entries"]["value"]) and body["traffic"]["entries"]["value"] > 0
    assert tiles["manual"].value.text() == str(body["leaks"]["manual"]["count"]) != "0"
    gates = body["traffic"]["gates"]
    assert _rows(page.cards["gates"]) == [[row["name"], str(row["entries"]), str(row["exits"])] for row in gates]
    assert sum(row["entries"] for row in gates) == body["traffic"]["entries"]["value"]
    for card, name in (("methods", "methods"), ("taken_by", "taken_by"), ("money_gates", "gates")):
        assert _rows(page.cards[card]) == [[row["name"], str(row["count"]), row["label"]] for row in money["period"][name]], card
    assert len(_rows(page.line)) == 30 and page.line.chart.data.series[0].values == body["line"]["amounts"]
    assert "estimate" in tiles["manual"].change.text().lower() or not body["leaks"]["manual"]["estimate"]


def test_every_number_says_what_it_counts(manager):
    page, _api = manager
    page.show_view("trends")
    tiles = page.findChildren(desktop.Figure)
    assert len(tiles) > 30
    assert not [tile.accessibleName() for tile in tiles if not tile.toolTip()]
    assert not [name for cards in (page.cards, page.trends.cards) for name, card in cards.items() if not card.toolTip()]


def test_trends(manager):
    page, api = manager
    page.show_view("trends")
    page.trends._set_days("90")
    assert api.asked[-1] == "/manager/trends?days=90" and page.overview.isHidden()
    body = api.get("/manager/trends?days=90")
    assert len(_rows(page.trends.cards["line"])) == 90
    assert page.trends.figures["month_money"].value.text() == body["month"]["money"]["label"]


def test_a_list_has_no_plate_and_an_item_is_asked_for_once(manager, sqlite_db):  # noqa: F811
    page, api = manager
    looks = select(AuditLog).where(AuditLog.action == "manager.item_view")
    before = len(sqlite_db.scalars(looks).all())
    page.open_list("exits", "month")
    page.list._turn(0)
    assert page.list.rows and not PLATE.search(" ".join(_texts(page)))
    assert not [path for path in api.asked if re.search(r"/items/", path)] and len(sqlite_db.scalars(looks).all()) == before
    page.list.table.selectRow(0)
    page.list.open_item.click()
    item = page.list.item
    assert PLATE.fullmatch(item.plate.text()) and "There is no photo of this." in item.photo.text()
    assert len(sqlite_db.scalars(looks).all()) == before + 1
    item.reject()
    assert not PLATE.search(" ".join(_texts(page)))          # nor does it stay in the closed window
    page.list.reject()


def test_an_owner_cannot_open_an_item(client, monkeypatch):  # noqa: F811
    page, api = _page(client, monkeypatch, "Owner")
    page.open_list("exits", "month")
    page.list.table.selectRow(0)
    page.list._look()                                        # a double click
    assert page.list.open_item.isHidden() and page.list.note.isHidden()
    assert not [path for path in api.asked if "/items/" in path]
    page.close()


def test_every_tile_opens_its_own_list(manager):
    page, api = manager
    page.set_period("7d")
    for tile in page.overview.findChildren(desktop.Figure):
        if tile._open:
            count = len(api.asked)
            QTest.keyClick(tile, Qt.Key.Key_Return)          # without a mouse
            assert len(api.asked) == count + 1
            kind = re.search(r"kind=(\w+)&period=(\w+)", api.asked[-1])
            assert kind.group(1) in manager_items.KINDS, api.asked[-1]
            shown = page.list.title.text().rsplit(" ", 1)[-1]
            if tile.help == kind.group(1):
                assert shown == tile.value.text() or not tile.value.text().replace(",", "").isdigit(), tile.accessibleName()
    page.list.reject()


def test_old_numbers_stay_and_are_called_old(manager, monkeypatch):
    page, api = manager
    shown, as_of = page.today.value.text(), page.as_of.text()

    def down(_path, **_more):
        raise Refused("no answer")
    monkeypatch.setattr(api, "get", down)
    page.refresh()
    assert not page.problem.isHidden() and page.problem.text().startswith("Not updated: ")
    assert page.today.value.text() == shown and page.as_of.text() == as_of


def test_a_silent_lane_is_said_next_to_the_numbers(manager):
    page, api = manager
    body = api.get("/manager/summary")
    assert page.stale.isHidden()
    page._show({**body, "stale": ["North: nothing new since 09:10"], "status": {"level": "down", "text": "Site is down. No exit camera is working"}})
    assert not page.stale.isHidden() and "nothing new since 09:10" in page.stale.text() and page.sign.accessibleName() == "Down"


def test_more_than_five_things_are_folded(manager):
    page, api = manager
    body = api.get("/manager/summary")
    line = {"kind": "waiting", "text": "2 payments are waiting for a decision", "who": "Supervisor", "count": 2, "age": "3 h",
            "link": {"page": "items", "kind": "waiting"}}
    page._show({**body, "attention": [line] * 7})
    assert page.lines.count() == 5 and page.show_all.text() == "Show all 7"
    page.show_all.click()
    assert page.lines.count() == 7
    page.lines.itemAt(6).widget()._open()
    assert "kind=waiting" in api.asked[-1] and "For 3 h · Supervisor handles this" in _texts(page.lines.itemAt(0).widget())
    page.list.reject()


def test_a_site_can_be_chosen(manager):
    page, api = manager
    assert page.site_box.isHidden()                          # one site: nothing to choose
    body = api.get("/manager/summary")
    page._show({**body, "all_sites": [{"id": 1, "name": "One"}, {"id": 2, "name": "Two"}]})
    assert not page.site_box.isHidden() and page.site_box.count() == 3
    page.site_box.setCurrentIndex(1)
    assert "site=1" in [path for path in api.asked if "summary" in path][-1]


def test_it_fits_every_width_and_theme(manager):
    page, _api = manager
    page.show()
    try:
        for theme in APPEARANCES:
            apply_appearance(_APP, theme)
            for width in (1900, 1366, 780):                  # and it becomes narrow again
                page.resize(width, 900)
                _APP.processEvents()
                assert page.minimumSizeHint().width() <= 780 and page.width() == width, (theme, width)
                assert not [card for card in page.overview.findChildren(desktop.ChartCard) if card.isVisible() and card.geometry().right() > width]
    finally:
        apply_appearance(_APP, "Light")


def test_kiswahili_has_every_word_of_the_server():
    """What the server writes in English on this page: titles, helps and the sentences of tests/test_manager_view."""
    words = {*manager_items.HELP.values(), *(kind.title for kind in manager_items.KINDS.values()), *desktop.WEEKDAYS,
             "2 things need you", "1 thing needs you", "All good at 09:00", "3 cars have been inside for more than 24 hours",
             "No contact with the lane PC of North and South since 09:10", "North exit camera offline since 11:45", "Last backup 3 days ago",
             "6 cars were let through by hand 3 times or more in 30 days", "Site is down. No exit camera is working since 09:10"}
    try:
        i18n.set_language("sw")
        assert not [text for text in words if i18n.tr(text) == text]
        assert desktop.said("Second site: No exit camera is working") == "Second site: Hakuna kamera ya kutoka inayofanya kazi"
        assert "exit" not in i18n.tr("Site is down. No exit camera is working since 09:10")
    finally:
        i18n.set_language("en")
