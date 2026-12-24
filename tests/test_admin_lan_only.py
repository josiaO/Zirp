"""Staff screens answer the site's own network only, and nothing becomes public unnoticed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api_main import app
from app.config import settings
from app.services import control_center, public_ingress as pi
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parents[1]
INTERNET = "203.0.113.9"
OUTSIDE = ("/", "/docs", "/openapi.json", "/auth/setup", "/auth/from-here", "/users", "/dashboard", "/assets/api.js")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    pi.reset_rate_limiter()
    monkeypatch.setattr(settings, "admin_networks", "")
    yield
    pi.reset_rate_limiter()


def reach(path, peer="192.168.1.20", **headers):
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    # No lifespan: only the answer of the guard matters here.
    return TestClient(app, client=(peer, 5000)).get(path, headers=named).status_code


@pytest.mark.parametrize("path", OUTSIDE)
def test_the_internet_does_not_reach_staff_paths(path):
    assert reach(path, INTERNET) == 404                                        # a port opened on the router
    assert reach(path, "127.0.0.1", x_forwarded_for=INTERNET) == 404           # a tunnel on this computer
    assert reach(path, "127.0.0.1", x_forwarded_for=f"192.168.1.5, {INTERNET}") == 404   # its first hop was made up
    assert reach(path, "127.0.0.1", x_forwarded_for=f"{INTERNET}, 192.168.1.5") == 404   # a second proxy inside
    assert reach(path, "127.0.0.1", cf_connecting_ip=INTERNET) == 404
    assert reach(path, "127.0.0.1", forwarded=f'for="{INTERNET}:4711";proto=https') == 404
    assert reach(path, "127.0.0.1", x_forwarded_for="unknown") == 404


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "192.168.1.20", "10.4.0.2", "172.20.1.1", "::ffff:192.168.1.20", "fe80::1%3", "fd12::7"])
def test_the_site_network_does(peer):
    assert reach("/auth/from-here", peer) == 200


def test_a_proxy_on_the_site_network_is_fine():
    assert reach("/auth/from-here", "192.168.1.2", x_forwarded_for="192.168.1.20:51000, 192.168.1.3") == 200
    assert reach("/auth/from-here", "127.0.0.1", forwarded='for="[fd12::7]:80"') == 200


def test_public_pages_and_health_stay_public():
    assert reach("/health", INTERNET) == 200
    assert pi.staff_allowed({}, (INTERNET, 1)) is False
    for path in ("/p/abc", "/api/webhooks/clickpesa"):
        assert pi.is_public_path(path)


def test_the_list_can_be_narrowed_or_widened_but_never_locks_the_server_out(monkeypatch):
    monkeypatch.setattr(settings, "admin_networks", "192.168.7.0/24, 198.51.100.4")
    assert reach("/auth/from-here", "192.168.7.9") == 200
    assert reach("/auth/from-here", "198.51.100.4") == 200
    assert reach("/auth/from-here", "192.168.1.20") == 404
    assert reach("/auth/from-here", "127.0.0.1") == 200
    monkeypatch.setattr(settings, "admin_networks", "nonsense")              # a hand-edited file: back to the default
    assert reach("/auth/from-here", "192.168.1.20") == 200
    assert reach("/auth/from-here", INTERNET) == 404


def test_the_setting_is_checked_when_saved():
    assert control_center.clean("admin_networks", "192.168.7.0/24, 10.0.0.5") == "192.168.7.0/24, 10.0.0.5"
    for bad in ("192.168.7.0/99", "office", "0.0.0.0/0", "::/0"):
        with pytest.raises(ValueError):
            control_center.clean("admin_networks", bad)
    assert control_center.needs_password("admin_networks")


def test_the_portal_learns_whether_the_site_is_https(site):  # noqa: F811
    client, headers = site
    assert client.get("/auth/from-here").json() == {"ok": True, "public_https": False}
    assert client.patch("/settings/site", headers=headers, json={"public_base_url": "https://pay.example.com"}).status_code == 200
    assert client.get("/auth/from-here").json()["public_https"] is True


# ---- nothing public by accident

PUBLIC = {
    "GET /health", "GET /manual-opens/{event_id}/photo.jpg",       # the photo link carries its own signature
    "GET /p/{token}", "GET /p/{token}/crop.jpg", "GET /p/{token}/qr.png", "GET /p/{token}/snapshot.jpg",
    "GET /p/{token}/status", "GET /s/{token}",
    "GET /api/public/reach/{question}",                            # answers only a question this server just asked itself
    "GET /api/public/payment-status/{token}", "POST /api/public/payment-intents",
    "GET /api/public/subscription-plans", "POST /api/public/subscription-applications",
    "GET /api/public/subscription-applications/{token}", "POST /api/public/subscription-links",
    "GET /api/public/subscriptions/{token}", "GET /api/public/subscriptions/{token}/quote",
    "POST /api/public/subscriptions/{token}/pay",
}
OPEN_ON_THE_LAN = {
    "GET /", "GET /assets/{asset_path:path}", "GET /assets/mediamtx-reader.js", "GET /assets/zirp-logo.png", "GET /favicon.ico",
    "GET /docs", "GET /docs/oauth2-redirect", "GET /redoc", "GET /openapi.json", "GET /downloads/zirp-setup.exe",
    "GET /deployment/info", "GET /health/database", "GET /health/live", "GET /health/pipeline", "GET /health/ready",
    "GET /auth/from-here", "GET /auth/setup", "POST /auth/login", "POST /auth/token", "POST /node/auth", "POST /kiosk/auth",
    "POST /kiosk/v1/pairing", "GET /kiosk/v1/pairing/{request_id}", "GET /kiosk/v1/pairing/server",
    # Checked by the handler: the provider's signature, or practice payments only.
    "POST /api/webhooks/{provider_id}", "POST /payments/mobile-money/webhook", "POST /p/{token}/pay",
}


def flat(routes):
    """Newer FastAPI keeps included routers whole; older ones list their routes directly."""
    for route in routes:
        if hasattr(route, "effective_candidates"):
            yield from flat(route.effective_candidates())
        else:
            yield route


def every_route():
    for route in flat(app.routes):
        for method in sorted((getattr(route, "methods", None) or {"GET"}) - {"HEAD", "OPTIONS"}):
            yield f"{method} {route.path}", method, route


def test_a_new_route_is_not_public_by_accident():
    """Fails when a route starts answering the internet. Add it to PUBLIC only if it is meant to."""
    found = {name for name, method, route in every_route()
             if pi.is_public_path(re.sub(r"\{[^}]*\}", "1", route.path), method)}
    assert found == PUBLIC
    # One route serves every provider; only these two names are public.
    assert pi.PUBLIC_PROVIDER_WEBHOOKS == {"/api/webhooks/clickpesa"}


def test_a_new_route_without_a_sign_in_is_noticed():
    """Fails when a route asks for no sign-in. Add it to OPEN_ON_THE_LAN only if that is right."""
    from app import security

    checks = {security.oauth2_scheme, security.node_oauth2_scheme}

    def signs_in(dependant):
        return dependant.call in checks or any(signs_in(one) for one in dependant.dependencies)

    found = {name for name, _method, route in every_route()
             if not (getattr(route, "dependant", None) and signs_in(route.dependant))}
    assert len(list(every_route())) > 250      # the walk above really sees the routers
    assert found - PUBLIC == OPEN_ON_THE_LAN


def test_there_are_no_websocket_routes_past_the_guard():
    assert not [r for r in flat(app.routes) if "WebSocket" in type(r).__name__]


# ---- the portal shares one port between drivers and staff

PORTAL_PUBLIC = {
    "a/[token]/page.tsx", "api/public/[...path]/route.ts", "api/webhooks/[...path]/route.ts", "apply/page.tsx", "m/[token]/page.tsx",
    "p/[token]/[asset]/route.ts", "p/[token]/page.tsx", "page.tsx", "s/[token]/page.tsx",
}


def test_a_new_portal_page_is_not_public_by_accident():
    root = REPO / "portal" / "app"
    pages = {p.relative_to(root).as_posix() for kind in ("page.tsx", "route.ts") for p in root.rglob(kind)}
    staff = {p for p in pages if p.startswith(("admin/", "api/zirp/"))}
    assert pages - staff == PORTAL_PUBLIC
    guard = (REPO / "portal" / "proxy.ts").read_text(encoding="utf-8")
    assert '"/admin/:path*"' in guard and '"/api/zirp/:path*"' in guard


def test_the_portal_can_only_make_the_calls_of_its_integrations_page():
    source = (REPO / "portal" / "app" / "admin" / "integration-actions.ts").read_text(encoding="utf-8")
    assert set(re.findall(r'\["([A-Z]+)", "([^"]+)"\]', source)) == {
        ("PATCH", "/settings/payments"), ("POST", "/settings/payments/test"), ("PATCH", "/settings/control"), ("POST", "/settings/control/test"),
        ("PUT", "/settings/alerts"), ("POST", "/settings/alerts/test"), ("PATCH", "/settings/digest"), ("POST", "/settings/digest/sample"), ("PATCH", "/settings/site"),
        ("POST", "/settings/public-access/lock"), ("POST", "/settings/public-access/check")}
