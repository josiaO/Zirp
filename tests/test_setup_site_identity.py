"""Setup wizard site page: validation, keep-unless-changed, identity guard, interrupted setup."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _wizard(**deployment):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    return SetupWizard(DeploymentConfig(**deployment))


@pytest.mark.parametrize("code, ok", [("DAR-01", True), ("dar-01", True), ("A", False), ("-X1", False),
                                      ("SITE 1", False), ("X" * 33, False)])
def test_site_code_validation(qapp, code, ok):
    wizard = _wizard()
    wizard.site_name.setText("Test Site")
    wizard.site_code.setText(code)
    wizard.site_currency.setEditText("TZS")
    assert wizard._validate_site_page() is ok, wizard.site_status.text()
    if ok:
        assert wizard.site_code.text() == code.upper()


def test_new_site_needs_a_code_and_a_valid_currency(qapp):
    wizard = _wizard()
    wizard.site_name.setText("Test Site")
    wizard.site_code.setText("")
    assert wizard._validate_site_page() is False and "site code" in wizard.site_status.text()
    wizard.site_code.setText("TST-1")
    wizard.site_currency.setEditText("SHILLINGS")
    assert wizard._validate_site_page() is False and "three-letter" in wizard.site_status.text()


def test_reconfiguration_without_code_is_allowed(qapp):
    wizard = _wizard(configured=True, state="CONFIGURED")
    wizard.site_name.setText("Test Site")
    wizard.site_code.setText("")
    wizard.site_currency.setEditText("TZS")
    assert wizard._validate_site_page() is True


def test_stored_values_are_kept_unless_changed(qapp):
    wizard = _wizard(configured=True, state="CONFIGURED")
    stored = {"name": "Stored Site", "site_code": "OLD-1", "country": "KE", "currency": "KES",
              "timezone": "Africa/Nairobi", "language": "en", "plate_validation": "KE"}
    # Untouched pickers keep everything the site saved: no changes, nothing replaced.
    wizard.site_name.setText(wizard._initial_site_name)
    changes, replaced = wizard._site_changes(stored)
    assert changes == {} and replaced == []


def test_changing_identity_is_reported_and_empty_never_clears(qapp):
    wizard = _wizard(configured=True, state="CONFIGURED")
    stored = {"name": "Stored Site", "site_code": "OLD-1", "currency": "KES"}
    wizard.site_name.setText("Renamed Site")
    wizard.site_code.setText("")  # empty: keeps OLD-1
    wizard.site_currency.setEditText("USD")
    changes, replaced = wizard._site_changes(stored)
    assert changes["name"] == "Renamed Site"
    assert "site_code" not in changes
    assert changes["currency"] == "USD" and changes["currency_precision"] == 2
    assert "name: Stored Site -> Renamed Site" in replaced
    assert "currency: KES -> USD" in replaced


def test_new_site_values_are_not_conflicts(qapp):
    wizard = _wizard()
    wizard.site_name.setText("New Site")
    wizard.site_code.setText("NEW-1")
    wizard.site_currency.setEditText("TZS")
    changes, replaced = wizard._site_changes({})
    assert changes["site_code"] == "NEW-1" and changes["currency_precision"] == 0
    assert replaced == []


def test_identity_change_needs_authorization_before_saving(qapp, tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.database_config import DatabaseConfig
    from app.models import Base, SiteSetting

    db_file = tmp_path / "site.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(SiteSetting(key="site", value={"name": "Stored Site", "site_code": "OLD-1", "currency": "TZS"}))
        db.commit()
    engine.dispose()
    config = DatabaseConfig(engine="sqlite", sqlite_path=str(db_file))

    wizard = _wizard(configured=True, state="CONFIGURED")
    wizard.site_name.setText("Another Site")
    assert wizard._site_identity_conflicts(config) == ["name: Stored Site -> Another Site"]
    wizard.site_identity_authorized.setChecked(False)
    with pytest.raises(PermissionError):
        wizard._save_site_timezone(config)
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", future=True)
    with Session(engine) as db:
        assert db.get(SiteSetting, "site").value["name"] == "Stored Site"  # nothing written
    engine.dispose()
    wizard.site_identity_authorized.setChecked(True)
    policy = wizard._save_site_timezone(config)
    assert policy["name"] == "Another Site" and policy["site_code"] == "OLD-1"


@pytest.mark.parametrize("state, shown", [("CONFIGURING", True), ("RECOVERY_REQUIRED", True),
                                          ("CONFIGURED", False), ("UNCONFIGURED", False)])
def test_interrupted_setup_notice(qapp, state, shown):
    wizard = _wizard(state=state, configured=state == "CONFIGURED")
    assert hasattr(wizard, "interrupted_notice") is shown
    if shown:
        assert "did not finish" in wizard.interrupted_notice.text()
