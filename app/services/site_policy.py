"""Site locale, timezone, currency, and plate policy. Stored in site_settings."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.config import settings
from app.domain.site import (
    DATE_FORMATS, DEFAULT_SITE_POLICY, PLATE_NORMALIZATION_POLICIES, PLATE_VALIDATION_POLICIES, SUPPORTED_LANGUAGES, TIME_FORMATS,
)
from app.models import Site, SiteSetting


def validate_timezone(value: str | None) -> str:
    """Return a canonical IANA timezone or raise a useful configuration error."""
    name = str(value or "").strip()
    if not name:
        return "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"Invalid timezone '{name}'. Use an IANA name such as Africa/Dar_es_Salaam or UTC."
        )
    return name


def _bundled_defaults() -> dict[str, Any]:
    """Install defaults. This site may still ship TZS; the product does not require it."""
    body = dict(DEFAULT_SITE_POLICY)
    body["name"] = settings.site_name
    currency = str(getattr(settings, "fee_currency", "") or "").strip().upper()
    if currency:
        body["currency"] = currency
        body["currency_precision"] = 0 if currency in {"TZS", "KES", "UGX", "RWF"} else 2
    tz = str(getattr(settings, "site_timezone", "") or "").strip()
    if tz:
        body["timezone"] = tz
    locale = str(getattr(settings, "site_locale", "") or "").strip()
    if locale:
        body["locale"] = locale
        body["language"] = locale.split("-", 1)[0].lower()
    language = str(getattr(settings, "site_language", "") or "").strip().lower()
    if language:
        body["language"] = language
    plate_n = str(getattr(settings, "plate_normalization", "") or "").strip().upper()
    if plate_n in PLATE_NORMALIZATION_POLICIES:
        body["plate_normalization"] = plate_n
    plate_v = str(getattr(settings, "plate_validation", "") or "").strip().upper()
    if plate_v in PLATE_VALIDATION_POLICIES:
        body["plate_validation"] = plate_v
    return body


def site_policy(db: Session | None = None) -> dict[str, Any]:
    merged = _bundled_defaults()
    if db is None:
        return merged
    cached = db.info.get("smartpark.site_policy") if hasattr(db, "info") else None
    if isinstance(cached, dict):
        return dict(cached)
    row = db.get(SiteSetting, "site")
    if row and isinstance(row.value, dict):
        for key, value in row.value.items():
            if key in DEFAULT_SITE_POLICY and value not in (None, ""):
                merged[key] = value
        if not row.value.get("formats_chosen"):
            merged.update({key: DEFAULT_SITE_POLICY[key] for key in ("date_format", "time_format")})
    lang = str(merged.get("language") or "en").split("-", 1)[0].lower()
    merged["language"] = lang if lang in SUPPORTED_LANGUAGES else "en"
    merged["currency"] = str(merged.get("currency") or "USD").upper()[:8]
    if hasattr(db, "info"):
        db.info["smartpark.site_policy"] = dict(merged)
    return merged


def validate_public_base_url(value: Any) -> str:
    """Return a clean base URL for receipt QR codes and alert links, or raise ValueError.

    Empty is allowed (falls back to SMARTPARK_PUBLIC_BASE_URL / the API host).
    A digits-only path such as ``http://192.168.10.240/8760`` is almost always a
    mistyped port, and it silently breaks every printed receipt QR, so it is
    rejected with the likely correction.
    """
    from urllib.parse import urlsplit

    text = str(value or "").strip().rstrip("/")
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"Public base URL must start with http:// or https:// and name a host (got {text!r})")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Public base URL must not contain a user name, password, query or fragment")
    try:
        parts.port
    except ValueError as exc:
        raise ValueError(f"Public base URL has an invalid port: {text!r}") from exc
    segment = parts.path.strip("/")
    if segment.isdigit():
        suggestion = f"{parts.scheme}://{parts.hostname}:{segment}"
        raise ValueError(f"Public base URL {text!r} looks like a mistyped port; did you mean {suggestion!r}?")
    return text


def save_site_policy(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    if "public_base_url" in payload:
        payload = {**payload, "public_base_url": validate_public_base_url(payload.get("public_base_url"))}
    current = site_policy(db)
    currency_before = current["currency"]
    for name, allowed in (("date_format", DATE_FORMATS), ("time_format", TIME_FORMATS)):
        if payload.get(name) is not None:
            if payload[name] not in allowed:
                raise ValueError(f"Choose one of these for the {name.replace('_', ' ')}: {', '.join(allowed)}")
            current["formats_chosen"] = True
    for key in DEFAULT_SITE_POLICY:
        if key in payload and payload[key] not in (None,):
            current[key] = payload[key]
    if current.get("language"):
        lang = str(current["language"]).split("-", 1)[0].lower()
        current["language"] = lang if lang in SUPPORTED_LANGUAGES else "en"
    if current.get("plate_normalization"):
        value = str(current["plate_normalization"]).upper()
        current["plate_normalization"] = value if value in PLATE_NORMALIZATION_POLICIES else "ALNUM_UPPER"
    if current.get("plate_validation"):
        value = str(current["plate_validation"]).upper()
        current["plate_validation"] = value if value in PLATE_VALIDATION_POLICIES else "NONE"
    current["timezone"] = validate_timezone(current.get("timezone"))
    if "public_base_url" in current:
        current["public_base_url"] = str(current.get("public_base_url") or "").strip().rstrip("/")
    if not str(current.get("public_base_url") or "").strip():
        env_base = str(getattr(settings, "public_base_url", "") or "").strip().rstrip("/")
        if env_base:
            current["public_base_url"] = env_base
    current["currency"] = str(current.get("currency") or "USD").upper()[:8]
    if current["currency"] != currency_before:
        # One currency for the whole site: the tariff follows it.
        from app.services.fee_engine import set_currency

        set_currency(db, current["currency"])
    row = db.get(SiteSetting, "site")
    if row is None:
        db.add(SiteSetting(key="site", value=current))
    else:
        row.value = current
    # Keep the normalized site row in sync with the settings document. Older
    # installs read locale from both places; writing both makes the CRUD path
    # deterministic without requiring a destructive migration.
    site = db.get(Site, int(current.get("site_id") or 1))
    if site is not None:
        site.timezone = current["timezone"]
        site.locale = str(current.get("locale") or site.locale or "en")
        site.currency = str(current.get("currency") or site.currency or "USD")
    db.commit()
    if hasattr(db, "info"):
        db.info.pop("smartpark.site_policy", None)
    return site_policy(db)


def site_clock(db: Session | None = None) -> dict[str, str]:
    """Expose the authoritative clock without persisting a moving value.

    Database timestamps remain UTC. The application clock is the Site Server's
    OS clock (Windows on production nodes), and the configured site timezone is
    used only for operator/customer presentation.
    """
    policy = site_policy(db)
    now = datetime.now(timezone.utc)
    return {
        "source": "site_server_os_utc",
        "server_time_utc": now.isoformat(),
        "site_time": as_site_local(now, policy).isoformat(),
        "timezone": str(policy.get("timezone") or "UTC"),
    }


def site_zoneinfo(policy: dict[str, Any] | None = None) -> ZoneInfo:
    name = str((policy or {}).get("timezone") or "UTC")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, Exception):
        return ZoneInfo("UTC")


def as_site_local(when: datetime, policy: dict[str, Any] | None = None) -> datetime:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(site_zoneinfo(policy))


def as_site_utc(when: datetime, policy: dict[str, Any] | None = None) -> datetime:
    """Interpret a naive user-entered value as site-local and return UTC."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=site_zoneinfo(policy))
    return when.astimezone(timezone.utc)


# What Settings -> Site offers, as strftime codes. Month names are spelled here
# because the operating system's language would change them.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def format_when(when: datetime, policy: dict[str, Any] | None = None, *, zone: bool = False, local: bool = False) -> str:
    """A moment in site time, written the way Settings -> Site says.

    ``local``: *when* already is site time. ``zone`` adds its short name (EAT).
    """
    cfg = policy or DEFAULT_SITE_POLICY
    if not local:
        when = as_site_local(when, cfg)
    pattern = " ".join((DATE_FORMATS.get(str(cfg.get("date_format")), DATE_FORMATS["DD MMM YYYY"]),
                        TIME_FORMATS.get(str(cfg.get("time_format")), TIME_FORMATS["HH:mm"])))
    pattern = pattern.replace("{mon}", _MONTHS[when.month - 1]).replace("{ampm}", "AM" if when.hour < 12 else "PM")
    return when.strftime(pattern + (" %Z" if zone else ""))


def format_money(amount, policy: dict[str, Any] | None = None) -> str:
    cfg = policy or DEFAULT_SITE_POLICY
    currency = str(cfg.get("currency") or "USD")
    precision = int(cfg.get("currency_precision") or 0)
    try:
        value = float(amount or 0)
    except (TypeError, ValueError):
        value = 0.0
    if precision <= 0:
        return f"{currency} {int(round(value)):,}"
    return f"{currency} {value:,.{precision}f}"
