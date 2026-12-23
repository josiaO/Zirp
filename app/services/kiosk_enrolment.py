"""The code a cash kiosk scans in its setup screen, shown as a QR by the desktop.

It only says where this Site Server is:
``{"zirp_kiosk": 1, "servers": ["http://..."], "server_pin": "sha256/..."}``.
Nothing in it is secret: the kiosk still has to ask, and somebody still has to
approve it after comparing the 4-digit number (``kiosk_pairing``).
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

MAX_ADDRESSES = 4       # a PC with virtual network cards lists many; the QR must stay easy to scan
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


def setup_code(addresses: list[str], port: int, tls: dict | None = None) -> str:
    """What the QR on the desktop says, or "" when this PC has no LAN address to give.

    ``addresses`` are this PC's, best first; the kiosk tries each. With kiosk TLS
    on, they are https and the certificate's pin comes along, so the kiosk trusts
    this PC and no other from its very first message.
    """
    hosts = [address.split(":")[0] for address in addresses][:MAX_ADDRESSES]
    servers = [url for url in (kiosk_server_url(f"http://{host}:{port}", None, tls) for host in hosts) if not needs_lan_host(url)]
    if not servers:
        return ""
    payload = {"zirp_kiosk": 1, "servers": servers}
    if tls:
        payload["server_pin"] = tls["pin"]
    return json.dumps(payload, separators=(",", ":"))
