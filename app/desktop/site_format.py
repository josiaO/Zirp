"""One way to write a time, a day and an amount on every desktop screen.

The Site Server sends most moments in UTC. They are shown in the site's time
zone and in the format chosen under Settings, Site, whatever this computer's
own clock is set to.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.services.site_policy import DEFAULT_SITE_POLICY, TIME_FORMATS, format_when

DASH = "—"
_KEYS = ("timezone", "date_format", "time_format", "currency")
_site: dict = {}


def use_site(info: dict | None) -> None:
    """What the server says about its site at sign-in. An older server says nothing."""
    _site.clear()
    _site.update({key: info[key] for key in _KEYS if (info or {}).get(key)})
    try:
        ZoneInfo(_site.get("timezone") or "UTC")
    except Exception:
        _site.pop("timezone", None)         # a name this computer does not know


def _policy() -> dict:
    return {**DEFAULT_SITE_POLICY, **_site}


def _moment(value) -> datetime | None:
    if isinstance(value, datetime):
        when = value
    else:
        try:
            when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if _site.get("timezone"):
        return when.astimezone(ZoneInfo(_site["timezone"]))
    # The site's zone is not known: a time that came with one keeps it, UTC becomes this computer's time.
    return when if when.utcoffset() else when.astimezone()


def site_when(value, *, empty: str = DASH) -> str:
    """Date and time at the site."""
    when = _moment(value) if value else None
    return format_when(when, _policy(), local=True) if when else (str(value) if value else empty)


def site_clock(value, *, empty: str = DASH) -> str:
    """Only the time of day at the site."""
    when = _moment(value) if value else None
    if when is None:
        return empty
    pattern = TIME_FORMATS.get(str(_policy()["time_format"]), "%H:%M")
    return when.strftime(pattern.replace("{ampm}", "AM" if when.hour < 12 else "PM"))


def site_day(value, *, empty: str = DASH) -> str:
    """A calendar day as it was typed (from, until): no time zone moves it to its neighbour."""
    try:
        day = datetime.strptime(str(value or "")[:10], "%Y-%m-%d")
    except ValueError:
        return empty
    policy = _policy()
    text = format_when(day, {**policy, "time_format": "HH:mm"}, local=True)
    return text.removesuffix(" 00:00")


def money_label(amount, currency="") -> str:
    try:
        number = float(amount or 0)
    except (TypeError, ValueError):
        number = 0
    text = f"{number:,.0f}" if number == int(number) else f"{number:,.2f}"
    return f"{str(currency or '').strip()} {text}".strip()
