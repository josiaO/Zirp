"""Settings -> Integrations in the desktop app: one page, a badge that never hides, and a checked table of recipients."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from app.desktop import integrations as ui
from app.desktop.control_center import ControlCenter
from app.services.control_center import MAIL_PRESETS
from tests.test_desktop_ticket_settings import page  # noqa: F401  (fixture)


@pytest.fixture
def settings_page(page, monkeypatch):  # noqa: F811
    window, fake, _opened = page
    fake.calls, fake.answers = [], {}

    def call(method):
        def run(path, payload=None, timeout=15):
            fake.calls.append((method, path, payload))
            answer = fake.answers.get(path, {})
            if isinstance(answer, Exception):
                raise answer
            return answer
        return run

    for method in ("get", "post", "patch", "put"):
        monkeypatch.setattr(fake, method, call(method), raising=False)
    monkeypatch.setattr(ui, "api", fake)
    monkeypatch.setattr("app.desktop.common.TASKS_INLINE", True)
    return window, fake


def names(center):
    return [center.groups.item(i).text() for i in range(center.groups.count())]


def test_everything_is_on_one_page(settings_page):
    window, _fake = settings_page
    tabs = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert "Integrations" in tabs and "Mobile money" not in tabs and "Alerts" not in tabs
    center = window.integrations
    center.show_data({"groups": [{"id": "sms", "area": "integrations", "title": "SMS", "note": "", "test": "", "test_to": ""}], "fields": []})
    assert names(center) == ["Overview", "Mobile money", "Internet access", "Alert recipients", "Owner digest", "SMS"]


def test_the_badge_stays_on_screen_in_every_section(settings_page):
    window, _fake = settings_page
    window._show_payments({"badge": {"id": "live", "label": "LIVE: real money"}})
    window.resize(1000, 700); window.show(); window.tabs.setCurrentWidget(window.integrations)
    for row in range(window.integrations.groups.count()):
        window.integrations.groups.setCurrentRow(row)
        QApplication.processEvents()
        assert window.money_badge.isVisible() and "LIVE" in window.money_badge.text()
    window.hide()


def test_a_card_opens_its_section_and_only_settings_have_the_save_button(settings_page):
    window, _fake = settings_page
    center = window.integrations
    center.show_data({"groups": [{"id": "email", "area": "integrations", "title": "E-mail", "note": "", "test": "", "test_to": ""}], "fields": []})
    window.overview.show_cards({"cards": [
        {"id": "payments", "title": "Mobile money", "state": "off", "text": "", "badge": {"id": "test", "label": "TEST: practice"}},
        {"id": "email", "title": "E-mail", "state": "attention", "text": "Not set up."}]})
    assert "TEST" in window.money_badge.text()
    window.overview.open_section("payments-setup")
    assert center.groups.currentItem().text() == "Mobile money" and center.save_button.isHidden() and center.panel.isHidden()
    window.overview.open_section("email")
    assert not center.save_button.isHidden() and not center.panel.isHidden()


def test_the_callback_address_can_be_copied(settings_page):
    window, _fake = settings_page
    window._show_payments({})
    assert not window.cp_callback.copy.isEnabled()
    window._show_payments({"webhook_url": "https://pay.example.com/api/webhooks/clickpesa"})
    window.cp_callback.copy.click()
    assert QGuiApplication.clipboard().text() == "https://pay.example.com/api/webhooks/clickpesa"


def test_recipients_round_trip_with_their_switch(settings_page):
    window, fake = settings_page
    rows = [{"channel": "sms", "to": "+255700000001", "name": "Guard", "enabled": True},
            {"channel": "email", "to": "a@example.com", "name": "Owner", "enabled": False}]
    window._show_alerts({"enabled": True, "recipients": rows})
    window.save_alerts()
    method, path, payload = fake.calls[-1]
    assert (method, path) == ("put", "/settings/alerts") and payload["recipients"] == rows


def test_a_wrong_address_is_marked_at_once_and_never_sent(settings_page):
    window, fake = settings_page
    table = window.al_recipients
    table.show_rows([{"channel": "email", "to": "a@example.com"}])
    assert table.problem.isHidden()
    table.table.cellWidget(0, 2).setText("nobody")
    assert "Recipient 1" in table.problem.text() and not table.problem.isHidden() and not table.table.cellWidget(0, 4).isEnabled()
    window.save_alerts()
    assert fake.calls == [] and "Correct" in window.al_status.text()
    table.table.cellWidget(0, 2).setText("a@example.com")
    table.add_row({"channel": "email", "to": "a@example.com"})
    assert "same as recipient 1" in table.problem.text()
    table.table.cellWidget(1, 5).click()
    assert table.check() and len(table.rows()) == 1


def test_each_row_tests_itself(settings_page):
    window, fake = settings_page
    fake.answers["/settings/alerts/test"] = {"ok": False, "error": "The Africa's Talking account has no credit left."}
    window.al_recipients.show_rows([{"channel": "email", "to": "a@example.com"}, {"channel": "sms", "to": "0700000001"}])
    window.al_recipients.table.cellWidget(1, 4).click()
    assert fake.calls == [("post", "/settings/alerts/test", {"channel": "sms", "to": "0700000001"})]
    assert "no credit" in window.al_status.text()


def _field(name, kind="str", value="", choices=None):
    return {"name": name, "group": "email", "label": name, "help": "", "more": "", "when": [], "kind": kind, "value": value, "default": value,
            "choices": choices or [], "low": None, "high": None, "secret": False, "set": False, "changed": False, "restart": False, "scope": "site"}


def test_a_mail_preset_fills_in_the_fields_but_saves_nothing():
    QApplication.instance() or QApplication([])
    center = ControlCenter("integrations")
    security = [{"value": v, "label": v} for v in ("starttls", "ssl", "none")]
    center.show_data({"groups": [{"id": "email", "area": "integrations", "title": "E-mail", "note": "", "test": "", "test_to": "",
                                  "presets": list(MAIL_PRESETS)}],
                      "fields": [_field("alerts_email_provider", value="resend", choices=[{"value": "resend", "label": "R"}, {"value": "smtp", "label": "S"}]),
                                 _field("alerts_smtp_host"), _field("alerts_smtp_port", "int", 587),
                                 _field("alerts_smtp_security", value="starttls", choices=security)]})
    pick = center.presets["email"]
    pick.setCurrentIndex(pick.findText("Zoho", Qt.MatchFlag.MatchStartsWith))
    assert center.changes() == {"alerts_email_provider": "smtp", "alerts_smtp_host": "smtp.zoho.com", "alerts_smtp_port": 465,
                                "alerts_smtp_security": "ssl"}


ACCESS = {"address": "https://pay.example.com", "problem": "", "locked": False, "address_in_file": False,
          "callback_url": "https://pay.example.com/api/webhooks/clickpesa", "public_paths": ["GET /p/{token}"],
          "steps": [{"step": "name", "done": True, "text": "Choose a name"}, {"step": "clickpesa", "done": None, "text": "Give it"}],
          "recipes": [{"id": "caddy", "title": "Caddy", "text": "1. Do it", "copy": "pay.example.com {}"}],
          "last_check": {"ok": False, "rows": [{"name": "Staff pages", "ok": False, "text": "A staff page answers"}]}}


def test_internet_access_shows_the_guide_and_the_result(settings_page):
    window, fake = settings_page
    panel = window.access
    panel.show_data(ACCESS)
    assert "✓ 1. Choose a name" in panel.steps.text() and "✗ Staff pages: A staff page answers" in panel.status.text()
    assert panel.lock_button.isEnabled() and panel.callback.address.text().endswith("/clickpesa")
    fake.answers["/settings/public-access/lock"] = {**ACCESS, "locked": True}
    panel.lock_button.click()
    assert not panel.lock_button.isEnabled() and fake.calls[-1][1] == "/settings/public-access/lock"
    panel.show_data({**ACCESS, "address": "http://server:8760", "problem": "The public address must start with https://.", "callback_url": ""})
    assert not panel.check_button.isEnabled() and "https://" in panel.status.text() and not panel.callback.copy.isEnabled()


def test_the_site_tab_never_puts_an_old_address_back(settings_page):
    window, fake = settings_page
    window._show_site({"public_base_url": "http://server:8760", "timezone": "Africa/Dar_es_Salaam"}, {})
    fake.answers["/settings/public-access"] = ACCESS
    window.access.address.setText("https://pay.example.com/")
    window.access.save()
    assert ("patch", "/settings/site", {"public_base_url": "https://pay.example.com"}) in fake.calls
    assert window.public_base_url.text() == "https://pay.example.com"
    window.save_site()
    assert "public_base_url" not in fake.calls[-1][2]
    window.public_base_url.setText("https://new.example.com")
    window.save_site()
    assert fake.calls[-1][2]["public_base_url"] == "https://new.example.com"


def test_no_dialog_appears_for_any_of_this(settings_page, monkeypatch):
    window, fake = settings_page
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: pytest.fail("a dialog"))
    for path in ("/settings/integrations", "/settings/public-access", "/settings/public-access/check"):
        fake.answers[path] = RuntimeError("no server")
    window.overview.load(); window.access.load(); window.access.check()
    for box in (window.overview, window.access):
        assert box.panel.state == "error" and box.panel.error.text.text()


def test_the_owner_digest_is_saved_whole_and_a_sample_goes_to_one_row(settings_page):
    window, fake = settings_page
    page = window.digest
    row = {"channel": "email", "to": "owner@example.com", "name": "Owner", "enabled": True}
    page.show_data({"daily": True, "weekly": False, "time": "06:45", "weekday": 2, "link": "", "default_link": "http://server:3000", "recipients": [row],
                    "next": {"daily": "Friday 06:45", "weekly": None}, "last": "None has been sent yet.", "problem": "E-mail is not set up yet"})
    assert not page.problem.isHidden() and "Friday 06:45" in page.facts.text() and page.recipients.table.isColumnHidden(1)
    assert not window.al_recipients.table.isColumnHidden(1)
    page.save()
    assert fake.calls[-1] == ("patch", "/settings/digest", {"daily": True, "weekly": False, "time": "06:45", "weekday": 2, "link": "",
                                                            "recipients": [{"to": "owner@example.com", "name": "Owner", "enabled": True}]})
    page.show_data({"recipients": [row]})
    fake.answers["/settings/digest/sample"] = {"ok": False, "error": "The mail server refused the address."}
    page.recipients.table.cellWidget(0, 4).click()
    assert fake.calls[-1] == ("post", "/settings/digest/sample", {"to": "owner@example.com"}) and "refused the address" in page.status.text()
    page.recipients.add.click()
    fake.calls.clear(); page.save()
    assert fake.calls == [] and "Correct" in page.status.text()
