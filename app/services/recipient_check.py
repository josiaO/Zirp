"""The address rules of alert recipients, shared by the server and the desktop's table."""

from __future__ import annotations

import re

CHANNELS = ("sms", "email", "webhook")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def checked_address(channel: str, to: str) -> str:
    """The address as it is stored, or ValueError in words for the screen."""
    to = str(to or "").strip()
    if channel not in CHANNELS:
        raise ValueError("choose SMS, E-mail or Webhook")
    if channel == "sms":
        from app.infrastructure.payments.common import normalize_msisdn

        try:
            return normalize_msisdn(to)
        except ValueError:
            raise ValueError(f"{to!r} is not a phone number. Write for example +255700000000") from None
    if channel == "email":
        if not _EMAIL.match(to):
            raise ValueError(f"{to!r} is not an e-mail address. Write for example manager@example.com")
    elif not re.match(r"^https?://[^\s]+$", to):
        raise ValueError("a webhook address must start with https:// (or http://)")
    return to
