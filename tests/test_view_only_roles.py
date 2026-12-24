"""Manager and Owner look and change nothing: every route of the API is tried with both."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.models import AccessPlan, AuditLog, ParkingSession, RegisteredVehicle, Role, Site, User, UserRole

ROLES = ("Manager", "Owner")
PASSWORD = "long-enough-pass-1"

# Their own sign-in, and nothing else. A route added here is one a person who may change nothing can call.
OWN_SIGN_IN = {
    ("POST", "/auth/confirm"), ("POST", "/auth/password"), ("POST", "/auth/second-factor/start"),
    ("POST", "/auth/second-factor/enable"), ("POST", "/auth/second-factor/disable"),
}
MAY_READ = {
    "/auth/me", "/auth/second-factor", "/modules/navigation",
    "/reports/summary", "/reports/export.csv", "/reports/export.pdf", "/reports/payments.csv", "/reports/options", "/reports/daily-close", "/reports/monthly",
    "/manager/summary", "/manager/trends", "/manager/items",
}
ONLY_MANAGER = {"/manager/items/{kind}/{number}"}       # one item with its plate and photo
# Called without a person's sign-in. A route that shows up here by accident is open to everybody.
NO_PERSON = {
    # the sign-in itself; logout and the media token need the session's own token
    "POST /auth/login", "POST /auth/token", "POST /auth/logout", "POST /auth/media-token", "GET /auth/setup", "GET /auth/from-here",
    # a driver's phone: the long token of one receipt or account
    "GET /p/{token}", "GET /p/{token}/status", "GET /p/{token}/qr.png", "GET /p/{token}/crop.jpg", "GET /p/{token}/snapshot.jpg",
    "POST /p/{token}/pay", "GET /s/{token}", "POST /api/public/payment-intents", "GET /api/public/payment-status/{token}",
    "GET /api/public/subscription-plans", "POST /api/public/subscription-applications", "POST /api/public/subscription-links",
    "GET /api/public/subscription-applications/{token}", "GET /api/public/subscriptions/{token}",
    "GET /api/public/subscriptions/{token}/quote", "POST /api/public/subscriptions/{token}/pay", "GET /api/public/reach/{question}",
    # the photo link in an alert message, signed and short-lived
    "GET /manual-opens/{event_id}/photo.jpg",
    # payment providers, whose messages are verified
    "POST /api/webhooks/{provider_id}", "POST /payments/mobile-money/webhook",
    # kiosks and lane PCs, with a credential of their own
    "POST /kiosk/auth", "POST /kiosk/v1/pairing", "GET /kiosk/v1/pairing/server", "GET /kiosk/v1/pairing/{request_id}",
    "POST /node/auth", "POST /node/heartbeat", "GET /node/config", "GET /node/me",
    # pages, pictures and whether the service is up
    "GET /", "GET /assets/mediamtx-reader.js", "GET /assets/zirp-logo.png", "GET /assets/{asset_path:path}", "GET /favicon.ico",
    "GET /downloads/zirp-setup.exe", "GET /deployment/info",
    "GET /health", "GET /health/live", "GET /health/ready", "GET /health/database", "GET /health/pipeline",
}


def _routes(items):
    for route in items:
        if hasattr(route, "dependant"):
            for method in sorted((getattr(route, "methods", None) or {"WEBSOCKET"}) - {"HEAD", "OPTIONS"}):
                yield method, route
        else:
            inner = getattr(route, "routes", None) or getattr(getattr(route, "original_router", None), "routes", None)
            yield from _routes(inner or [])


def _asks_who(dependant) -> bool:
    """A person has to be signed in before the route does anything."""
    from app import security

    people = {security.current_user, security.current_user_password_due, security.media_user, security.media_file_user}
    return dependant.call in people or any(_asks_who(inner) for inner in dependant.dependencies)


@pytest.fixture(scope="module")
def site():
    from app.api_main import app, ensure_roles
    from app.security import create_session, hash_password

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    tokens = {}
    with Session() as db:
        ensure_roles(db)
        db.add(Site(id=1, name="Site", currency="TZS"))
        for name in (*ROLES, "Operator"):
            user = User(username=name.lower(), password_hash=hash_password(PASSWORD))
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role_id=db.scalar(select(Role.id).where(Role.name == name))))
            db.commit()
            tokens[name] = {"Authorization": f"Bearer {create_session(db, user)}"}
        db.add(ParkingSession(plate="TEST001", status="ACTIVE", public_token="t1", human_reference="R1", entry_event_id="e1"))
        plan = AccessPlan(name="Monthly")
        db.add(plan)
        db.flush()
        db.add(RegisteredVehicle(plate="TEST002", owner_name="A person", plan_id=plan.id))
        db.add(AuditLog(action="plate.correct", target_type="parking_session", target_id="1", detail="TEST003 -> TEST001"))
        db.commit()

    def override():
        with Session() as db:
            yield db

    before = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = override
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.security.short_session", Session)
        yield app, TestClient(app, raise_server_exceptions=False), tokens
    app.dependency_overrides.clear()
    app.dependency_overrides.update(before)
    engine.dispose()


def test_every_route_but_their_own_refuses_them(site):
    app, client, tokens = site
    allowed, tried = {role: set() for role in ROLES}, 0
    for method, route in _routes(app.routes):
        if method == "WEBSOCKET" or not _asks_who(route.dependant):
            continue
        if (method, route.path) in OWN_SIGN_IN:
            continue
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        tried += 1
        for role in ROLES:
            answer = client.request(method, path, headers=tokens[role], **({} if method == "GET" else {"json": {}}))
            if answer.status_code != 403:
                allowed[role].add((method, route.path, answer.status_code))
    assert tried > 200
    for role in ROLES:
        expected = MAY_READ | (ONLY_MANAGER if role == "Manager" else set())
        assert {(method, path) for method, path, _status in allowed[role]} == {("GET", path) for path in expected}, allowed[role]


def test_routes_without_a_sign_in_are_all_known(site):
    app = site[0]
    found = {f"{method} {route.path}" for method, route in _routes(app.routes) if not _asks_who(route.dependant)}
    assert found == NO_PERSON


@pytest.mark.parametrize("role", ROLES)
def test_reports_without_plates(site, role):
    _app, client, tokens = site
    for path in ("/reports/summary", "/reports/export.csv?kind=outstanding", "/reports/export.csv?kind=seasons",
                 "/reports/export.csv?kind=exceptions", "/reports/payments.csv", "/reports/daily-close", "/reports/monthly"):
        answer = client.get(path, headers=tokens[role])
        assert answer.status_code == 200, path
        assert not re.search(r"TEST00\d", answer.text), path
    assert "Hidden" in client.get("/reports/export.csv?kind=outstanding", headers=tokens[role]).text
    full = client.get("/reports/summary", headers=tokens["Operator"]).text
    assert all(plate in full for plate in ("TEST001", "TEST002", "TEST003"))        # the desk still sees them


def test_what_they_hold(site):
    _app, client, tokens = site
    held = {role: client.get("/auth/me", headers=tokens[role]).json() for role in ROLES}
    assert held["Manager"]["permissions"] == ["manager.plates", "manager.view", "reports.view"]
    assert held["Owner"]["permissions"] == ["manager.view", "reports.view"]
    assert all([row["page"] for row in who["navigation"]] == ["reports"] for who in held.values())


def test_they_can_change_their_own_password(site):
    _app, client, tokens = site
    answer = client.post("/auth/password", headers=tokens["Owner"], json={"current": PASSWORD, "new": "another-long-pass-2"})
    assert answer.status_code == 200, answer.text
