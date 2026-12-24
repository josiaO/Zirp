"""Compose the HTTP subsystem routers without owning application logic."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI

from . import alerts, cash_close, capture_calibration_routes, control_center, digest, kiosk_cash, kiosk_site, manager, payment_settings, payments, public_access, recognition, report_routes, setup_checklist, subscription_routes, vehicle_groups_routes


def register_subsystem_routers(app: FastAPI, handlers: Mapping[str, Any]) -> None:
    """Attach extracted subsystem route catalogs to the ASGI application."""

    app.include_router(recognition.register(handlers))
    app.include_router(payments.register(handlers))
    app.include_router(alerts.register())
    app.include_router(payment_settings.register())
    app.include_router(public_access.register())
    app.include_router(setup_checklist.register())
    app.include_router(control_center.register())
    app.include_router(digest.register())
    app.include_router(manager.register())
    app.include_router(cash_close.register())
    app.include_router(report_routes.register())
    app.include_router(kiosk_site.register())
    app.include_router(kiosk_cash.register())
    app.include_router(capture_calibration_routes.register())
    app.include_router(vehicle_groups_routes.register())
    app.include_router(subscription_routes.register())
