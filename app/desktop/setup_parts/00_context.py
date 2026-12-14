from __future__ import annotations

"""Authoritative first-run deployment wizard.

The Site Server owns the site database. A Processing Node runs local camera,
MediaMTX and recognition workers, but joins the existing Site Server
PostgreSQL database and never creates a second site database.
"""

import os

import socket

import sys

import re

import logging

from urllib.parse import urlsplit

import httpx

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QRadioButton, QVBoxLayout, QWizard, QWizardPage,
)

from app.config import settings

from app.branding import PRODUCT_NAME

from app.database_config import DatabaseConfig, POSTGRESQL, SQLITE, preflight

from app.deployment import (
    CONFIGURED,
    CONFIGURING,
    EDGE_NODE,
    OPERATOR_CLIENT,
    RECOVERY_REQUIRED,
    SITE_SERVER,
    DeploymentConfig,
    role_profile,
    save_deployment_config,
)

log = logging.getLogger("smartpark")

NODE_SCHEMA_TABLES = ("nodes", "node_auth_sessions", "node_gate_assignments")

def _label(text: str) -> QLabel:
    value = QLabel(text)
    value.setWordWrap(True)
    return value


def _page_body(page: QWizardPage, layout_class=None):
    """The page's content layout, inside a scroll area.

    Without it, a page taller than the wizard window was squeezed: rows of
    the PostgreSQL box were drawn on top of each other at zero height. Now
    every widget keeps the height it needs and the page scrolls instead.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    scroll = QScrollArea(page)
    scroll.setObjectName("setupPageScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content = QWidget()
    content.setObjectName("setupPageContent")
    # Keep the wizard page's own background (white in the Windows style).
    scroll.setStyleSheet("QScrollArea#setupPageScroll, QWidget#setupPageContent { background: transparent; }")
    scroll.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    scroll.setWidget(content)
    outer.addWidget(scroll)
    body = (layout_class or QVBoxLayout)(content)
    margins = body.contentsMargins()   # the style's page margins, as before
    body.setContentsMargins(margins.left(), margins.top(), margins.right() + 8, margins.bottom())
    if isinstance(body, QVBoxLayout):
        # Short pages keep their paragraphs together at the top instead of
        # spreading them over the window.
        body.setAlignment(Qt.AlignmentFlag.AlignTop)
    return body


def _release_version() -> str:
    """The installed release (its VERSION file), not the API's internal version number."""
    try:
        from app.config import install_directory

        marker = install_directory() / "VERSION"
        if marker.is_file():
            return marker.read_text(encoding="utf-8-sig").strip() or settings.app_version
    except OSError:
        pass
    return f"{settings.app_version} (development)"

class _ValidationPage(QWizardPage):
    """A wizard page whose Next button must pass its field validation."""

    def __init__(self, validator, parent=None):
        super().__init__(parent)
        self._validator = validator

    def validatePage(self) -> bool:
        return bool(self._validator())
