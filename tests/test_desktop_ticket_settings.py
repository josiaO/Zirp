"""Settings → Tickets in the desktop app, headless. All Site Server calls are fixtures."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.desktop import common, main


class TicketApi:
    def __init__(self):
        self.patched, self.previewed = [], []

    def can(self, permission):
        return permission in {"settings.view", "settings.manage"}

    def nav_page(self, name):
        return False

    def nav_label(self, name, fallback):
        return fallback

    def patch(self, path, payload=None):
        assert path == "/settings/ticket"
        self.patched.append(payload)
        return {**payload, "site_name": "Harbour Park"}

    def post_text(self, path, payload=None, timeout=15):
        assert path == "/settings/ticket/preview"
        self.previewed.append(payload)
        return "<!DOCTYPE html><html><body>T 123 ABC</body></html>"


class InlineWorker(QObject):
    done = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, function):
        super().__init__()
        self.function = function

    def start(self):
        try:
            self.done.emit(self.function())
        finally:
            self.finished.emit()


class StubWindow(QObject):
    appearanceChanged = Signal(str)
    appearance = "System"

    def apply_theme(self, name):
        self.appearance = name


@pytest.fixture
def page(monkeypatch):
    QApplication.instance() or QApplication([])
    fake = TicketApi()
    monkeypatch.setattr(main, "api", fake)
    monkeypatch.setattr(common, "api", fake)
    monkeypatch.setattr(main, "Worker", InlineWorker)
    monkeypatch.setattr(common, "Worker", InlineWorker)
    opened = []
    monkeypatch.setattr("PySide6.QtGui.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()))
    window = StubWindow()
    settings_page = main.SettingsPage(window)
    yield settings_page, fake, opened
    settings_page.deleteLater()


def test_tickets_tab_round_trips_the_settings(page):
    settings_page, fake, _ = page
    tabs = [settings_page.tabs.tabText(i) for i in range(settings_page.tabs.count())]
    assert "Tickets" in tabs
    data = {
        "language": "sw", "paper_width_mm": 58, "header_lines": ["Plot 12", "TIN 1"], "footer_lines": ["Karibu"],
        "help_phone": "0712 345 678", "show_rate": False, "show_gate": True, "show_reference": True,
        "show_exit_note": False, "site_name": "Harbour Park",
    }
    settings_page._show_tickets(data)
    payload = settings_page._ticket_payload()
    assert payload == {k: v for k, v in data.items() if k != "site_name"}
    settings_page.save_tickets()
    assert fake.patched == [payload]
    assert "Harbour Park" in settings_page.ticket_status.text()
    settings_page._show_tickets({**data, "cut_feed_mm": 45, "ticket_size": "large"})        # the server above is an older one, without this setting
    assert settings_page._ticket_payload()["cut_feed_mm"] == 45
    assert settings_page._ticket_payload()["ticket_size"] == "large"


def test_preview_renders_the_unsaved_draft_and_opens_it(page):
    settings_page, fake, opened = page
    settings_page.ticket_paper.setCurrentIndex(settings_page.ticket_paper.findData(58))
    settings_page.ticket_footer.setPlainText("Asante\n\n")
    settings_page.preview_ticket()
    assert fake.previewed and fake.previewed[0]["paper_width_mm"] == 58
    assert fake.previewed[0]["footer_lines"] == ["Asante"]
    assert not fake.patched                          # preview never saves
    assert opened and opened[0].endswith("zirp-ticket-preview.html")
