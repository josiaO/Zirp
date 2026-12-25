"""The desktop's Daily close page: what it sends, and what it does not tell."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.desktop import common, daily_close, main  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def money(value):
    return {"value": float(value), "label": f"TZS {value:,}"}


def close(number, status="waiting", **more):
    return {"id": number, "who": "person:2", "name": "asha", "site": None, "status": status, "since_label": "14 Dec 06:00", "until_label": "14 Dec 14:00",
            "payments": 3, "expected": money(3000), "counted": money(2500), "difference": money(-500), "change_due": money(0), "note": "",
            "counted_by": "asha", "approved_by": "", "may_approve": False, "may_correct": False, "refusal": None, **more}


def report(**more):
    return {"day": "2026-12-14", "today": "2026-12-14", "currency": "TZS", "all": True,
            "uncounted": [{"who": "me", "name": "super", "own": True, "site_id": 1, "site": None, "payments": 4, "since_label": "14 Dec 06:00", "expected": None},
                          {"who": "kiosk:1", "name": "Kiosk", "own": False, "site_id": 1, "site": None, "payments": 9, "since_label": "13 Dec 20:00", "expected": money(9000)}],
            "closes": [close(5, may_approve=True, may_correct=True), close(6, refusal="You entered this count, so somebody else has to approve it.")],
            "waiting": [close(4, change_due=money(400))],
            "totals": {"closes": 2, "expected": money(6000), "counted": money(5000), "difference": money(-1000), "to_approve": 2}, **more}


class Api:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def get(self, path, **_kw):
        self.sent.append(("GET", path))
        return self.answer

    def post(self, path, body=None, **_kw):
        self.sent.append((path, body))
        return close(7, counted=money(125000))


@pytest.fixture
def page(monkeypatch):
    def make(answer):
        api = Api(answer)
        monkeypatch.setattr(daily_close, "api", api)
        for place in (daily_close, common):
            monkeypatch.setattr(place, "run_task", lambda _owner, fn, done=None, **_kw: done(fn()) if done else fn())
        found = daily_close.DailyClose()
        found.refresh()
        return found, api
    return make


def cells(table, row):
    return [table.item(row, column).text() for column in range(table.columnCount())]


def test_a_supervisor_sees_the_day(page):
    found, api = page(report())
    assert api.sent == [("GET", "/cash-closes")] and found.day.date().toString("yyyy-MM-dd") == "2026-12-14"      # the site's day
    assert "4 cash payments since 14 Dec 06:00" in found.mine_text.text()
    assert cells(found.open_table, 0) == ["Kiosk", "9", "13 Dec 20:00", "TZS 9,000"] and found.open_table.rowCount() == 1
    assert cells(found.table, 0)[3] == "TZS 3,000 (change given TZS 400)"
    assert cells(found.table, 1)[4:7] == ["TZS 2,500", "TZS 500 short", "Waiting for approval"]
    assert "TZS 1,000 short" in found.totals.text()
    assert not found.approve_btn.isEnabled()
    found.table.selectRow(2)
    assert not found.approve_btn.isEnabled() and "somebody else" in found.status.text()
    found.table.selectRow(1)
    assert found.approve_btn.isEnabled() and found.status.text() == ""
    found.approve_btn.click()
    assert ("/cash-closes/5/approve", {}) in api.sent and api.sent[-1] == ("GET", "/cash-closes?day=2026-12-14")
    found.close()


def test_own_count(page):
    found, api = page(report())
    found.amount.setText("many")
    found.save.click()
    assert [path for path, _body in api.sent] == ["GET"] and "number" in found.result.text()
    found.amount.setText("125,000")
    found.note.setText("two bags")
    found.save.click()
    assert ("/cash-closes", {"counted_amount": "125000", "note": "two bags", "site": 1}) in api.sent
    assert "counted TZS 125,000, expected TZS 3,000" in found.result.text() and found.amount.text() == ""
    found.close()


def test_count_for_a_kiosk_and_correct(page, monkeypatch):
    found, api = page(report())

    def answer(dialog):
        dialog.amount.setText("8 900")
        dialog._save()
        assert "reason" in dialog.problem.text()                # not without one
        dialog.reason.setText("box emptied")
        dialog._save()
        return QDialog.DialogCode(dialog.result())
    monkeypatch.setattr(daily_close.CountDialog, "exec", answer)
    found.open_table.selectRow(0)
    found.count_for.click()
    assert ("/cash-closes", {"who": "kiosk:1", "site": 1, "counted_amount": "8900", "note": "box emptied"}) in api.sent
    found.table.selectRow(1)
    found.correct_btn.click()
    assert ("/cash-closes/5/correct", {"counted_amount": "8900", "reason": "box emptied"}) in api.sent
    found.close()


def test_a_cashier_sees_only_their_own_part(page):
    found, _api = page(report(all=False, uncounted=[], closes=[], waiting=[], totals={"closes": 0}))
    assert found.open_box.isHidden() and found.approve_btn.isHidden() and found.correct_btn.isHidden() and found.mine_line.isHidden()
    assert found.mine_text.text() == "You have no cash to count." and found.totals.text() == "No closes on this day."
    found.close()


@pytest.mark.parametrize("text,amount", [("0", "0"), ("125,000", "125000"), (" 12 500.50 ", "12500.50"), ("-5", None), ("", None), ("1.234", None), ("1e5", None),
                                         ("٥", None), ("12345678901", None)])
def test_amounts(text, amount):
    assert daily_close.read_amount(text) == amount


def test_the_page_is_for_who_takes_or_approves_cash():
    source = open("app/desktop/main/80_window.py", encoding="utf-8").read()
    assert 'if api.can("payments.create") or api.can("cash.approve"):\n                self.add_page("Daily close", DailyClose)' in source
    assert main.DailyClose is daily_close.DailyClose
