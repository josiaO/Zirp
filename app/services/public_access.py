"""How drivers' phones and ClickPesa reach a server that lives on a local network.

Nothing here opens a door. The site puts a tunnel or a reverse proxy in front
(``steps`` says how) and Zirp helps with the two things that go wrong: more than
the payment pages being published, and an address that does not work.

``check`` sends requests from this server to its own public address, so they
travel over the internet and back in like a driver's. That proves the path, not
that every network can use it: a phone with Wi-Fi off is still the last test.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.config import settings
from app.services import outbound, public_ingress

log = logging.getLogger("smartpark")

KEY = "public_access_check"
CALLBACK = "/api/webhooks/clickpesa"
REACH = "/api/public/reach/"
# One staff page of each program that may be behind the address; none may answer.
STAFF_PAGES = ("/admin/login", "/auth/from-here", "/openapi.json")
PORTAL_PORT = 3000
_SECONDS = 8.0

_waiting: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


# ------------------------------------------------------------- the address --
def address(db: Session | None) -> str:
    from app.services.receipts import resolve_public_base_url

    return resolve_public_base_url(db)


def host_of(base: str) -> str:
    return (urlsplit(base).hostname or "").strip().lower().rstrip(".")


def problem(base: str) -> str:
    """Why this address can't be reached from the internet, or ""."""
    if not base:
        return "No public address is set yet."
    parts, host = urlsplit(base), host_of(base)
    if parts.scheme != "https":
        return "The public address must start with https://. ClickPesa and phones need it."
    try:
        ipaddress.ip_address(host)
        return "The public address must be a name, such as pay.example.com, not a number."
    except ValueError:
        pass
    if "." not in host or host.endswith((".local", ".lan", ".internal", ".localhost", ".home.arpa")):
        return f"{host} is a name on your own network. The internet can't find it."
    if parts.path.strip("/"):
        return "The public address must be only the name, without anything after it."
    return ""


def locked(base: str) -> bool:
    return bool(base) and host_of(base) in public_ingress.ingress_hosts()


# ------------------------------------------------------ proof that it is us --
def _new_question() -> tuple[str, str]:
    question, answer, now = secrets.token_urlsafe(24), secrets.token_urlsafe(24), time.monotonic()
    with _lock:
        for old in [key for key, (_answer, until) in _waiting.items() if until < now]:
            del _waiting[old]
        _waiting[question] = (answer, now + 60)
    return question, answer


def answer_to(question: str) -> str | None:
    """The answer to a question this server asked itself in the last minute, once."""
    with _lock:
        answer, until = _waiting.pop(question, ("", 0.0))
    return answer if answer and until >= time.monotonic() else None


# -------------------------------------------------------------- the check --
def _row(name: str, ok: bool | None, text: str) -> dict[str, Any]:
    return {"name": name, "ok": ok, "text": text}


def _json(reply: outbound.Reply) -> dict[str, Any]:
    try:
        body = reply.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _result(rows: list[dict[str, Any]]) -> dict[str, Any]:
    failed = [row for row in rows if row["ok"] is False]
    unknown = [row for row in rows if row["ok"] is None]
    message = (failed or unknown or [_row("", True, "Drivers and ClickPesa can reach this site, and the staff pages are not published.")])[0]["text"]
    return {"ok": False if failed else None if unknown else True, "message": message, "rows": rows}


def run_check(base: str) -> dict[str, Any]:
    """Ask the public address for this server. Blocking; never raises for a bad address."""
    wrong = problem(base)
    if wrong:
        return _result([_row("Address", False, wrong)])
    host = host_of(base)
    try:
        if any(outbound.reach(found) != "public" for found in outbound.check(base)):
            raise outbound.OutboundRefused("on the local network")
    except outbound.NameNotFound:
        return _result([_row("Address", False, f"{host} was not found. Finish the tunnel or the DNS record, and check this server's internet connection.")])
    except outbound.OutboundRefused:
        # The network's own name server answers, so nothing sent from here would leave the building.
        return _result([_row("Address", None, f"Inside your network {host} points at a local address, so it can't be tested from here. "
                                              "Open it on a phone with Wi-Fi off.")])
    rows = []
    question, answer = _new_question()
    try:
        reply = outbound.request("GET", f"{base}{REACH}{question}", timeout=_SECONDS)
    except (outbound.OutboundFailed, outbound.OutboundRefused) as exc:
        return _result([_row("Payment pages", False, f"Nothing answered: {exc} Check that the tunnel or proxy is running.")])
    if reply.status_code != 200 or _json(reply).get("answer") != answer:
        return _result([_row("Payment pages", False, _not_us(host, reply))])
    rows.append(_row("Payment pages", True, f"{host} reaches this Zirp server."))

    try:
        # Without a signature Zirp must refuse it: nothing is recorded or credited.
        reply = outbound.request("POST", f"{base}{CALLBACK}", content=b"{}",
                                 headers={"Content-Type": "application/json"}, timeout=_SECONDS)
        ours = reply.status_code == 401 and _json(reply).get("ok") is False
        rows.append(_row("ClickPesa callback", ours, "Payment messages from ClickPesa can get in." if ours else
                         f"Payment messages are stopped before they reach Zirp (HTTP {reply.status_code}). "
                         f"Allow POST to {CALLBACK} in the tunnel, proxy or its bot protection."))
    except (outbound.OutboundFailed, outbound.OutboundRefused) as exc:
        rows.append(_row("ClickPesa callback", False, f"The callback address did not answer: {exc}"))

    open_pages, silent = [], []
    for page in STAFF_PAGES:
        try:
            if 200 <= outbound.request("GET", f"{base}{page}", timeout=_SECONDS).status_code < 300:
                open_pages.append(page)
        except (outbound.OutboundFailed, outbound.OutboundRefused):
            silent.append(page)
    if open_pages:
        rows.append(_row("Staff pages", False,
                         f"A staff page answers at the public address ({', '.join(open_pages)}). Press \"Allow only the payment pages\" and, "
                         "for the portal, make the proxy report the visitor's address. If a phone with Wi-Fi off sees \"Not Found\" there, "
                         "only your router loops back and all is well."))
    elif silent:
        rows.append(_row("Staff pages", None, f"No answer for {', '.join(silent)}, so this could not be checked. Try again."))
    else:
        rows.append(_row("Staff pages", True, "The sign-in and staff pages are not published."))
    return _result(rows)


def _not_us(host: str, reply: outbound.Reply) -> str:
    code = reply.status_code
    if code in {502, 503, 504, 521, 522, 523, 530}:
        return f"The tunnel or proxy answers, but it can't reach Zirp (HTTP {code}). Check its service address, for example {service_url()}."
    if 300 <= code < 400:
        return f"{host} redirects to another address. Set the final address as the public address."
    if code == 403:
        return f"{host} refuses the request (HTTP 403). Switch off the login page or bot protection for the payment pages."
    return f"{host} answers, but not with this Zirp server (HTTP {code}). Point the tunnel or proxy at {service_url()}."


def check(db: Session) -> dict[str, Any]:
    from app.models import SiteSetting

    base = address(db)
    db.rollback()                   # no database connection is held while waiting for the internet
    result = {**run_check(base), "at": datetime.now(timezone.utc).isoformat(), "address": base}
    row = db.get(SiteSetting, KEY)
    if row is None:
        db.add(SiteSetting(key=KEY, value=result))
    else:
        row.value = result
    db.commit()
    return result


def last_check(db: Session | None) -> dict[str, Any] | None:
    """The last result, unless the address changed since."""
    from app.models import SiteSetting

    row = db.get(SiteSetting, KEY) if db is not None else None
    found = row.value if row is not None and isinstance(row.value, dict) else None
    return found if found and found.get("address") == address(db) else None


# --------------------------------------------------------------- the lock --
def lock(db: Session, asked_at: str = "") -> bool:
    """List the public name, so it reaches the payment pages only. False: it was listed already.

    *asked_at*: the name the person's own screen uses, which must keep working.
    """
    from app.services import control_center

    base = address(db)
    wrong = problem(base)
    if wrong:
        raise ValueError(wrong)
    host = host_of(base)
    if host == public_ingress.host_of({"host": asked_at}):
        raise ValueError(f"This screen itself uses {host}. Connect it to the server's local address first, or it would lock itself out.")
    if locked(base):
        return False
    names = [*sorted(public_ingress.ingress_hosts()), host]
    control_center.save(db, {"public_ingress_hosts": ", ".join(names)})
    return True


# -------------------------------------------------------------- the guide --
def service_url() -> str:
    return f"http://localhost:{int(settings.api_port)}"


def _steps(base: str, checked: dict[str, Any] | None) -> list[dict[str, Any]]:
    name = host_of(base) if not problem(base) else "pay.yourdomain.com"
    return [
        {"step": "name", "done": not problem(base),
         "text": f"Choose a name on a domain you own, such as {name}, and save it as the public address: https://{name}"},
        {"step": "tunnel", "done": bool(checked and checked["rows"] and checked["rows"][0]["ok"]),
         "text": "Connect that name to this server with one of the two recipes below."},
        {"step": "lock", "done": locked(base),
         "text": "Press \"Allow only the payment pages\". Through that name nobody can then open the staff pages, gates, cameras or kiosks."},
        {"step": "check", "done": checked["ok"] if checked else False,
         "text": "Press \"Check from the internet\". Then open the address on a phone with Wi-Fi off."},
        {"step": "clickpesa", "done": None,
         "text": f"Give ClickPesa the callback address: https://{name}{CALLBACK}"},
    ]


def _recipes(base: str) -> list[dict[str, str]]:
    name = host_of(base) if not problem(base) else "pay.yourdomain.com"
    caddy = "\n".join([
        f"{name} {{",
        f"    @pay path /p/* /s/* /api/public/* {CALLBACK} /manual-opens/*/photo.jpg",
        "    handle @pay {",
        f"        reverse_proxy {service_url().removeprefix('http://')}",
        "    }",
        "    handle {",
        "        respond \"Not Found\" 404",
        "    }",
        "}",
    ])
    return [
        {"id": "cloudflare", "title": "Cloudflare Tunnel (no router changes)", "text": "\n".join([
            "Needs a domain that is managed at Cloudflare.",
            "1. In the Cloudflare dashboard open Networking → Tunnels and press Create a tunnel. Give it a name.",
            "2. Choose Windows, copy the installation command and run it on this server as administrator.",
            "3. When it is connected, open the tunnel's Routes tab: Add route → Published application.",
            f"4. Subdomain and domain: {name}. Leave the path empty. Service URL: {service_url()}",
            "5. Add nothing else to this tunnel: no camera, database, remote desktop or kiosk address.",
        ]), "copy": service_url()},
        {"id": "caddy", "title": "Your own reverse proxy (Caddy)", "text": "\n".join([
            "Needs a fixed public address, and ports 80 and 443 forwarded by your router to the computer that runs Caddy.",
            f"1. Point {name} at your public address in the DNS of your domain.",
            "2. Put the lines below in the Caddyfile and restart Caddy. It gets its own certificate.",
            "3. Forward no other port. If Caddy runs on another computer, write this server's address in place of localhost.",
        ]), "copy": caddy},
    ]


def view(db: Session) -> dict[str, Any]:
    base = address(db)
    checked = last_check(db)
    ready = not problem(base)
    return {
        "address": base, "problem": problem(base), "locked": locked(base),
        # zirp.env wins over the screen: say so instead of saving something without effect.
        "address_in_file": bool((settings.public_base_url or "").strip()),
        "callback_url": f"{base}{CALLBACK}" if ready else "",
        "service_url": service_url(), "portal_url": f"http://localhost:{PORTAL_PORT}",
        "public_paths": public_ingress.describe()["public_paths"],
        "steps": _steps(base, checked), "recipes": _recipes(base), "last_check": checked,
    }


def summary(db: Session) -> dict[str, str]:
    """One line for the status card."""
    base, checked = address(db), last_check(db)
    if not base:
        return {"state": "off", "text": "Not set up. Cash and kiosks work without it."}
    if problem(base):
        # A site that only serves its own Wi-Fi is complete, not broken.
        return {"state": "off", "text": f"{base} works on the site's own network only."}
    if checked is None:
        return {"state": "attention", "text": f"{host_of(base)} was not checked yet."}
    when = re.sub(r"T(\d\d:\d\d).*", r" \1 UTC", checked["at"])
    if checked["ok"]:
        return {"state": "ready", "text": f"{host_of(base)} worked when last checked ({when})."}
    return {"state": "attention", "text": checked["message"]}
