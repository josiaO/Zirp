"""Setup wizard pages never squeeze their widgets: a page taller than the window scrolls.

The database page used to draw the "Prepare PostgreSQL" rows on top of each
other at zero height on a normal laptop screen.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

PAGES = ("welcome", "role", "connection", "requirements", "network", "site_page", "database", "admin", "review")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    # Another desktop test may have left its font and theme on the shared application; the wizard has neither.
    look = app.styleSheet(), app.font()
    app.setStyleSheet("")
    app.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont))
    yield app
    app.setStyleSheet(look[0])
    app.setFont(look[1])


def _squeezed(page):
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QWidget

    bad = []
    for child in page.findChildren(QWidget):
        if not child.isVisibleTo(page) or not isinstance(child, (QLabel, QAbstractButton, QLineEdit, QComboBox, QGroupBox)):
            continue
        need = child.heightForWidth(child.width()) if child.hasHeightForWidth() else child.sizeHint().height()
        if not isinstance(child, QLabel):
            need = max(need, child.minimumSizeHint().height())
        if child.height() + 2 < need:
            bad.append(f"{type(child).__name__} {child.height()}px < {need}px")
    return bad


@pytest.mark.parametrize("state", ["UNCONFIGURED", "CONFIGURED", "CONFIGURING"])
@pytest.mark.parametrize("role", ["SITE_SERVER", "EDGE_NODE", "OPERATOR_CLIENT"])
def test_no_page_is_squeezed_at_the_minimum_size(qapp, role, state):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    config = DeploymentConfig(role=role, state=state, configured=state == "CONFIGURED")
    wizard = SetupWizard(config, role_locked=role)
    wizard.resize(wizard.minimumSize())
    problems = {}
    for name in PAGES:
        page_id = getattr(wizard, f"{name}_id")
        wizard.setStartId(page_id)
        wizard.restart()
        wizard.show()
        qapp.processEvents()
        bad = _squeezed(wizard.page(page_id))
        if bad:
            problems[name] = bad[:3]
    wizard.close()
    assert problems == {}


def test_database_page_scrolls_instead_of_squeezing(qapp):
    from PySide6.QtWidgets import QScrollArea

    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    wizard = SetupWizard(DeploymentConfig(), role_locked="SITE_SERVER")
    scroll = wizard.database_page.findChild(QScrollArea, "setupPageScroll")
    assert scroll is not None and scroll.widgetResizable()


def test_connection_fields_sit_under_postgresql_not_sqlite(qapp):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    wizard = SetupWizard(DeploymentConfig(), role_locked="SITE_SERVER")
    layout = wizard.pg_host.parentWidget().layout()
    index = {layout.itemAt(i).widget() or layout.itemAt(i).layout(): i for i in range(layout.count())}
    assert index[wizard.pg_assistant_box] < index[wizard.pg_form] < index[wizard.sqlite_radio]


def test_edge_node_hides_postgresql_install_help(qapp):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    edge = SetupWizard(DeploymentConfig(), role_locked="EDGE_NODE")
    assert not edge.postgres_links.isVisibleTo(edge.database_page)
    assert not edge.pg_assistant_box.isVisibleTo(edge.database_page)
    server = SetupWizard(DeploymentConfig(), role_locked="SITE_SERVER")
    assert server.postgres_links.isVisibleTo(server.database_page)


def test_welcome_shows_the_release_version(qapp, tmp_path, monkeypatch):
    from app.desktop.setup_parts import _release_version

    (tmp_path / "VERSION").write_text("1.0.0-rc29", encoding="utf-8")
    monkeypatch.setenv("SMARTPARK_HOME", str(tmp_path))
    assert _release_version() == "1.0.0-rc29"
