"""The enrolment QR an Android cash kiosk scans in its setup screen.

Payload (compact JSON):
``{"zirp_kiosk": 1, "server": ..., "device_id": ..., "credential": ..., "server_pin": ...}``.
``server_pin`` is present only when the Site Service runs its kiosk TLS listener;
the server URL then uses https and that port.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}


def kiosk_server_url(base_url: str, host: str | None = None, tls: dict | None = None) -> str:
    """The URL a kiosk on the LAN should use. ``host`` overrides the host in ``base_url``."""
    parts = urlsplit(base_url if "://" in base_url else f"http://{base_url}")
    name = (host or parts.hostname or "").strip()
    if ":" in name and not name.startswith("["):
        name = f"[{name}]"
    if tls:
        return f"https://{name}:{int(tls['port'])}"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{name}:{port}"


def needs_lan_host(url: str) -> bool:
    return (urlsplit(url).hostname or "") in LOCAL_HOSTS


def enrolment_payload(created: dict, server_url: str) -> str:
    tls = created.get("kiosk_tls") or None
    payload = {
        "zirp_kiosk": 1,
        "server": server_url,
        "device_id": created.get("device_id"),
        "credential": created.get("credential"),
    }
    if tls and tls.get("pin"):
        payload["server_pin"] = tls["pin"]
    return json.dumps(payload, separators=(",", ":"))
