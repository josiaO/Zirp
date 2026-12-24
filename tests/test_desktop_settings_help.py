"""Settings on the desktop: every row has fold-out help, and tabs do not repeat each other."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QLineEdit

from app.desktop import i18n, main
from app.desktop.control_center import ControlCenter
from app.desktop.fold_help import HelpToggle, _Row, label_of
from app.desktop.settings_help import HELP, KISWAHILI, _MODULES, _T
from tests.test_desktop_ticket_settings import page  # noqa: F401  (fixture)


def test_every_row_of_every_settings_tab_has_help(page):  # noqa: F811
    window = page[0] if isinstance(page, tuple) else page
    missing = [label_of(form, row) for form in window.findChildren(QFormLayout) for row in range(form.rowCount())
               if not any(isinstance(form.itemAt(row, role).widget(), _Row)
                          for role in (QFormLayout.ItemRole.FieldRole, QFormLayout.ItemRole.SpanningRole) if form.itemAt(row, role))]
    assert missing == []
    loose = [box.text() for box in window.findChildren(QCheckBox)
             if not isinstance(box.parentWidget(), _Row) and box.text() != "On"]
    assert loose == []


def test_help_folds_out_one_by_one_and_all_together(page):  # noqa: F811
    window = page[0] if isinstance(page, tuple) else page
    toggles = window.findChildren(HelpToggle)
    assert len(toggles) > 50 and all(toggle.words.isHidden() for toggle in toggles)
    toggles[0].click()
    assert not toggles[0].words.isHidden() and toggles[1].words.isHidden()
    window.help_all.click()
    assert all(not toggle.words.isHidden() for toggle in toggles)
    window.help_all.click()
    assert all(toggle.words.isHidden() for toggle in toggles)


def test_help_has_both_languages_and_no_leftovers():
    for tab in [*_T.values(), _MODULES]:
        for label, (english, swahili) in tab.items():
            assert english and swahili and english != swahili, label
    assert set(HELP) == set(_T)
    before = i18n.current()
    try:
        i18n.set_language("sw")
        assert i18n.tr(HELP["site"]["Site name"]).startswith("Jina la maegesho")
    finally:
        i18n.set_language(before)
    assert KISWAHILI


def test_fixed_rules_are_grey_and_the_network_printer_survives(page):  # noqa: F811
    window = page[0] if isinstance(page, tuple) else page
    if not hasattr(window, "policy"):
        window._build_parking()
    window._show_parking({"fixed": ["receipt_policy", "exit_requires_payment"], "exit_requires_payment": True,
                          "receipt_policy": "REQUIRE_TAKEN_BEFORE_OPEN", "printer_adapter": "escpos", "printer_name": ""},
                         {"printers": [{"name": "Roll printer", "is_usb": True}]})
    assert not window.policy.isEnabled() and not window.pay.isEnabled() and not window.park_fixed.isHidden()
    assert window._printer_choice() == {"printer_adapter": "escpos", "printer_name": ""}
    window.printer.setCurrentIndex(window.printer.findData("Roll printer"))
    assert window._printer_choice() == {"printer_adapter": "system", "printer_name": "Roll printer"}
    window.printer.setCurrentIndex(0)
    assert window._printer_choice() == {"printer_adapter": "simulated", "printer_name": ""}
    assert "receipt_required_before_open" not in window._parking_payload()


def _field(name, label, *, value="", choices=None, when=None, secret=False):
    return {"name": name, "group": "email", "label": label, "help": "", "more": f"What {label} does.", "when": when or [], "kind": "str",
            "value": value, "default": "", "choices": choices or [], "low": None, "high": None, "secret": secret, "set": False,
            "changed": False, "restart": False, "scope": "site"}


def test_only_the_fields_of_the_chosen_e_mail_way_are_shown():
    QApplication.instance() or QApplication([])
    center = ControlCenter("integrations")
    ways = [{"value": "resend", "label": "Resend"}, {"value": "smtp", "label": "Mail server"}]
    center.show_data({"groups": [
        {"id": "email", "area": "integrations", "title": "E-mail", "note": "", "test": "Send a test", "test_to": "Your address"},
        {"id": "ai", "area": "integrations", "title": "AI", "note": "", "test": "Test the AI", "test_to": ""}],
        "fields": [_field("way", "Send with", value="resend", choices=ways),
                   _field("key", "Key", when=["way", "resend"], secret=True), _field("host", "Mail server", when=["way", "smtp"])]})
    lines = center.settings
    assert not lines["key"].isHidden() and lines["host"].isHidden()
    lines["way"].editor.setCurrentIndex(1)
    assert lines["key"].isHidden() and not lines["host"].isHidden()
    lines["key"].help.click()
    assert lines["key"].help.words.text() == "What Key does." and not lines["key"].help.words.isHidden()
    center.search.setText("key")                                     # a search finds hidden ones too
    assert not lines["key"].isHidden()
    assert center.tests["ai"][0].isHidden() and not center.tests["email"][0].isHidden()


def test_ai_opinion_in_words():
    assert main.ai_opinion(None) == ""
    assert main.ai_opinion({"error": "timeout"}) == "No answer: timeout"
    assert main.ai_opinion({"plate_candidate": "T123ABC", "verdict": "conflicting"}) == "T123ABC · reads it differently"


def test_long_help_is_never_cut_off(page, monkeypatch):  # noqa: F811
    window = page[0]
    for place in ("app.desktop.admin_tools.run_task", "app.desktop.common.run_task"):
        monkeypatch.setattr(place, lambda *_a, **_k: None)
    window.resize(1000, 700)
    window.show()
    window.help_all.setChecked(True)
    for index in range(window.tabs.count()):
        window.tabs.setCurrentIndex(index)
        for _ in range(3):
            QApplication.processEvents()
        for toggle in window.tabs.widget(index).findChildren(HelpToggle):
            if toggle.words.isVisible():
                assert toggle.words.height() >= toggle.words.heightForWidth(toggle.words.width()), toggle.accessibleName()
