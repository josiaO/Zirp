"""Narrow public surface for the payments tunnel.

Cameras, MediaMTX, the HVX host, gate APIs, PostgreSQL and the admin API are
never exposed to the internet. A public tunnel / reverse proxy (for example a
Cloudflare Tunnel `ingress` rule) forwards only the hostnames listed in
``SMARTPARK_PUBLIC_INGRESS_HOSTS`` to this Site Service, and this middleware
refuses everything on those hostnames except the payment surface below.

The Site Service itself keeps binding to 127.0.0.1; the tunnel connector is a
separate process (PublicIngressProvider) that is optional and never required
for local parking, cash or kiosk payments.
"""

from __future__ import annotations

from collections import defaultdict, deque
import threading
import time

from app.config import settings

PUBLIC_EXACT_PATHS: tuple[str, ...] = ("/health",)
PUBLIC_PROVIDER_WEBHOOKS: frozenset[str] = frozenset({
    "/api/webhooks/flutterwave",
    "/api/webhooks/clickpesa",
})


class _RateLimiter:
    """Small process-local guard for the public surface.

    A reverse proxy should provide the production/distributed limit. This
    guard is still useful on a single Site Server and deliberately keys only
    on the client and route family; receipt tokens are never retained.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def allow(self, key: tuple[str, str], *, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        cutoff = now - max(1.0, float(window_seconds))
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max(1, int(limit)):
                return False
            bucket.append(now)
            # Bound memory when a public hostname sees many short-lived clients.
            if len(self._hits) > 10_000:
                stale = [name for name, values in self._hits.items() if not values or values[-1] <= cutoff]
                for name in stale[:2_000]:
                    self._hits.pop(name, None)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_rate_limiter = _RateLimiter()


def reset_rate_limiter() -> None:
    """Clear in-process buckets for tests and controlled local restarts."""
    _rate_limiter.reset()


def _ticket_route(path: str) -> tuple[str, str] | None:
    parts = [part for part in (path or "").split("/") if part]
    if len(parts) == 2 and parts[0] == "p":
        return "receipt", "page"
    if len(parts) == 3 and parts[0] == "p":
        return "receipt", parts[2]
    return None


def public_route_category(path: str, method: str | None = None) -> str | None:
    """Return the public route family, or ``None`` for a private route.

    ``method=None`` is useful for documentation/tests that ask whether a path
    belongs to the public surface at all. The middleware always supplies the
    actual method and therefore enforces the method-aware policy.
    """
    verb = (method or "").upper()
    ticket = _ticket_route(path)
    if ticket:
        _, leaf = ticket
        if leaf == "page" and (not verb or verb in {"GET", "HEAD"}):
            return "receipt-page"
        if leaf in {"status", "snapshot.jpg", "crop.jpg", "qr.png"} and (not verb or verb in {"GET", "HEAD"}):
            return f"receipt-{leaf.split('.', 1)[0]}"
        # Simulated payment and kiosk cash are intentionally not reachable via
        # the public hostname, even though their route handlers have defense-
        # in-depth checks of their own.
        return None
    parts = [part for part in (path or "").split("/") if part]
    if len(parts) == 2 and parts[0] == "s" and (not verb or verb in {"GET", "HEAD"}):
        return "receipt-short-link"
    if path == "/api/public/payment-intents" and (not verb or verb == "POST"):
        return "payment-intent"
    if (path or "").startswith("/api/public/payment-status/") and (not verb or verb in {"GET", "HEAD"}):
        return "payment-status"
    if path in PUBLIC_PROVIDER_WEBHOOKS and (not verb or verb == "POST"):
        return "provider-webhook"
    # Subscriptions: applying, the applicant's status page, and the account
    # payment page. Every lookup takes a secret token from a link, never a plate.
    if path == "/api/public/subscription-plans" and (not verb or verb in {"GET", "HEAD"}):
        return "subscription-plans"
    if path == "/api/public/subscription-applications" and (not verb or verb == "POST"):
        return "subscription-apply"
    if path == "/api/public/subscription-links" and (not verb or verb == "POST"):
        return "subscription-links"
    if len(parts) == 4 and parts[:3] == ["api", "public", "subscription-applications"] and (not verb or verb in {"GET", "HEAD"}):
        return "subscription-status"
    if len(parts) == 4 and parts[:3] == ["api", "public", "subscriptions"] and (not verb or verb in {"GET", "HEAD"}):
        return "subscription-account"
    if len(parts) == 5 and parts[:3] == ["api", "public", "subscriptions"]:
        if parts[4] == "quote" and (not verb or verb in {"GET", "HEAD"}):
            return "subscription-quote"
        if parts[4] == "pay" and (not verb or verb == "POST"):
            return "subscription-pay"
    if path in PUBLIC_EXACT_PATHS and (not verb or verb in {"GET", "HEAD"}):
        return "health"
    # Manual-open alert photo: the handler accepts only an unexpired HMAC
    # signature, so a supervisor can open the SMS link from outside the site.
    if len(parts) == 3 and parts[0] == "manual-opens" and parts[1].isdigit() and parts[2] == "photo.jpg" \
            and (not verb or verb in {"GET", "HEAD"}):
        return "alert-photo"
    return None


def is_public_path(path: str, method: str | None = None) -> bool:
    return public_route_category(path, method) is not None


def ingress_hosts() -> frozenset[str]:
    raw = settings.public_ingress_hosts or ""
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


def host_of(headers: dict[str, str]) -> str:
    """Hostname as seen by the tunnel (X-Forwarded-Host wins), without port."""
    host = headers.get("x-forwarded-host") or headers.get("host") or ""
    host = host.split(",")[0].strip().lower()
    if host.startswith("["):  # IPv6 literal
        return host.split("]")[0] + "]"
    return host.split(":")[0]


def is_public_ingress_request(headers: dict[str, str]) -> bool:
    hosts = ingress_hosts()
    if not hosts:
        return False
    return host_of(headers) in hosts


def request_allowed(path: str, headers: dict[str, str], method: str | None = None) -> bool:
    """True unless the request arrived via the public tunnel for a non-public path."""
    if not is_public_ingress_request(headers):
        return True
    return is_public_path(path, method)


def privacy_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store, no-cache, must-revalidate, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }


def describe() -> dict:
    return {
        "enabled": bool(ingress_hosts()),
        "hosts": sorted(ingress_hosts()),
        "public_paths": [
            "GET /p/{token}",
            "GET /s/{token}",
            "GET /p/{token}/status",
            "GET /p/{token}/snapshot.jpg",
            "GET /p/{token}/crop.jpg",
            "GET /p/{token}/qr.png",
            "POST /api/public/payment-intents",
            "GET /api/public/payment-status/{token}",
            "GET /api/public/subscription-plans",
            "POST /api/public/subscription-applications",
            "GET /api/public/subscription-applications/{token}",
            "POST /api/public/subscription-links",
            "GET /api/public/subscriptions/{token}",
            "GET /api/public/subscriptions/{token}/quote",
            "POST /api/public/subscriptions/{token}/pay",
            "POST /api/webhooks/flutterwave",
            "POST /api/webhooks/clickpesa",
            "GET /health",
        ],
    }


PUBLIC_RATE_LIMITS: dict[str, tuple[int, float]] = {
    "payment-intent": (10, 60.0),
    "subscription-apply": (10, 600.0),
    "subscription-links": (3, 600.0),
    "subscription-pay": (10, 60.0),
    "subscription-quote": (120, 60.0),
    "subscription-account": (60, 60.0),
    "subscription-status": (60, 60.0),
    "subscription-plans": (60, 60.0),
    "provider-webhook": (120, 60.0),
    "payment-status": (120, 60.0),
    "alert-photo": (30, 60.0),
}
DEFAULT_PUBLIC_RATE_LIMIT: tuple[int, float] = (180, 60.0)


def client_key(headers: dict[str, str], peer, *, public: bool) -> str:
    """Client identity for rate limiting.

    Via the tunnel every request comes from the local connector, so the
    client is taken from the proxy: CF-Connecting-IP, else the *last*
    X-Forwarded-For hop (the one our proxy appended; earlier hops are
    client-supplied and spoofable). On the LAN only the TCP peer counts.
    """
    peer_host = str((peer or ("unknown", 0))[0])
    if not public:
        return peer_host
    connecting = (headers.get("cf-connecting-ip") or "").strip()
    if connecting:
        return connecting
    hops = [hop.strip() for hop in (headers.get("x-forwarded-for") or "").split(",") if hop.strip()]
    if hops:
        return hops[-1]
    return (headers.get("x-real-ip") or "").strip() or peer_host


class PublicIngressGuard:
    """Pure-ASGI middleware: 404 for non-public paths on public hostnames."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        path = scope.get("path") or "/"
        method = (scope.get("method") or "GET").upper()
        public_request = is_public_ingress_request(headers)
        if request_allowed(path, headers, method):
            category = public_route_category(path, method)
            # The payment surface is rate-limited for every client, not only
            # via the tunnel hostname: the same routes answer on the LAN.
            # /health stays unlimited locally: launchers and watchdogs poll it.
            if category is not None and (public_request or category != "health"):
                client = client_key(headers, scope.get("client"), public=public_request)
                limit, window = PUBLIC_RATE_LIMITS.get(category, DEFAULT_PUBLIC_RATE_LIMIT)
                if not _rate_limiter.allow((client, category), limit=limit, window_seconds=window):
                    body = b'{"detail":"Too many requests"}'
                    await send({
                        "type": "http.response.start",
                        "status": 429,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"retry-after", str(int(window)).encode()),
                            *[(key.lower().encode(), value.encode()) for key, value in privacy_headers().items()],
                        ],
                    })
                    await send({"type": "http.response.body", "body": body})
                    return
            if public_request:

                async def send_public(message):
                    if message.get("type") == "http.response.start":
                        existing = {key.lower(): value for key, value in message.get("headers", [])}
                        for key, value in privacy_headers().items():
                            existing.setdefault(key.lower().encode(), value.encode())
                        message = {**message, "headers": list(existing.items())}
                    await send(message)

                await self.app(scope, receive, send_public)
                return
            await self.app(scope, receive, send)
            return
        body = b'{"detail":"Not Found"}'
        await send({
            "type": "http.response.start",
            "status": 404,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
