"""Desktop screen language: Kiswahili for the operator screens, English otherwise."""

from __future__ import annotations

import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton, QTableWidget, QWidget  # noqa: E402

from app.desktop import i18n  # noqa: E402
from app.desktop.i18n_sw import KISWAHILI  # noqa: E402


@pytest.fixture()
def kiswahili():
    app = QApplication.instance() or QApplication([])
    i18n.install(app, "sw")
    yield app
    i18n.set_language("en")


def test_english_is_left_as_written():
    i18n.set_language("en")
    assert i18n.tr("Record payment") == "Record payment"


def test_words_mnemonics_shortcuts_and_values(kiswahili):
    assert i18n.tr("Record payment") == "Rekodi malipo"
    assert i18n.tr("&Find visit") == "&Tafuta gari"
    assert i18n.tr("Register plate (Ctrl+N)") == "Sajili namba (Ctrl+N)"
    assert i18n.tr("Admit without receipt…") == "Ingiza bila risiti…"
    assert i18n.tr("Signed in as admin  ·  Sign out") == "Umeingia kama admin  ·  Toka"
    assert i18n.tr("Live Gates  ·  F1 for help") == "Malango Moja kwa Moja  ·  F1 kwa msaada"
    # Plates, names and anything not in the list stay as they are.
    assert i18n.tr("T123ABC") == "T123ABC"
    assert i18n.tr("North entrance") == "North entrance"


def test_widgets_built_and_changed_in_kiswahili(kiswahili):
    page = QWidget()
    built = QLabel("Waiting for a vehicle", page)
    button = QPushButton("Refresh", page)
    page.show(); kiswahili.processEvents()
    assert built.text() == "Inasubiri gari"
    assert button.text() == "Onyesha upya"
    built.setText("Payment recorded.")
    assert built.text() == "Malipo yamerekodiwa."
    table = QTableWidget(0, 2, page)
    table.setHorizontalHeaderLabels(["Plate", "Amount"])
    assert table.horizontalHeaderItem(0).text() == "Namba ya gari"
    page.close()


def test_pickers_that_read_their_text_keep_english(kiswahili):
    # Items with their own value are shown translated; items code reads back
    # with currentText() (kiosk quick replies, Yes/No) are left alone.
    valued = QComboBox(); valued.addItem("All methods", "")
    plain = QComboBox(); plain.addItems(["Yes", "No"])
    assert valued.itemText(0) == "Njia zote" and valued.currentData() == ""
    assert plain.currentText() == "Yes"


def test_choice_follows_the_site_or_this_computer():
    assert i18n.resolve("sw") == "sw"
    assert i18n.resolve("en", site_language="sw") == "en"
    assert i18n.resolve("site", site_language="sw") == "sw"
    assert i18n.resolve("site", site_language="fr") == "en"


def test_every_value_slot_survives_translation():
    for english, swahili in KISWAHILI.items():
        assert swahili.strip(), english
        assert english.count("{}") == swahili.count("{}"), english
        assert not re.search(r"\{[^}]", swahili), english


def test_page_bar_keeps_the_english_name_for_lookups():
    source = open("app/desktop/main/80_window.py", encoding="utf-8").read()
    assert "item.setData(Qt.ItemDataRole.UserRole, name)" in source
    shell = open("app/desktop/shell.py", encoding="utf-8").read()
    assert "item.data(Qt.ItemDataRole.UserRole)" in shell
