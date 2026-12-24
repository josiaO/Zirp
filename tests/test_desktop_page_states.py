"""Every page with a list: slow, empty, refused, signed out, broken, too late and unreachable answers.

Each time the page is in the right state, keeps what it already showed, raises
nothing and opens no pop-up.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.desktop.main as desktop  # noqa: E402
from app.desktop import common, connection, desk, states  # noqa: E402
from app.desktop.api import ApiError, Cancelled, SiteServerUnreachable  # noqa: E402

_APP = QApplication.instance() or QApplication([])
FAILURES = {
    "signed out": ApiError(401, "Invalid token"),
    "broken": ApiError(500, "The database is busy"),
    "too late": SiteServerUnreachable("http://server.test:8760", timed_out=True),
    "unreachable": SiteServerUnreachable("http://server.test:8760"),
}


def visit(n, **more):
    return {"id": n, "plate": f"TEST{n:03d}", "status": "ACTIVE", "entry_time": "2026-12-24T09:15:00+03:00", "currency": "TZS",
            "amount_due": 1000, "amount_paid": 0, "due_now": 1000, "public_token": f"tok{n}", **more}


PAYMENT = {"confirmed_at": "2026-12-24T22:30:00Z", "session_id": 4, "method": "KIOSK_CASH", "amount": 1000, "currency": "TZS",
           "status": "SUCCEEDED"}


class Server:
    """Answers by path; one answer may be an exception."""

    base_url = "http://server.test:8760"
    signed_in_as_device = False

    def __init__(self):
        self.answers, self.asked, self.username = {}, [], "asha"
        self.permissions, self.navigation, self.modules = {"*"}, [], {}

    def can(self, permission):
        return "*" in self.permissions or permission in self.permissions

    def nav_page(self, _name):
        return True

    def runtime_client(self):
        return self

    def get(self, path, **_kw):
        self.asked.append(path)
        for start, answer in sorted(self.answers.items(), key=lambda pair: -len(pair[0])):
            if path.startswith(start):
                if isinstance(answer, Exception):
                    raise answer
                return answer(path) if callable(answer) else answer
        return {}

    def __getattr__(self, name):
        if name in ("post", "put", "patch", "delete"):
            return lambda path, *_a, **_k: self.get(path)
        raise AttributeError(name)


@pytest.fixture()
def server(monkeypatch):
    fake = Server()
    import app.desktop as package
    import sys

    for name, module in list(sys.modules.items()):
        if name.startswith(package.__name__ + ".") and name != "app.desktop.api" and hasattr(module, "api") and hasattr(module.api, "can"):
            monkeypatch.setattr(module, "api", fake)
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    monkeypatch.setattr(connection, "_current", None)

    def refuse(*args, **_kw):
        raise AssertionError(f"A modal pop-up opened: {args[1:]}")

    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(states.QMessageBox, name, refuse)
    return fake


# page, the read behind its list, an answer with something in it
LISTS = {
    "Sessions": (lambda: desktop.Sessions(), "/sessions", [visit(1), visit(2)]),
    "Payments": (lambda: desktop.Payments(), "/payments", [PAYMENT]),
}


@pytest.fixture(params=sorted(LISTS))
def listed(request, server):
    make, path, rows = LISTS[request.param]
    server.answers[path] = rows
    page = make()
    yield page, server, path, rows
    for timer in ("_auto", "_timer", "pair_timer"):
        if getattr(page, timer, None) is not None:
            getattr(page, timer).stop()


def table_of(page):
    return page.state.content if hasattr(page.state.content, "rowCount") else page.table


def test_first_loading_then_the_rows(listed, monkeypatch):
    page, _server, _path, rows = listed
    seen = []
    real = common.run_task
    monkeypatch.setitem(page.refresh.__globals__, "run_task", lambda *a, **k: (seen.append(page.state.state), real(*a, **k))[1])
    page.refresh()
    assert seen[0] == states.LOADING
    assert page.state.state == states.READY and table_of(page).rowCount() == len(rows)
    page.refresh()
    assert states.REFRESHING in seen


def test_empty_is_explained(listed):
    page, server, path, _rows = listed
    server.answers[path] = []
    page.refresh()
    assert page.state.state == states.EMPTY and len(page.state.message.text()) > 15


@pytest.mark.parametrize("name", sorted(FAILURES))
def test_a_failure_keeps_the_old_rows_and_offers_to_try_again(listed, name):
    page, server, path, rows = listed
    server.answers[path] = FAILURES[name]
    page.refresh()
    assert page.state.state == states.ERROR and page.state.stack.isHidden() and not page.state.error.retry_btn.isHidden()
    server.answers[path] = rows
    page.state.error.retry_btn.click()
    assert page.state.state == states.READY
    server.answers[path] = FAILURES[name]
    page.refresh()
    assert page.state.state == states.ERROR and table_of(page).rowCount() == len(rows) and not page.state.stack.isHidden()


def test_no_permission_is_said_in_place_of_the_list(listed):
    page, server, path, _rows = listed
    server.answers[path] = ApiError(403, "Missing permission")
    page.refresh()
    assert page.state.state == states.NOT_ALLOWED and page.state.error.isHidden()


# ---- Sessions and Kiosk lookup --------------------------------------------------------

def test_sessions_no_match_offers_to_clear_the_filter(server):
    server.answers["/sessions"] = lambda path: [] if "q=" in path else [visit(1)]
    page = desktop.Sessions()
    page.plate_filter.setText("ZZZ")
    page._list_changed()
    assert page.state.state == states.NO_MATCH
    page.state.action.click()
    page._typing.stop()
    assert page.state.state == states.READY and page.plate_filter.text() == ""


CARD = {"session_id": 7, "token": "tok7", "plate": "TEST007", "payable": True, "still_inside": True, "amount_remaining": 2000,
        "currency": "TZS", "entry_time": "2026-12-24T06:15:00Z"}


def test_a_phone_payment_that_waits_blocks_cash_and_says_so(server, monkeypatch):
    page = desktop.Sessions()
    page._show_visit(CARD)
    assert page.pay_btn.isEnabled()
    page._start_mobile_wait("tok7")
    page._mobile_timer.stop()
    assert not page.pay_btn.isEnabled() and not page.mobile_btn.isEnabled()
    assert "Do not take cash" in page.waiting.text() and not page.waiting.isHidden()
    page._show_visit(CARD, quiet=True)                      # the page reads the visit again by itself
    assert not page.pay_btn.isEnabled()
    page._mobile_status({"payable": True, "intent": {"status": "FAILED"}})
    assert page.pay_btn.isEnabled() and page.waiting.isHidden()
    page._start_mobile_wait("tok7")
    warned = []
    monkeypatch.setattr(states.QMessageBox, "warning", lambda _p, _t, text: warned.append(text))
    page._stop_mobile_wait()
    assert "Do not take cash now" in warned[0]


def test_a_payment_answer_that_never_came_is_not_called_failed(server, monkeypatch):
    asked = []
    monkeypatch.setitem(desktop.Sessions._settle.__globals__, "confirm", lambda _p, _t, text, **_k: asked.append(text) or True)
    page = desktop.Sessions()
    page._show_visit(CARD)
    server.answers["/p/tok7/kiosk-pay"] = SiteServerUnreachable("http://server.test", timed_out=True)
    page.pay_visit()
    assert asked == ["Take TZS 2,000 for TEST007?"]
    assert "Not known if the payment was recorded" in page.notice_box.text.text()
    assert page.pay_btn.isEnabled() and page.mobile_btn.isEnabled()


def test_a_visit_that_changed_meanwhile_is_pointed_out(server):
    page = desktop.Sessions()
    page._show_visit(CARD)
    page._show_visit({**CARD, "amount_remaining": 2500}, quiet=True)        # the fee grows with time: no news
    assert "changed" not in page.kiosk_note.text()
    page._show_visit({**CARD, "payable": False, "still_inside": False}, quiet=True)
    assert "changed while you were looking" in page.kiosk_note.text()


# ---- Payments and Reports ---------------------------------------------------------------

def test_payments_no_match_and_only_the_newest(server):
    page = desktop.Payments()
    server.answers["/payments"] = lambda path: [] if "method=" in path else [PAYMENT] * 1000
    page.method.setCurrentIndex(1)
    page.refresh()
    assert page.state.state == states.NO_MATCH
    page.state.action.click()
    assert page.state.state == states.READY and "Only the newest 1,000" in page.status.text()


def test_reports_states(server):
    page = desk.ReportsPage()
    page.kind.setCurrentIndex(page.kind.findData("payments"))
    sheet = {"id": "payments", "title": "Payments", "columns": [{"key": "a", "label": "A"}], "rows": [{"a": 1}]}
    server.answers["/reports/summary"] = {"reports": [sheet]}
    page.show_report()
    assert page.state.state == states.READY and "Payments" in page.body.toPlainText()
    server.answers["/reports/summary"] = {"reports": [{**sheet, "rows": []}]}
    page.show_report()
    assert page.state.state == states.EMPTY
    page.filters["method"].addItem("Cash", "Cash")
    page.filters["method"].setCurrentIndex(1)
    page.show_report()
    assert page.state.state == states.NO_MATCH
    server.answers["/reports/summary"] = ApiError(500, "")
    page.state.action.click()
    assert page.filters["method"].currentIndex() == 0 and page.state.state == states.ERROR


@pytest.mark.parametrize("answer, words", [
    (None, "Saved"), (Cancelled("Stopped. Nothing was saved."), "Nothing was saved"), (FAILURES["broken"], "did not finish"),
])
def test_an_export_says_where_it_went_or_why_not(server, answer, words, tmp_path):
    page = desk.ReportsPage()
    during = []

    def download(_path, _target, *, timeout, progress):
        assert timeout and progress(1048576, 2097152) is True
        during.append((not page.export.isHidden(), page.export.text.text()))
        page.export.stop_btn.click()
        assert progress(2097152, 2097152) is False
        if answer is not None:
            raise answer

    server.download = download
    page.export.run(page, "/x", str(tmp_path / "r.csv"), page.download_btn, timeout=9, title="Reports", done=lambda: None)
    assert during == [(True, "Saving: 1.0 MB of 2.0 MB")]
    assert words in page.notice_box.text.text() and page.export.isHidden() and page.download_btn.isEnabled()


def test_a_stopped_download_leaves_no_file(tmp_path, monkeypatch):
    from app.desktop import api as api_module

    class Stream:
        status_code, is_success, headers = 200, True, {"content-length": "20"}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def iter_bytes(self):
            yield b"x" * 10
            yield b"x" * 10

    monkeypatch.setattr(api_module.httpx, "stream", lambda *a, **k: Stream())
    client = api_module.ApiClient(base_url="http://server.test")
    seen = []
    with pytest.raises(Cancelled):
        client.download("/f", tmp_path / "f.bin", progress=lambda got, total: seen.append((got, total)) or False)
    assert seen == [(10, 20)] and not list(tmp_path.iterdir())
    client.download("/f", tmp_path / "f.bin", progress=lambda *_a: True)
    assert (tmp_path / "f.bin").stat().st_size == 20


# ---- Settings, the ticket printer ---------------------------------------------------------

def test_the_printer_list_says_why_a_usb_printer_is_missing(server):
    server.answers["/settings/parking"] = {"printer_adapter": "system", "printer_name": "usb://vid_1&pid_2#3"}
    server.answers["/printers/status"] = SiteServerUnreachable("http://server.test", timed_out=True)
    class Window(QObject):
        appearance = "Dark"
        appearanceChanged = Signal(str)

    window = Window()
    page = desktop.SettingsPage(window)
    page.load_parking()
    assert "could not be read" in page.printer_note.text() and page.printer.currentData() == "usb://vid_1&pid_2#3"
    assert "not found now" in page.printer.currentText()
    page.grace.setValue(777)
    server.answers["/printers/status"] = {"printers": [{"name": "Office", "is_usb": False}]}
    page.printer_again.click()
    assert "No USB printer is found" in page.printer_note.text() and page.grace.value() == 777
    server.answers["/printers/status"] = {"printers": [{"name": "usb://vid_1&pid_2#3", "label": "USB printer USB001", "is_usb": True}]}
    page.printer_again.click()
    assert page.printer.currentText() == "USB printer USB001  (USB)"
    assert page._printer_choice() == {"printer_adapter": "system", "printer_name": "usb://vid_1&pid_2#3"}
