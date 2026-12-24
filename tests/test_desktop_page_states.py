"""Every page with a list: slow, empty, refused, signed out, broken, too late and unreachable answers.

Each time the page is in the right state, keeps what it already showed, raises
nothing and opens no pop-up.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import app.desktop.main as desktop  # noqa: E402
from app.desktop import (admin_tools, checklist, common, connection, daily_close, desk, integrations, kiosk_site,  # noqa: E402
                         linked_vehicles, live_cameras, manager, states, subscriptions_ui)
from app.desktop import sign_in as sign_in_ui  # noqa: E402
from app.desktop.control_center import ControlCenter  # noqa: E402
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


GATE = {"id": 1, "name": "Gate A", "mode": "SHADOW", "enabled": True, "cameras": [{"id": 1, "side": "ENTRY", "ip_address": "10.0.0.2"}]}
CAMERA = {"id": 1, "name": "A entry", "status": "OFFLINE", "sdk_handle": None, "side": "ENTRY"}
PLAN = {"id": 1, "name": "VIP", "price_per_unit": 1, "currency": "TZS", "unit_label": "month", "min_units": 1, "max_units": 12}
APPLICATION = {"reference": "R1", "created_at": "2026-12-24T06:00:00Z", "applicant_name": "Test", "applicant_type": "PERSONAL", "phone": "", "email": "",
               "has_business_inside": False, "approved_plan": "", "requested_plan": "VIP", "status": "SUBMITTED"}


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
    "Gates": (lambda: desktop.Gates(), "/gates", [GATE]),
    "Vehicles": (lambda: desktop.Vehicles(), "/vehicles", [{"id": 1, "plate": "TEST001", "valid_from": "2026-12-01T00:00:00Z"}]),
    "Users": (lambda: desktop.Users(), "/users", [{"id": 1, "username": "asha", "status": "ACTIVE", "roles": ["Operator"]}]),
    "Kiosk devices": (lambda: desktop.KioskDevicesBox(), "/kiosk-devices", [{"id": 1, "device_id": "k1", "status": "ACTIVE"}]),
    "Detections": (lambda: desktop.PlateEnginePage(), "/captures", [{"id": 1, "created_at": "2026-12-24T06:00:00Z", "plate": "TEST001"}]),
    "Cameras": (lambda: live_cameras.Cameras(), "/cameras", [CAMERA]),
    "Linked vehicles": (lambda: linked_vehicles.GroupsDialog(), "/vehicle-groups", [{"id": 1, "name": "Family", "enabled": True}]),
    "Visitor passes": (lambda: linked_vehicles.VisitorsDialog(), "/visitor-passes", [{"id": 1, "plate": "TEST001"}]),
    "Exits waiting": (lambda: linked_vehicles.PendingExitsDialog(), "/exits/pending", [{"id": 1, "plate": "TEST001", "state": "ACTIVE"}]),
    "Plans": (lambda: subscriptions_ui.PlansDialog(), "/subscription-plans", [PLAN]),
    "Applications": (lambda: subscriptions_ui.ApplicationsDialog(), "/subscription-applications", [APPLICATION]),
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


def panel_of(page):
    return page.state if isinstance(getattr(page, "state", None), states.StatePanel) else page.panel


def table_of(page):
    return page.table


def refresh(page):
    getattr(page, "refresh", None) and page.refresh() or not hasattr(page, "refresh") and page.load()


def test_first_loading_then_the_rows(listed, monkeypatch):
    page, _server, _path, rows = listed
    seen = []
    real = common.run_task
    watched = lambda *a, **k: (seen.append(panel_of(page).state), real(*a, **k))[1]  # noqa: E731
    monkeypatch.setattr(common, "run_task", watched)
    monkeypatch.setitem(type(page).__init__.__globals__, "run_task", watched)
    panel_of(page).has_data = False
    refresh(page)
    assert states.LOADING in seen and states.REFRESHING not in seen
    assert panel_of(page).state == states.READY and table_of(page).rowCount() == len(rows)
    refresh(page)
    assert states.REFRESHING in seen


def test_empty_is_explained(listed):
    page, server, path, _rows = listed
    server.answers[path] = []
    refresh(page)
    assert panel_of(page).state == states.EMPTY and len(panel_of(page).message.text()) > 15


@pytest.mark.parametrize("name", sorted(FAILURES))
def test_a_failure_keeps_the_old_rows_and_offers_to_try_again(listed, name):
    page, server, path, rows = listed
    panel_of(page).has_data = False         # a dialog has read its list once already
    server.answers[path] = FAILURES[name]
    refresh(page)
    assert panel_of(page).state == states.ERROR and panel_of(page).stack.isHidden() and not panel_of(page).error.retry_btn.isHidden()
    server.answers[path] = rows
    panel_of(page).error.retry_btn.click()
    assert panel_of(page).state == states.READY
    server.answers[path] = FAILURES[name]
    refresh(page)
    assert panel_of(page).state == states.ERROR and table_of(page).rowCount() == len(rows) and not panel_of(page).stack.isHidden()


def test_no_permission_is_said_in_place_of_the_list(listed):
    page, server, path, _rows = listed
    server.answers[path] = ApiError(403, "Missing permission")
    refresh(page)
    assert panel_of(page).state == states.NOT_ALLOWED and panel_of(page).error.isHidden()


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


# ---- forms: nothing to save before it was read ------------------------------------------------

def settings_page():
    class Window(QObject):
        appearance = "Dark"
        appearanceChanged = Signal(str)

    page = desktop.SettingsPage(Window())
    return page


TABS = {"site_panel": ("load_site", "site_save"), "park_panel": ("load_parking", "park_save"), "ticket_panel": ("load_tickets", "ticket_save"), "pay_panel": ("load_payments", "pay_save"),
        "rec_panel": ("load_recognition", "rec_save"), "al_panel": ("load_alerts", "al_save"), "dev_panel": ("load_developer", "dev_save")}


def test_settings_that_could_not_be_read_cannot_be_saved_over(server):
    page = settings_page()
    server.answers["/settings"] = server.answers["/developer"] = FAILURES["unreachable"]
    for panel, (load, save) in TABS.items():
        getattr(page, load)()
        shown = getattr(page, panel)
        assert shown.state == states.ERROR and shown.stack.isHidden() and not shown.error.retry_btn.isHidden(), panel
        assert not getattr(page, save).isVisibleTo(shown), panel
    server.answers["/settings"] = server.answers["/developer"] = {}
    for panel in TABS:
        getattr(page, panel).error.retry_btn.click()
        assert getattr(page, panel).state == states.READY, panel


BOXES = {
    "tariff": (lambda: desktop.Fees(), "load_tariff", {}), "nodes": (lambda: admin_tools.NodeAssignmentsBox(), "refresh", []),
    "modules": (lambda: admin_tools.ModulesBox(), "refresh", {}), "test data": (lambda: admin_tools.DeveloperDataBox(), "refresh", {}),
    "provider": (lambda: admin_tools.ProviderHealthBox(), "refresh", {}),
    "overview": (lambda: integrations.Overview(lambda _k: None, lambda _b: None), "load", {}),
    "digest": (lambda: integrations.OwnerDigest(), "load", {}), "access": (lambda: integrations.InternetAccess(lambda _a: None), "load", {}),
    "kiosks": (lambda: kiosk_site.KioskSitePage(), "load", {}), "advanced": (lambda: ControlCenter("advanced"), "load", {}),
    "checklist": (lambda: checklist.ChecklistPage(), "load", {}), "daily close": (lambda: daily_close.DailyClose(), "refresh", {}),
    "my sign-in": (lambda: sign_in_ui.MySignInDialog(), "refresh", {"enabled": False, "available": True}),
}


@pytest.mark.parametrize("name", sorted(BOXES))
def test_every_other_box_says_what_failed_and_tries_again(server, name):
    make, load, good = BOXES[name]
    server.answers["/"] = good
    page = make()
    page.panel.has_data = False             # some read once as they open
    server.answers["/"] = FAILURES["broken"]
    getattr(page, load)()
    assert page.panel.state == states.ERROR and page.panel.stack.isHidden()
    server.answers["/"] = good
    page.panel.error.retry_btn.click()
    assert page.panel.state == states.READY and not page.panel.stack.isHidden()


def test_system_health_keeps_the_last_words_and_never_looks_well_when_it_is_not(server):
    page = desktop.SystemHealth()
    server.answers["/health"] = {"state": "READY", "ok": True}
    page.refresh()
    assert page.panel.state == states.READY
    server.answers["/health"] = FAILURES["unreachable"]
    page.refresh()
    assert page.state.text() == "OFFLINE" and page.panel.state == states.ERROR and not page.panel.stack.isHidden()
    page.refresh()
    assert page.summary.text().startswith("Last heard before that:") and page.summary.text().count("Last heard") == 1


def test_a_message_is_near_the_top_even_of_a_very_tall_page(server):
    tall = QLabel("content")
    tall.setMinimumHeight(3000)
    panel = states.StatePanel(tall)
    panel.resize(800, 3000)
    panel.show()
    panel.show_setup("Not set up yet.", ("Set up", lambda: None))
    _APP.processEvents()
    assert panel.message.mapTo(panel, panel.message.rect().center()).y() < 300


def test_a_form_is_not_read_again_over_what_was_typed(server):
    page = desktop.Fees()
    page.load_tariff()
    page.day_fee.setValue(4321)
    page.panel._line_changed("lost")
    assert page.panel.state == states.READY
    page.panel._line_changed(connection.CONNECTED)
    assert page.day_fee.value() == 4321


def test_the_manager_page_says_what_failed_and_tries_again(server):
    page = manager.ManagerPage()
    server.answers["/manager"] = FAILURES["unreachable"]
    page.refresh()
    assert page.panel.state == states.ERROR and page.panel.stack.isHidden() and not page.panel.error.retry_btn.isHidden()
    page.data = {"kept": True}
    page.panel.show_ready()
    page.refresh()
    assert page.panel.state == states.ERROR and not page.panel.stack.isHidden()


def test_a_managers_item_and_a_hardware_check_can_be_asked_again(server):
    window = manager.ItemDialog(None)
    server.answers["/"] = FAILURES["broken"]
    window.look("payment", 1)
    assert "The database is busy" in window.refusal.text.text() and not window.refusal.retry_btn.isHidden()
    window.done(0)
    page = desktop.Hardware()
    page.check()
    assert "The database is busy" in page.refusal.text.text() and not page.refusal.retry_btn.isHidden()


# ---- saving -----------------------------------------------------------------------------------

def test_a_refused_save_comes_back_with_the_reason_and_what_was_typed(server, monkeypatch):
    shown = []

    def person(dialog):
        shown.append((dialog.username.text(), dialog.refusal.text.text() if hasattr(dialog, "refusal") else ""))
        if len(shown) == 1:
            dialog.username.setText("juma")
        return len(shown) < 3

    monkeypatch.setattr(desktop.UserDialog, "exec", person)
    server.answers["/roles"] = [{"name": "Operator"}]
    server.answers["/users"] = ApiError(409, "Username already exists")
    page = desktop.Users()
    page.add_user()
    assert [name for name, _text in shown] == ["", "juma", "juma"] and "Username already exists" in shown[1][1]


@pytest.mark.parametrize("make, open_it, helper", [
    (lambda: desktop.Users(), "edit_user", "/roles"), (lambda: desktop.Vehicles(), "edit", "/vehicle-groups"),
    (lambda: live_cameras.Cameras(), "edit_camera", "/gates"),
])
def test_an_edit_window_does_not_open_without_the_list_it_needs(server, monkeypatch, make, open_it, helper):
    """Opened without its roles, groups or gates, saving would take them away."""
    for dialog in (desktop.UserDialog, desktop.VehicleDialog, live_cameras.CameraDialog):
        monkeypatch.setattr(dialog, "exec", lambda _self: pytest.fail("opened"))
    server.answers.update({"/users": LISTS["Users"][2], "/vehicles": LISTS["Vehicles"][2], "/cameras": [CAMERA], helper: FAILURES["too late"]})
    page = make()
    page.refresh()
    page.table.setCurrentCell(0, 1)
    getattr(page, open_it)()
    assert "did not answer in time" in page.notice_box.text.text()


def test_a_barrier_that_did_not_answer_is_not_known(server, monkeypatch):
    monkeypatch.setitem(desktop.Gates.command_gate.__globals__, "confirm", lambda *_a, **_k: True)
    monkeypatch.setattr(desktop.QInputDialog, "getText", lambda *_a, **_k: ("test", True))
    server.answers.update({"/gates": [GATE], "/gates/1/open": FAILURES["too late"]})
    page = desktop.Gates()
    page.refresh()
    page.command_gate(1, "ENTRY")
    assert "Not known if the barrier moved" in page.status.text() and page.side_buttons["ENTRY", "open"].isEnabled()


@pytest.mark.parametrize("make", [lambda: desktop.Users(), lambda: desktop.Vehicles(), lambda: desktop.Gates(), lambda: desktop.Fees()])
def test_who_may_only_look_is_told_so(server, make):
    server.permissions = {"users.view", "subscribers.view", "gates.view", "fees.view"}
    page = make()
    assert any(label.text() == "View only" and not label.isHidden() for label in page.findChildren(QLabel))


# ---- signing in -------------------------------------------------------------------------------

@pytest.fixture()
def sign_in(server, monkeypatch):
    monkeypatch.setattr(desktop.Login, "_prefill", lambda _self: None)
    monkeypatch.setattr(desktop.Login, "_kiosk_auto_sign_in", lambda _self: None)
    return desktop.Login()


def test_locked_out_says_for_how_long(sign_in):
    sign_in._login_failed(ApiError(429, "Too many failed sign-in attempts. Try again in 40 seconds."), "Too many requests")
    assert "Try again in 40 seconds" in sign_in.refusal.text.text()


def test_an_unreachable_server_offers_another_try_and_another_address(sign_in, monkeypatch):
    import app.deployment as deployment

    monkeypatch.setattr(deployment, "load_deployment_config", lambda: SimpleNamespace(role=deployment.OPERATOR_CLIENT))
    sign_in.pwd.setText("typed")
    sign_in._login_failed(FAILURES["unreachable"], "x")
    assert not sign_in.refusal.retry_btn.isHidden() and not sign_in.server_btn.isHidden() and sign_in.pwd.text() == "typed"


@pytest.mark.parametrize("mine, server_has, words", [
    ("1.0.0-rc35", "1.0.0-rc36", "Update this computer"), ("1.0.0", "1.0.0-rc36", "Update the Site Server first"),
    ("1.0.0-rc36", "1.0.0-rc36", ""), ("", "1.0.0", ""), ("1.0.9", "1.0.10", "Update this computer"),
])
def test_another_release_says_which_computer_to_update(mine, server_has, words):
    said = desktop.release_difference(mine, server_has)
    assert words in said and bool(said) == bool(words)
