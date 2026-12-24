"""E-mail, through Resend or through a normal mail server (SMTP).

One place builds and sends every message; the choice, the key and the sender
address are Settings -> Integrations -> E-mail. Errors are written for the
person looking at that screen: what is wrong and which setting fixes it. A key
or password never appears in one.
"""

from __future__ import annotations

import base64
import hashlib
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from typing import Any

from app.config import settings

RESEND, SMTP = "resend", "smtp"
RESEND_URL = "https://api.resend.com/emails"
WHERE = "Settings → Integrations → E-mail"


class EmailError(RuntimeError):
    """Says what to correct; safe to show and to store."""


def provider(values: dict[str, Any] | None = None) -> str:
    """The chosen way to send. Nothing chosen yet: a mail server that was
    already set up keeps working, otherwise Resend."""
    def get(name: str) -> str:
        return str((values[name] if values is not None else getattr(settings, name)) or "").strip()

    chosen = get("alerts_email_provider").lower()
    if chosen in (RESEND, SMTP):
        return chosen
    return SMTP if get("alerts_smtp_host") else RESEND


def security(values: dict[str, Any] | None = None) -> str:
    """``starttls``, ``ssl`` or ``none``. Set up before this could be chosen:
    port 465 was SSL, every other port followed the STARTTLS switch."""
    def get(name: str) -> Any:
        return values[name] if values is not None else getattr(settings, name)

    chosen = str(get("alerts_smtp_security") or "").strip().lower()
    if chosen in ("starttls", "ssl", "none"):
        return chosen
    if int(get("alerts_smtp_port") or 587) == 465:
        return "ssl"
    return "starttls" if get("alerts_smtp_starttls") else "none"


def _sender() -> str:
    """"Name <address>", or "" when there is no usable address."""
    typed = str(settings.alerts_smtp_from or "").strip()
    if not typed and provider() == SMTP:
        typed = str(settings.alerts_smtp_username or "").strip()
    name, address = parseaddr(typed)
    if "@" not in address:
        return ""
    name = str(settings.alerts_email_from_name or "").strip() or name
    return formataddr((name, address)) if name else address


def missing() -> str:
    """What still has to be filled in, or "" when e-mail is ready."""
    if provider() == RESEND:
        if not str(settings.alerts_resend_api_key or "").strip():
            return "Resend API key"
    elif not str(settings.alerts_smtp_host or "").strip():
        return "Mail server"
    return "" if _sender() else "From address"


def send(to: str, subject: str, text: str, photo: bytes = b"", *, reference: str = "", html: str = "") -> str:
    """Send one message; returns the provider's id or "sent". Raises EmailError.

    ``html``: the same words with tables, for mail programs that show them.
    """
    empty = missing()
    if empty:
        raise EmailError(f"E-mail is not set up: fill in \"{empty}\" under {WHERE}.")
    subject = " ".join(str(subject).split())       # a header is one line
    if provider() == RESEND:
        return _send_resend(to, subject, text, photo, reference, html)
    return _send_smtp(to, subject, text, photo, html)


# ------------------------------------------------------------------ Resend --
def _send_resend(to: str, subject: str, text: str, photo: bytes, reference: str, html: str = "") -> str:
    import httpx

    body: dict[str, Any] = {"from": _sender(), "to": [to], "subject": subject, "text": text}
    if html:
        body["html"] = html
    if photo:
        body["attachments"] = [{"filename": "photo.jpg", "content": base64.b64encode(photo).decode("ascii")}]
    headers = {"Authorization": f"Bearer {settings.alerts_resend_api_key.strip()}", "User-Agent": "Zirp/1"}
    if reference:
        # A retry after a lost answer must not send the same alert twice.
        digest = hashlib.sha256("\n".join((reference, to, subject, text)).encode("utf-8")).hexdigest()
        headers["Idempotency-Key"] = f"zirp-{digest}"
    try:
        response = httpx.post(RESEND_URL, json=body, headers=headers,
                              timeout=float(settings.alerts_http_timeout_seconds or 8.0) * 2)
    except httpx.TimeoutException as exc:
        raise EmailError("Resend did not answer in time. Zirp tries again by itself.") from exc
    except httpx.HTTPError as exc:
        raise EmailError("Can't reach Resend. Check this server's internet connection.") from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    if response.status_code < 300:
        return str(data.get("id") or "sent")
    said = " ".join(str(data.get("message") or f"HTTP {response.status_code}").split())[:200]
    kind = str(data.get("name") or "").lower()
    if response.status_code == 409 and kind == "invalid_idempotent_request":
        return "sent"            # this alert was accepted before; only its photo differs now
    if kind == "monthly_quota_exceeded" or kind == "daily_quota_exceeded":
        raise EmailError(f"The Resend account has reached its sending limit ({said}).")
    if response.status_code == 429:
        raise EmailError(f"Resend asks to slow down ({said}). Zirp tries again by itself.")
    if "api key" in said.lower() or "api_key" in kind or response.status_code == 401:
        raise EmailError(f"Resend refused the API key ({said}). Create one at resend.com/api-keys and save it under {WHERE}.")
    if "domain" in said.lower() or "testing emails" in said.lower():
        raise EmailError(f"Resend refused the From address ({said}). Verify its domain at resend.com/domains.")
    raise EmailError(f"Resend did not accept the message: {said}")


# ------------------------------------------------------------- mail server --
def tls_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not settings.alerts_smtp_verify_certificate:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    try:
        # Windows fetches root certificates only when they are first needed, so
        # its own list can miss one that a mail provider uses.
        import certifi

        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return context


def _send_smtp(to: str, subject: str, text: str, photo: bytes, html: str = "") -> str:
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = subject, _sender(), to
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")
    if photo:
        message.add_attachment(photo, maintype="image", subtype="jpeg", filename="photo.jpg")
    host = settings.alerts_smtp_host.strip()
    port = int(settings.alerts_smtp_port or 587)
    timeout = float(settings.alerts_http_timeout_seconds or 8.0) * 2
    way = security()
    try:
        client = (smtplib.SMTP_SSL(host, port, timeout=timeout, context=tls_context()) if way == "ssl"
                  else smtplib.SMTP(host, port, timeout=timeout))
        with client:
            if way == "starttls":
                client.starttls(context=tls_context())
            if settings.alerts_smtp_username:
                client.login(settings.alerts_smtp_username, settings.alerts_smtp_password or "")
            client.send_message(message)
    except ssl.SSLCertVerificationError as exc:
        raise EmailError(f"The certificate of {host} could not be trusted ({getattr(exc, 'verify_message', '') or 'not valid'}). Check the server name. "
                         "For your own server on this network, switch off \"Check the server's certificate\".") from exc
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailError("The mail server refused the user name or password. "
                         "Gmail and Outlook need an app password, not the normal one.") from exc
    except smtplib.SMTPNotSupportedError as exc:
        raise EmailError(f"The mail server does not support this: {exc}. Check the port and \"Security\".") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise EmailError(f"The mail server refused the address {to}.") from exc
    except smtplib.SMTPSenderRefused as exc:
        raise EmailError("The mail server refused the From address. Use an address of this mail account.") from exc
    except socket.gaierror as exc:
        raise EmailError(f"The mail server {host} was not found. Check its name.") from exc
    except (TimeoutError, ConnectionError, ssl.SSLError, smtplib.SMTPServerDisconnected) as exc:
        raise EmailError(f"No working connection to {host} on port {port}. "
                         "Use port 587 with STARTTLS or port 465 with SSL, and check the internet connection.") from exc
    except smtplib.SMTPException as exc:
        raise EmailError(f"The mail server did not accept the message: {str(exc)[:200]}") from exc
    except OSError as exc:
        raise EmailError(f"Can't reach {host}. Check this server's network connection.") from exc
    return "sent"
