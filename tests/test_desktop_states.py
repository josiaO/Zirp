"""One set of screen states, one watch on the server, one sign-in prompt (docs/desktop-screen-states.md)."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QTableWidget, QVBoxLayout, QWidget  # noqa: E402

import app.desktop.main as desktop  # noqa: E402
from app.desktop import api as api_module  # noqa: E402
from app.desktop import common, connection, i18n, idle_lock, site_format, states  # noqa: E402
from app.desktop.api import ApiError, SiteServerUnreachable  # noqa: E402

_APP = QApplication.instance() or QApplication([])
FAKE_SECRET = "hunter2-not-real"


@pytest.fixture(autouse=True)
def no_popups(monkeypatch):
    """A pop-up in a page test is a failure, not a hang."""
    def refuse(*args, **_kw):
        raise AssertionError(f"A modal pop-up opened: {args[1:]}")

    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(states.QMessageBox, name, refuse)


# ---- StatePanel ---------------------------------------------------------------

def table_panel():
    table = QTableWidget(2, 2)
    return table, states.StatePanel(table, what="Payments", freshness=states.FreshnessLabel())


def test_a_panel_is_in_exactly_one_state_and_shows_the_right_view():
    table, panel = table_panel()
    panel.show_loading()
    assert panel.state == states.LOADING and panel.stack.currentWidget() is panel.notice and not panel.busy.isHidden()
    panel.show_ready()
    assert panel.state == states.READY and panel.stack.currentWidget() is table and panel.freshness.text().startswith("Updated")
    panel.show_loading()
    assert panel.state == states.REFRESHING and panel.stack.currentWidget() is table and panel.freshness.text() == "Updating…"
    added = []
    panel.show_empty("No payments yet.", ("Take a payment", lambda: added.append(1)))
    assert panel.state == states.EMPTY and panel.message.text() == "No payments yet."
    panel.action.click()
    assert added == [1]
    cleared = []
    panel.show_no_match(lambda: cleared.append(1))
    assert panel.state == states.NO_MATCH and panel.action.text() == "Clear filters"
    panel.action.click()
    assert cleared == [1]
    panel.show_not_allowed()
    assert panel.state == states.NOT_ALLOWED and "administrator" in panel.message.text() and panel.action.isHidden()


def test_a_failure_keeps_the_last_good_rows_and_try_again_calls_back():
    table, panel = table_panel()
    panel.show_ready()
    again = []
    panel.show_error(ApiError(500, "disk"), lambda: again.append(1))
    assert panel.state == states.ERROR and panel.stack.currentWidget() is table and not panel.stack.isHidden()
    assert table.viewport().graphicsEffect() is not None                    # greyed, still there
    assert "Payments" in panel.error.text.text() and "Site Server had a problem" in panel.error.text.text()
    panel.error.retry_btn.click()
    assert again == [1]
    panel.show_ready()
    assert table.viewport().graphicsEffect() is None and panel.error.isHidden()


def test_a_first_failure_shows_no_empty_table_and_403_says_not_allowed():
    _table, panel = table_panel()
    panel.show_error(SiteServerUnreachable("http://server.test:8760"), lambda: None)
    assert panel.stack.isHidden() and "Can't reach the Site Server" in panel.error.text.text()
    panel.show_error(ApiError(403, "Missing permission: payments.view"))
    assert panel.state == states.NOT_ALLOWED and panel.error.isHidden() and not panel.stack.isHidden()


def test_old_data_turns_amber_then_red():
    now = [1000.0]
    label = states.FreshnessLabel(amber=60, red=300, now=lambda: now[0])
    label.updated()
    assert label.level == "" and label.text().startswith("Updated ")
    now[0] += 180
    label.tick()
    assert label.level == "warning" and label.text() == "Data is 3 min old"
    now[0] += 200
    label.tick()
    assert label.level == "bad"
    label.updated()
    assert label.level == ""


# ---- nothing secret on a screen -------------------------------------------------

@pytest.mark.parametrize("raw", [
    f"rtsp://admin:{FAKE_SECRET}@camera.test:554/live failed", f"password={FAKE_SECRET}; host=db",
    f"{{'username': 'x', 'password': '{FAKE_SECRET}'}}", f"Authorization: Bearer {FAKE_SECRET}", f'"api_key": "{FAKE_SECRET}"',
])
def test_messages_and_details_never_carry_a_secret(raw):
    assert FAKE_SECRET not in states.safe_text(raw)
    assert FAKE_SECRET not in states.support_text(RuntimeError(raw), "Camera")
    box = states.ErrorBox()
    box.show_message(raw, exc=RuntimeError(raw))
    box.details_btn.click()
    box.copy_btn.click()
    assert FAKE_SECRET not in box.text.text() + box.details.text() + QApplication.clipboard().text()


def test_no_program_listing_and_no_python_words():
    text = states.safe_text("It failed\nTraceback (most recent call last):\n  File \"x.py\"")
    assert text == "It failed"
    assert "different versions" in states.explain(KeyError("lanes"))


# ---- messages without a pop-up ----------------------------------------------------

def test_a_failed_task_is_said_in_its_own_window(monkeypatch):
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    dialog = QDialog()
    QVBoxLayout(dialog).addWidget(QLabel("a form"))

    def fail():
        raise ApiError(409, "The gate is in use")

    common.run_task(dialog, fail, title="Delete gate")
    assert "Delete gate" in dialog.notice_box.text.text() and "in use" in dialog.notice_box.text.text()
    states.say(dialog, "Gate", "Saved.")
    assert dialog.notice_box.level == "ok" and dialog.notice_box._fade.isActive()


def test_a_button_asked_twice_keeps_its_own_words():
    button = desktop.QPushButton("Pay")
    common._set_busy([button], True, "Working…")
    common._set_busy([button], True, "Working…")
    common._set_busy([button], False, None)
    assert button.text() == "Pay" and button.isEnabled()


# ---- the watch -------------------------------------------------------------------

class Line:
    """A server that can be unplugged."""

    def __init__(self):
        self.up, self.asked = True, 0

    def look(self, done, failed):
        self.asked += 1
        done({"db_link": {"state": "UP"}}) if self.up else failed("no answer")


def test_the_line_goes_and_returns_and_the_page_is_read_once():
    line, now, events = Line(), [0.0], []
    watch = connection.ConnectionMonitor(line.look, now=lambda: now[0])
    watch.changed.connect(events.append)
    watch.returned.connect(lambda: events.append("read the page"))
    watch.look()
    assert events == [] and watch.state == connection.CONNECTED
    line.up = False
    watch._on_missed()                      # an ordinary request found nobody: look at once
    assert events == ["reconnecting"] and watch.resting and watch.seconds_to_next() == 2
    watch.look()
    assert events == ["reconnecting", "offline"] and watch.seconds_to_next() == 3
    waits = []
    for _ in range(6):
        watch.look()
        waits.append(watch.seconds_to_next())
    assert waits == [5, 10, 15, 15, 15, 15]
    line.up = True
    events.clear()
    watch.look()
    watch.look()
    assert events == ["connected", "read the page"] and not watch.resting


def test_an_unplugged_cable_is_said_within_ten_seconds():
    # Worst case: just after a good look. The next look, its time limit, the wait after a miss.
    first_word = connection.EVERY_MS / 1000 + connection.LOOK_SECONDS
    assert first_word <= 10


def test_page_timers_rest_while_the_line_is_down(monkeypatch):
    line, ran = Line(), []
    watch = connection.ConnectionMonitor(line.look)
    monkeypatch.setattr(connection, "_current", watch)
    timer = connection.PageTimer(None, 10, lambda: ran.append(1))
    timer._tick()
    line.up = False
    watch.look()
    timer._tick()
    assert ran == [1]
    line.up = True
    watch.look()
    timer._tick()
    assert ran == [1, 1]


# ---- the client tells the watch ------------------------------------------------------

class Answer:
    def __init__(self, status, body):
        self.status_code, self._body, self.is_success, self.text = status, body, status < 400, str(body)

    def json(self):
        return self._body


class Ear:
    def __init__(self):
        self.heard = []

    def request_missed(self):
        self.heard.append("missed")

    def session_refused(self, token):
        self.heard.append(token)


def test_the_client_reports_an_ended_session_but_not_a_wrong_password(monkeypatch):
    ear = Ear()
    monkeypatch.setattr(api_module, "watchers", [ear])
    client = api_module.ApiClient(base_url="http://server.test")
    client.token = "one"
    reply = {"now": Answer(401, {"detail": {"code": "wrong_password", "message": "Wrong password"}})}
    monkeypatch.setattr(api_module.httpx, "get", lambda *a, **k: reply["now"])
    with pytest.raises(ApiError):
        client.get("/x")
    assert ear.heard == []
    reply["now"] = Answer(401, {"detail": "Invalid token"})
    with pytest.raises(ApiError):
        client.get("/x")
    assert ear.heard == ["one"]

    def nobody(*_a, **_k):
        raise api_module.httpx.ConnectError("refused")

    monkeypatch.setattr(api_module.httpx, "get", nobody)
    with pytest.raises(SiteServerUnreachable):
        client.get("/x")
    assert ear.heard == ["one", "missed"]
    lane = api_module.LocalNodeClient(base_url="http://lane.test", token_owner=client)
    with pytest.raises(SiteServerUnreachable):
        lane.get("/x")
    assert ear.heard == ["one", "missed"]       # this PC's own service is not the site's server


# ---- the whole window -------------------------------------------------------------------

class Server:
    """Stands for the signed-in client; no network."""

    base_url = "http://server.test:8760"
    local_base_url = ""
    signed_in_as_device = False
    must_change_password = False

    def __init__(self):
        self.username, self.permissions, self.token = "asha", {"sessions.view", "payments.view"}, "t1"
        self.navigation, self.modules, self.site = [], {}, {"name": "Test Site", "timezone": "Africa/Dar_es_Salaam"}
        self.asked, self.fail = [], None

    def can(self, permission):
        return "*" in self.permissions or permission in self.permissions

    def nav_page(self, page):
        return page in ("sessions", "payments")

    def nav_label(self, _page, default):
        return default

    def runtime_client(self):
        return self

    def get(self, path, **_kw):
        self.asked.append(path)
        if self.fail is not None:
            raise self.fail
        return [] if path.startswith(("/sessions", "/payments", "/gates")) else {}

    def logout(self):
        self.token = ""


@pytest.fixture()
def window(monkeypatch):
    server = Server()
    monkeypatch.setattr(desktop, "api", server)
    monkeypatch.setattr(states, "api", server)
    monkeypatch.setattr(common, "TASKS_INLINE", True)
    monkeypatch.setattr(desktop, "apply_site_screen_language", lambda: None)
    # The watch is driven by hand here.
    monkeypatch.setattr(connection.ConnectionMonitor, "start", lambda self: setattr(connection, "_current", self))
    made = desktop.MainWindow()
    made.nav.setCurrentRow(0)
    made._show_page(0)
    yield made, server
    made.watch.stop()
    made.close()
    monkeypatch.setattr(connection, "_current", None)


def test_the_status_line_says_site_server_version_and_state(window):
    w, _server = window
    text = w.site_line.text()
    assert "Test Site" in text and "server.test" in text and "Connected" in text
    w.watch._no()
    assert "Reconnecting" in w.site_line.text() and "Trying again" in w.link_banner.text()
    w.watch._no()
    assert "not reachable" in w.link_banner.text() and "Next try in" in w.link_banner.text() and "QR" in w.link_banner.text()
    w.watch._yes({"db_link": {"state": "UP"}})
    assert w.link_banner.text() == "" and "Connected" in w.site_line.text()


def test_the_open_page_is_read_once_when_the_server_is_back(window):
    w, server = window
    w.watch._no()
    w.watch._no()
    calls = []
    w._current_page().refresh = lambda: calls.append(1)
    w.watch._yes({})
    w.watch._yes({})
    assert calls == [1]


class SignIn:
    """Stands for the sign-in dialog: accepts, and says who signed in."""

    shown = []

    def __init__(self, server, who, accept=True, permissions=None):
        self.server, self.who, self.accept, self.permissions = server, who, accept, permissions

    def __call__(self, again="", **_kw):
        SignIn.shown.append(again)
        return self

    def exec(self):
        if self.accept:
            self.server.username, self.server.token = self.who, "t2"
            if self.permissions:
                self.server.permissions = self.permissions
            return QDialog.DialogCode.Accepted
        return QDialog.DialogCode.Rejected


def test_three_pages_find_the_session_ended_and_there_is_one_prompt(window, monkeypatch):
    w, server = window
    SignIn.shown = []
    monkeypatch.setattr(desktop, "Login", SignIn(server, "asha"))
    w.nav.setCurrentRow(1)
    page = w._current_page()
    for _ in range(3):
        w.watch._on_refused("t1")
    assert w.watch.resting and "sign-in has ended" in w.link_banner.text()
    for _ in range(5):
        _APP.processEvents()
    assert SignIn.shown == ["asha"]
    assert w._current_page() is page and not w.watch.ended and w.link_banner.text() == ""


def test_a_cancelled_prompt_leaves_a_button(window, monkeypatch):
    w, server = window
    SignIn.shown = []
    monkeypatch.setattr(desktop, "Login", SignIn(server, "asha", accept=False))
    w.watch._on_refused("t1")
    _APP.processEvents()
    assert w.watch.ended and not w.link_banner.sign_in_btn.isHidden()
    monkeypatch.setattr(desktop, "Login", SignIn(server, "asha"))
    w.link_banner.sign_in_btn.click()
    assert not w.watch.ended and len(SignIn.shown) == 2


def test_somebody_else_gets_their_own_window_on_the_same_page(window, monkeypatch):
    w, server = window
    monkeypatch.setattr(desktop, "Login", SignIn(server, "juma"))
    w.nav.setCurrentRow(1)
    w.watch._on_refused("t1")
    _APP.processEvents()
    other = desktop._OPEN_WINDOWS[0]
    try:
        assert other is not w and other.nav.currentItem().text() == w.nav.currentItem().text()
    finally:
        other.watch.stop()
        other.close()


def test_idle_lock_covers_the_window_until_the_password(window, monkeypatch):
    w, server = window
    now, seen = [0.0], []
    lock = idle_lock.IdleLock(w, 0, lambda: seen.append("signed out"), now=lambda: now[0])
    now[0] = 10_000
    lock.check()
    assert not lock.locked                       # off unless chosen
    lock.set_minutes(5)
    monkeypatch.setattr(idle_lock, "api", server)

    def confirm(password):
        if password != "right":
            raise ApiError(403, "Wrong password.", {"code": "wrong_password", "message": "Wrong password."})

    server.confirm_password = confirm

    def use(dialog):
        seen.append(w.workspace_root.isHidden())
        dialog.password.setText("wrong")
        dialog.unlock()
        seen.append(dialog.result())
        dialog.reject()
        dialog.password.setText("right")
        dialog.unlock()
        return dialog.result()

    monkeypatch.setattr(idle_lock.LockDialog, "exec", use)
    monkeypatch.setattr(common, "ask_password", lambda *_a: None)
    now[0] += 301
    lock.check()
    assert seen == [True, 0] and not w.workspace_root.isHidden()
    lock.stop()


# ---- times, days and money ------------------------------------------------------------------

@pytest.fixture()
def site():
    site_format.use_site({"timezone": "Africa/Dar_es_Salaam", "date_format": "DD/MM/YYYY", "time_format": "HH:mm"})
    yield
    site_format.use_site({})


def test_a_utc_time_near_midnight_shows_the_sites_day(site):
    assert site_format.site_when("2026-12-24T22:30:00Z") == "25/12/2026 01:30"
    assert site_format.site_when("2026-12-24T22:30:00") == "25/12/2026 01:30"           # sent without a zone: UTC
    assert site_format.site_when("2026-12-25T01:30:00+03:00") == "25/12/2026 01:30"     # already the site's
    assert site_format.site_clock("2026-12-24T22:30:00Z") == "01:30"
    assert site_format.site_day("2026-12-24T23:59:59Z") == "24/12/2026"                 # a chosen day stays that day
    assert site_format.site_when(None) == "—" and site_format.site_when("never") == "never"


def test_one_way_to_write_money():
    assert site_format.money_label(12500, "TZS") == "TZS 12,500" and site_format.money_label("2.5", "USD") == "USD 2.50"
    assert common.money_label is site_format.money_label


# ---- Dashboard -----------------------------------------------------------------------------------

LIVE = {"vehicles_inside": 3, "unpaid_active": 1, "cameras": 2, "sdk_connected": 2, "lanes": [], "alerts": [], "entries_today": 5}


@pytest.fixture()
def dashboard(window, monkeypatch):
    w, server = window
    monkeypatch.setattr(desktop.Dashboard, "refresh", lambda self, summary=True: None)
    page = desktop.Dashboard()
    yield page, server
    page._auto.stop()


def test_dashboard_loading_ready_part_failed_and_old_figures_kept(dashboard):
    page, _server = dashboard
    page.state.show_loading()
    assert page.state.state == states.LOADING
    page._apply(LIVE)
    assert page.state.state == states.READY and page.tiles["inside"].value.text() == "3"
    page._read("summary", ApiError(500, "slow"))
    assert page.state.state == states.ERROR and "Figures not updated" in page.state.error.text.text()
    assert page.tiles["inside"].value.text() == "3" and not page.state.stack.isHidden()
    page._apply(LIVE)                                  # the lanes are fine, the figures still are not
    assert page.state.state == states.ERROR
    page._read("summary")
    assert page.state.state == states.READY


def test_dashboard_of_a_new_site_starts_a_guided_setup(dashboard):
    page, server = dashboard
    server.permissions = {"*"}
    page._apply({"cameras": 0, "lanes": [], "entries_today": 0})
    assert page.state.state == states.SETUP and page.state.action.text() == "Open the setup checklist"
    server.permissions = {"dashboard.view"}
    page._apply({"cameras": 0, "lanes": [], "entries_today": 0})
    assert page.state.action.isHidden() and "administrator" in page.state.message.text()


# ---- Live gates -----------------------------------------------------------------------------------

@pytest.fixture()
def pane(window, monkeypatch):
    from app.desktop import live_pane

    _w, server = window
    monkeypatch.setattr(live_pane, "api", server)
    made = live_pane.CameraLivePane("Entry")
    made.camera = {"id": 1, "name": "Entry", "lane_direction": "ENTRY", "gate_id": 1}
    monkeypatch.setattr(live_pane, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(live_pane.QInputDialog, "getText", staticmethod(lambda *a, **k: ("a reason", True)))
    yield made, server
    made._still.stop()
    made.shutdown()


@pytest.mark.parametrize("answer, level, words", [
    ({"ok": True, "message": "Relay pulsed"}, "ok", "Open command sent"),
    (ApiError(409, "Relay did not answer"), "error", "Barrier did not open"),
    (SiteServerUnreachable("http://server.test", timed_out=True), "warning", "Not known if the barrier moved"),
])
def test_an_open_command_says_opened_failed_or_unknown_with_the_time(pane, answer, level, words):
    made, server = pane
    during = []

    def post(_path, _payload=None, **_kw):
        during.append((made.open_btn.isEnabled(), made.command.text()))
        if isinstance(answer, Exception):
            raise answer
        return answer

    server.post = post
    made.command_barrier("open")
    assert during[0][0] is False and "Opening…" in during[0][1]          # no second press while it runs
    assert words in made.command.text() and made.open_btn.isEnabled()
    assert time.strftime("%H:%M") in made.command.text()


def test_a_picture_that_stopped_is_never_called_live(pane):
    made, _server = pane
    made._shown_jpeg, made._frame_at = b"x", time.monotonic() - 8
    made._watch_picture()
    assert not made.frozen.isHidden() and made.frozen.text().startswith("Frozen for 8 s") and made.video.graphicsEffect() is not None
    made.status.setText("Camera stream ended")
    made._show_alpr({"live": True})
    assert made.status.text() == "Camera stream ended"
    made._frozen_for(0)
    assert made.frozen.isHidden() and made.video.graphicsEffect() is None


def test_recognition_is_said_in_words(pane):
    made, _server = pane
    good = {"recognition_state": "IDLE", "last_frame_at": 100.0, "last_recognition_started_at": 99.0}
    made._show_reading(good)
    assert made.reading.text() == "Plate recognition: running"
    made._show_reading({**good, "last_error": "no model"})
    assert made.reading.text() == "Plate recognition: problem"
    made._show_reading({**good, "recognition_inflight": True, "last_frame_at": 120.0})
    assert made.reading.text() == "Plate recognition: stuck"
    made._show_reading({**good, "last_frame_at": 0})
    assert made.reading.text() == "Plate recognition: waiting for video"
    made._show_reading({})
    assert made.reading.isHidden()                 # not known is not shown as good


def test_every_word_of_the_states_exists_in_swahili():
    catalog = i18n._CATALOGS["sw"]
    for text in ("Loading…", "Updating…", "Try again", "Show details", "Copy for support", "Clear filters", "View only",
                 "Nothing matches these filters.", "Site Server not reachable.", "Not known if the barrier moved", "Unlock"):
        assert i18n._lookup(catalog, text), text
