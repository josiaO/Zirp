"""How the printed entry ticket looks: Settings → Tickets.

Stored in ``site_settings`` under ``ticket``, so an operator changes the
ticket from the desktop app without editing ``zirp.env``. Anything not set
falls back to the install defaults (``SMARTPARK_TICKET_LANGUAGE`` and an 80 mm
roll), so existing sites print exactly as before until someone changes it.

The site name on the ticket is the one in Settings → Site.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import SiteSetting

KEY = "ticket"
PAPER_WIDTHS = (58, 80)
# Characters per line in font A: what fits on each roll.
COLUMNS = {58: 32, 80: 48}
LANGUAGES = ("en", "sw", "both")
SIZES = ("small", "large")
MAX_CUSTOM_LINES = 3
MAX_LINE_CHARS = 48
# From the print head to the blade: 12 to 20 mm on most ticket printers, more on those built into a gate post.
CUT_FEED_MM = (5, 80)
TOGGLES = ("show_rate", "show_gate", "show_reference", "show_exit_note")


def _defaults() -> dict[str, Any]:
    language = str(getattr(settings, "ticket_language", "") or "both").lower()
    return {
        "paper_width_mm": 80,
        "ticket_size": "small",
        "language": language if language in LANGUAGES else "both",
        # Under the site name: address, phone, TIN… one entry per printed line.
        "header_lines": [],
        # Above the cut: "Thank you", opening hours, lost-ticket rule…
        "footer_lines": [],
        "help_phone": "",
        "show_rate": True,
        "show_gate": True,
        "show_reference": True,
        "show_exit_note": True,
        # Paper pushed out before the cut, so the last words are not left for the next ticket.
        "cut_feed_mm": 30,
    }


def _clean_lines(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be a list of lines.")
    lines = [" ".join(str(item or "").split()) for item in value]
    lines = [line for line in lines if line]
    if len(lines) > MAX_CUSTOM_LINES:
        raise ValueError(f"{field}: at most {MAX_CUSTOM_LINES} lines.")
    for line in lines:
        if len(line) > MAX_LINE_CHARS:
            raise ValueError(f"{field}: keep each line to {MAX_LINE_CHARS} characters (\"{line[:20]}…\").")
    return lines


def validate(payload: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge *payload* into *current* (or the defaults) and check every field. Raises ValueError."""
    merged = dict(current or _defaults())
    unknown = sorted(set(payload) - set(_defaults()))
    if unknown:
        raise ValueError(f"Unknown ticket setting(s): {', '.join(unknown)}.")
    if "paper_width_mm" in payload:
        try:
            width = int(payload["paper_width_mm"])
        except (TypeError, ValueError):
            width = 0
        if width not in PAPER_WIDTHS:
            raise ValueError("paper_width_mm must be 58 or 80.")
        merged["paper_width_mm"] = width
    if "ticket_size" in payload:
        if payload["ticket_size"] not in SIZES:
            raise ValueError("ticket_size must be small or large.")
        merged["ticket_size"] = payload["ticket_size"]
    if "language" in payload:
        language = str(payload["language"] or "").strip().lower()
        if language not in LANGUAGES:
            raise ValueError("language must be en, sw or both.")
        merged["language"] = language
    for field in ("header_lines", "footer_lines"):
        if field in payload:
            merged[field] = _clean_lines(payload[field], field)
    if "help_phone" in payload:
        phone = " ".join(str(payload["help_phone"] or "").split())
        if len(phone) > 24 or any(ch not in "0123456789+ -()" for ch in phone):
            raise ValueError("help_phone: digits, spaces, + - ( ) only, up to 24 characters.")
        merged["help_phone"] = phone
    if "cut_feed_mm" in payload:
        try:
            feed = int(payload["cut_feed_mm"])
        except (TypeError, ValueError):
            feed = 0
        if not CUT_FEED_MM[0] <= feed <= CUT_FEED_MM[1]:
            raise ValueError(f"cut_feed_mm must be from {CUT_FEED_MM[0]} to {CUT_FEED_MM[1]}.")
        merged["cut_feed_mm"] = feed
    for field in TOGGLES:
        if field in payload:
            if not isinstance(payload[field], bool):
                raise ValueError(f"{field} must be true or false.")
            merged[field] = payload[field]
    return merged


def ticket_settings(db: Session | None) -> dict[str, Any]:
    """Current ticket settings; unreadable stored values fall back to the defaults."""
    stored = {}
    if db is not None:
        row = db.get(SiteSetting, KEY)
        if row is not None and isinstance(row.value, dict):
            stored = {k: v for k, v in row.value.items() if k in _defaults()}
    try:
        return validate(stored)
    except ValueError:
        return _defaults()


def save_ticket_settings(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    saved = validate(payload, ticket_settings(db))
    row = db.get(SiteSetting, KEY)
    if row is None:
        db.add(SiteSetting(key=KEY, value=saved))
    else:
        row.value = saved
    db.commit()
    return saved


def apply_to_document(document, db: Session | None, cfg: dict[str, Any] | None = None):
    """Put Settings → Tickets (or a draft *cfg*) onto a ReceiptDocument: site name, paper, custom lines."""
    cfg = cfg or ticket_settings(db)
    document.site_name = ticket_site_name(db)
    document.paper_width_mm = cfg["paper_width_mm"]
    document.header_lines = list(cfg["header_lines"])
    document.footer_lines = list(cfg["footer_lines"])
    document.help_phone = cfg["help_phone"]
    document.cut_feed_mm = cfg["cut_feed_mm"]
    document.ticket_size = cfg["ticket_size"]
    for field in TOGGLES:
        setattr(document, field, cfg[field])
    return document


def ticket_site_name(db: Session | None) -> str:
    """Settings → Site name; the install's name when the site has none of its own."""
    from app.domain.site import DEFAULT_SITE_POLICY
    from app.services.site_policy import site_policy

    name = str(site_policy(db).get("name") or "").strip() if db is not None else ""
    if name and name != DEFAULT_SITE_POLICY["name"]:
        return name
    return str(settings.site_name or settings.app_name or name or "Parking").strip()


def sample_document(db: Session | None, overrides: dict[str, Any] | None = None):
    """A made-up ticket with the current (or draft *overrides*) settings, for the preview.

    Nothing about a real visit appears on it: a sample plate, now as the entry
    time, and a placeholder QR that opens nothing.
    """
    from datetime import datetime, timezone

    from app.domain.receipt_engine import render_entry_receipt
    from app.infrastructure.hardware.printers import ReceiptDocument, qr_png_bytes
    from app.services.site_policy import format_when, site_policy

    cfg = validate(overrides or {}, ticket_settings(db))
    when = format_when(datetime.now(timezone.utc), site_policy(db) if db is not None else None, zone=True)
    content = render_entry_receipt(
        site_name=ticket_site_name(db),
        plate="T123ABC",
        entry_time=when,
        entry_lane="Entry 1",
        human_reference="8Q7K-4M2P",
        qr_payload="SAMPLE-TICKET",
        tariff_rules={"free_day_seconds": 2700, "day_block_fee": 1000, "day_block_seconds": 3600, "currency": "TZS"},
        language=cfg["language"],
    )
    document = ReceiptDocument(
        site_name=content.site_name, plate=content.plate, entry_time=content.entry_time,
        entry_gate=content.entry_lane, public_reference=content.human_reference, public_url="",
        payment_instructions=content.free_period, body_text=content.body_text,
        qr_payload=content.qr_payload, qr_png=qr_png_bytes(content.qr_payload),
        lines=content.lines, rate=content.rate, language=content.language,
    )
    return apply_to_document(document, db, cfg)
