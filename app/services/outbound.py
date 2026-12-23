"""Requests to addresses that somebody typed on a settings screen.

Without a check, such an address could point back at this server (the camera
host on 127.0.0.1, PostgreSQL) or at a camera or barrier board on the network,
and Zirp would deliver the request for whoever typed it.

* This computer, link-local and special addresses are always refused.
* A private (LAN) address needs its host in "Devices on this network".
* The name is resolved once per request and the connection goes to exactly the
  address that was checked, so a DNS answer that changes in between is useless.
* Redirects are not followed; the answer is limited in size and in total time.
"""

from __future__ import annotations

import ipaddress
import json as jsonlib
import socket
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from app.config import settings

MAX_REPLY_BYTES = 64 * 1024
LAN_SETTING = "Settings → Integrations → Delivery → Devices on this network"
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class OutboundRefused(ValueError):
    """The address may not be used. The text is for the person who typed it."""


class OutboundFailed(RuntimeError):
    """The address is allowed, but no usable answer came back."""


class NameNotFound(OutboundFailed):
    pass


@dataclass(frozen=True)
class Reply:
    status_code: int
    text: str

    def json(self) -> Any:
        return jsonlib.loads(self.text)


def _plain(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The address that is really reached, unwrapped from IPv6 notation."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return inner or ip
    return ip


def reach(address: str) -> str:
    """``never`` (this computer, special), ``lan`` or ``public``."""
    ip = _plain(address)
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return "never"
    return "public" if ip.is_global else "lan"


def _host(text: str) -> str:
    return text.strip().strip("[]").rstrip(".").lower()


_lan_override: ContextVar[str | None] = ContextVar("outbound_lan", default=None)


@contextmanager
def lan_also(raw: str):
    """Check against a list of LAN hosts that is being saved together with the address."""
    token = _lan_override.set(str(raw or ""))
    try:
        yield
    finally:
        _lan_override.reset(token)


def lan_hosts() -> frozenset[str]:
    raw = _lan_override.get()
    raw = str(settings.alerts_lan_addresses or "") if raw is None else raw
    return frozenset(_host(part) for part in raw.replace(";", ",").split(",") if part.strip())


def _parts(url: str) -> tuple[Any, str, int]:
    import httpx

    try:
        parsed = httpx.URL(str(url or "").strip())
    except (httpx.InvalidURL, ValueError) as exc:
        raise OutboundRefused("The address is not a valid web address.") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        raise OutboundRefused("The address must start with http:// or https://")
    return parsed, _host(parsed.host), parsed.port or (443 if parsed.scheme == "https" else 80)


def check(url: str) -> list[str]:
    """The checked addresses behind *url*. Raises OutboundRefused or NameNotFound."""
    _parsed, host, port = _parts(url)
    try:
        found = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError) as exc:
        raise NameNotFound(f"{host} was not found. Check the address and this server's internet connection.") from exc
    if not found:
        raise NameNotFound(f"{host} was not found.")
    allowed = lan_hosts()
    for address in found:             # one bad address is enough: which one is used is not ours to choose
        kind = reach(address)
        if kind == "never":
            raise OutboundRefused(f"{host} points at this computer or at a special address. Zirp never sends there.")
        if kind == "lan" and host not in allowed and str(_plain(address)) not in allowed:
            raise OutboundRefused(f"{host} is on the local network. If that is intended, add it under {LAN_SETTING}.")
    return found


def check_when_saving(url: str) -> None:
    """Refuse a bad address on the screen. A name that can't be looked up now
    (no internet) is accepted: every request checks it again."""
    try:
        check(url)
    except NameNotFound:
        pass


def _send(method: str, url: str, body: bytes, headers: dict[str, str], timeout: float) -> Reply:
    import httpx

    parsed, host, _port = _parts(url)
    addresses = check(url)
    headers = {**headers, "Host": parsed.netloc.decode("ascii")}
    # trust_env=False: a proxy would look the name up again, unchecked.
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for left, address in zip(range(len(addresses) - 1, -1, -1), addresses):
            try:
                # The certificate is still checked against the name, not the number.
                with client.stream(method, parsed.copy_with(host=address), content=body, headers=headers,
                                   extensions={"sni_hostname": host}) as response:
                    data = b""
                    for chunk in response.iter_bytes(8192):
                        data += chunk
                        if len(data) >= MAX_REPLY_BYTES:
                            break
                    return Reply(response.status_code, data[:MAX_REPLY_BYTES].decode("utf-8", "replace"))
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if not left:
                    raise OutboundFailed(f"No connection to {host} ({type(exc).__name__}).") from exc
            except httpx.TimeoutException as exc:
                raise OutboundFailed(f"{host} did not answer in time.") from exc
            except httpx.HTTPError as exc:
                raise OutboundFailed(f"The connection to {host} failed ({type(exc).__name__}).") from exc
    raise OutboundFailed(f"No connection to {host}.")


def post(url: str, *, content: bytes | None = None, json: Any = None, headers: dict[str, str] | None = None,
         timeout: float = 8.0) -> Reply:
    """POST to a typed address. A redirect is returned as its 3xx status, never followed."""
    headers = dict(headers or {})
    if json is not None:
        content = jsonlib.dumps(json).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    return request("POST", url, content=content, headers=headers, timeout=timeout)


def request(method: str, url: str, *, content: bytes | None = None, headers: dict[str, str] | None = None,
            timeout: float = 8.0) -> Reply:
    """Any method to a typed address, with the same checks and limits."""
    result: dict[str, Any] = {}

    def work() -> None:
        try:
            result["reply"] = _send(method, url, content or b"", dict(headers or {}), timeout)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            result["error"] = exc

    # httpx limits each read, not the whole exchange: a server sending one byte
    # at a time could hold up every other alert.
    thread = threading.Thread(target=work, name="outbound-post", daemon=True)
    thread.start()
    thread.join(timeout * 2)
    if "error" in result:
        raise result["error"]
    if "reply" not in result:
        raise OutboundFailed("The other system took too long to answer.")
    return result["reply"]


# --------------------------------------------------------------- ClickPesa --
def clickpesa_address_problem(url: str) -> str:
    """Why this may not be the ClickPesa address, or "". The API key goes there."""
    from app.infrastructure.payments.clickpesa import is_mock_host

    if not url or is_mock_host(url):
        return ""                     # empty: the built-in address
    try:
        parsed, host, _port = _parts(url)
    except OutboundRefused as exc:
        return str(exc)
    if parsed.scheme != "https":
        return "ClickPesa address must start with https:// (http:// is only for a local test server)."
    if host != "clickpesa.com" and not host.endswith(".clickpesa.com"):
        return "ClickPesa address must be on clickpesa.com, or a test server on this network."
    return ""


def same_host(one: str, other: str) -> bool:
    """Whether two addresses (or bare host names) send to the same place over the same scheme."""
    def key(text: str) -> tuple:
        text = str(text or "").strip()
        if "://" not in text:
            return "", _host(text), 0
        parsed, host, port = _parts(text)
        return parsed.scheme, host, port

    try:
        return key(one) == key(other)
    except OutboundRefused:
        return False
