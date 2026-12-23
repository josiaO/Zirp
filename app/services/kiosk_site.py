"""What every kiosk says, sounds like and looks like, set once on the PC.

Settings -> Kiosks uploads a site's own voice recordings and alert sounds and
sets shared options. Each Android kiosk sees ``site_version`` in its heartbeat
answer, notices when it changed, and collects the new files by itself.

What wins on a kiosk: its own recording (made in its setup), then the file
uploaded here, then the built-in voice or sound. An option left at ``None``
here leaves that choice to each kiosk's own setup.

Files live under the data folder (``kiosk-media/<en|sw|sounds>/<name>.<ext>``),
options in ``site_settings``. Nothing here touches money or barriers.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import KioskDevice, SiteSetting

KEY = "kiosk_site"
MAX_BYTES = 3_000_000
EXTENSIONS = ("mp3", "m4a", "aac", "ogg", "wav", "3gp", "amr")     # what the kiosk plays (MediaFiles.kt)
MEDIA_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
               ".wav": "audio/wav", ".3gp": "audio/3gpp", ".amr": "audio/amr"}

# The sentences, as the kiosk speaks them (Prompt in VoiceGuide.kt, strings
# voice_*). "…" is an amount. tests/test_kiosk_site.py keeps the two in step.
PROMPTS: tuple[tuple[str, str, str, str], ...] = (
    ("welcome", "Welcome (a driver touches the start screen)",
     "Welcome. Please scan the QR code on your ticket, or type your number plate.",
     "Karibu. Tafadhali skani QR kwenye tiketi yako, au andika namba ya gari lako."),
    ("found", "Ticket found, amount to pay",
     "… to pay. Please check that the photo shows your car, then press Pay with cash.",
     "Unadaiwa …. Tafadhali hakikisha picha ni ya gari lako, kisha bonyeza Lipa kwa pesa taslimu."),
    ("found_pay_elsewhere", "Ticket found, pay elsewhere (check-only kiosk)",
     "… to pay. Please pay at the attendant.",
     "Unadaiwa …. Tafadhali lipa kwa mhudumu."),
    ("nothing_to_pay", "Nothing to pay",
     "There is nothing to pay. You can drive to the exit.",
     "Hakuna cha kulipa. Unaweza kuelekea njia ya kutoka."),
    ("not_found", "Ticket not found",
     "Sorry, this ticket was not found. Please check it and try again.",
     "Samahani, tiketi hii haijapatikana. Tafadhali iangalie na ujaribu tena."),
    ("insert_notes", "Insert your notes",
     "Please insert your notes. … to pay.",
     "Tafadhali weka noti zako. Unadaiwa …."),
    ("note_accepted", "Note accepted, amount left",
     "… received. … left.",
     "Tumepokea …. Zimebaki …."),
    ("note_returned", "Note returned",
     "The note was returned. Please try it again.",
     "Noti imerudishwa. Tafadhali ijaribu tena."),
    ("paid", "Paid, take your receipt",
     "Payment complete. Thank you. Please take your receipt.",
     "Malipo yamekamilika. Asante. Tafadhali chukua risiti yako."),
    ("change", "Collect your change",
     "Payment complete. Please collect your change, …, from the attendant, and take your receipt.",
     "Malipo yamekamilika. Tafadhali chukua chenji yako, …, kwa mhudumu, na uchukue risiti yako."),
    ("part_paid", "Part paid",
     "Part paid. … is still due.",
     "Umelipa sehemu. Bado unadaiwa …."),
    ("no_cash_taken", "Cancelled, nothing charged",
     "Cancelled. Nothing was charged.",
     "Imeghairiwa. Hakuna kilichotozwa."),
    ("call_attendant", "Please call the attendant",
     "Please call the attendant. Press the Help button.",
     "Tafadhali mwite mhudumu. Bonyeza kitufe cha Msaada."),
    ("server_down", "The parking system is not answering",
     "The parking system is not answering. Please try again, or press Help.",
     "Mfumo wa maegesho haujibu. Tafadhali jaribu tena, au bonyeza Msaada."),
    ("help_offer", "Help screen opened",
     "Do you need help? Press Call the attendant, or record a message.",
     "Unahitaji msaada? Bonyeza Mwite mhudumu, au rekodi ujumbe."),
    ("help_record", "Speak after the tone",
     "Speak after the tone. Press Send when you finish.",
     "Ongea baada ya mlio. Bonyeza Tuma ukimaliza."),
    ("help_sent", "Help request sent",
     "Your request was sent. The attendant will come to help you.",
     "Ombi lako limetumwa. Mhudumu atakuja kukusaidia."),
    ("help_coming", "The attendant is coming",
     "The attendant is coming. Please wait.",
     "Mhudumu anakuja. Tafadhali subiri."),
)
SOUNDS: tuple[tuple[str, str], ...] = (
    ("tap", "Button press"),
    ("attention", "Ticket found"),
    ("note", "Note accepted"),
    ("success", "Paid"),
    ("error", "Problem"),
    ("help", "Help sent"),
)
FOLDERS: dict[str, frozenset[str]] = {
    "en": frozenset(row[0] for row in PROMPTS),
    "sw": frozenset(row[0] for row in PROMPTS),
    "sounds": frozenset(row[0] for row in SOUNDS),
}

# name -> (kind, limits, label). None = each kiosk's own setup decides.
OPTIONS: dict[str, tuple[str, Any, str]] = {
    "look": ("choice", ("cyber", "light"), "Look"),
    "welcome_text": ("text", 200, "Start screen text"),
    "pay_elsewhere_text": ("text", 200, "Where drivers pay (fee-check kiosks)"),
    "receipt_header": ("lines", 400, "Text above every receipt"),
    "receipt_footer": ("lines", 400, "Text below every receipt"),
    "voice_enabled": ("bool", None, "Talk to drivers"),
    "sounds_enabled": ("bool", None, "Alert sounds"),
    "volume": ("int", (0, 100), "Volume (%)"),
    "speech_rate": ("int", (50, 200), "Speaking speed of the device voice (%)"),
    "help_enabled": ("bool", None, "Help button"),
    "show_photos": ("bool", None, "Show the entry photo"),
    "allow_plate_entry": ("bool", None, "Drivers may type their number plate"),
}

_hashes: dict[str, tuple[int, int, str]] = {}


def media_dir() -> Path:
    from app.config import settings

    path = Path(settings.data_dir) / "kiosk-media"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _checked(folder: str, name: str) -> Path:
    """The folder for one sound; only names the kiosk knows, so no path can be made up."""
    if name not in FOLDERS.get(folder, ()):
        raise HTTPException(404, "There is no such kiosk sentence or sound.")
    return media_dir() / folder


def find(folder: str, name: str) -> Path | None:
    where = _checked(folder, name)
    return next((p for p in (where / f"{name}.{ext}" for ext in EXTENSIONS) if p.is_file()), None)


def extension_of(raw: bytes) -> str:
    """The real format, whatever the file was called."""
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    if raw[:4] == b"OggS":
        return "ogg"
    if raw[4:8] == b"ftyp":
        return "3gp" if raw[8:10] == b"3g" else "m4a"
    if raw[:5] == b"#!AMR":
        return "amr"
    if raw[:3] == b"ID3":
        return "mp3"
    if len(raw) > 1 and raw[0] == 0xFF and raw[1] & 0xF6 == 0xF0:
        return "aac"
    if len(raw) > 1 and raw[0] == 0xFF and raw[1] & 0xE0 == 0xE0:
        return "mp3"
    raise HTTPException(422, "This is not a sound file the kiosks can play. Use MP3, M4A, OGG or WAV.")


def save_file(folder: str, name: str, raw: bytes) -> Path:
    where = _checked(folder, name)
    if not raw:
        raise HTTPException(422, "The file is empty.")
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "The file is too large (3 MB at most).")
    target = where / f"{name}.{extension_of(raw)}"
    where.mkdir(parents=True, exist_ok=True)
    part = where / f"{name}.part"
    part.write_bytes(raw)
    os.replace(part, target)                      # a kiosk never collects half a file
    for ext in EXTENSIONS:
        other = where / f"{name}.{ext}"
        if other != target:
            other.unlink(missing_ok=True)
    return target


def delete_file(folder: str, name: str) -> bool:
    where, found = _checked(folder, name), False
    for ext in EXTENSIONS:
        path = where / f"{name}.{ext}"
        if path.is_file():
            path.unlink()
            found = True
    return found


def _sha256(path: Path) -> str:
    stat = path.stat()
    known = _hashes.get(str(path))
    if known and known[:2] == (stat.st_mtime_ns, stat.st_size):
        return known[2]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _hashes[str(path)] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def files() -> list[dict[str, Any]]:
    out = []
    for folder, names in FOLDERS.items():
        for name in sorted(names):
            path = find(folder, name)
            if path is not None:
                out.append({"name": f"{folder}/{path.name}", "sha256": _sha256(path), "size": path.stat().st_size,
                            "url": f"/kiosk/v1/site/media/{folder}/{name}"})
    return out


# ---------------------------------------------------------------- options --
def clean_option(name: str, value: Any) -> Any:
    if name not in OPTIONS:
        raise ValueError(f"{name} is not a kiosk option.")
    kind, limit, label = OPTIONS[name]
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label}: choose on or off.")
        return value
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int) or not limit[0] <= value <= limit[1]:
            raise ValueError(f"{label}: must be between {limit[0]} and {limit[1]}.")
        return value
    if kind == "choice":
        if value not in limit:
            raise ValueError(f"{label}: choose one of {', '.join(limit)}.")
        return value
    lines = [" ".join(line.split()) for line in str(value).splitlines()]
    text = ("\n" if kind == "lines" else " ").join(line for line in lines if line)
    if len(text) > limit:
        raise ValueError(f"{label}: {limit} characters at most.")
    return text


def options(db: Session) -> dict[str, Any]:
    row = db.get(SiteSetting, KEY)
    saved = row.value if row is not None and isinstance(row.value, dict) else {}
    result: dict[str, Any] = {}
    for name in OPTIONS:
        try:
            result[name] = clean_option(name, saved.get(name))
        except ValueError:
            result[name] = None
    return result


def save_options(db: Session, changes: dict[str, Any]) -> list[str]:
    before = options(db)
    after = {**before, **{name: clean_option(name, value) for name, value in changes.items()}}
    changed = [name for name in after if after[name] != before[name]]
    if changed:
        body = {name: value for name, value in after.items() if value is not None}
        row = db.get(SiteSetting, KEY)
        if row is None:
            db.add(SiteSetting(key=KEY, value=body))
        else:
            row.value = body
        db.commit()
    return changed


# ------------------------------------------------------------------ views --
def _version(found: list[dict[str, Any]], chosen: dict[str, Any]) -> str:
    text = json.dumps([[f["name"], f["sha256"]] for f in found] + [chosen], sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def version(db: Session) -> str:
    return _version(files(), options(db))


def for_kiosk(db: Session) -> dict[str, Any]:
    found, chosen = files(), options(db)
    return {"version": _version(found, chosen), "options": chosen, "files": found}


def for_desk(db: Session) -> dict[str, Any]:
    from sqlalchemy import select

    site = for_kiosk(db)
    have = {item["name"].rsplit(".", 1)[0]: item for item in site["files"]}

    def status(folder: str, name: str) -> dict[str, Any] | None:
        item = have.get(f"{folder}/{name}")
        return None if item is None else {"file": item["name"], "size": item["size"]}

    kiosks = []
    for device in db.scalars(select(KioskDevice).where(KioskDevice.status == "ACTIVE").order_by(KioskDevice.name)):
        health = device.health if isinstance(device.health, dict) else {}
        if "site_version" in health or "note_reader" in health:         # Android kiosks; Windows ones have no voice
            kiosks.append({"name": device.name, "current": health.get("site_version") == site["version"],
                           "supported": "site_version" in health})
    return {
        "version": site["version"], "options": site["options"],
        "prompts": [{"name": key, "label": label, "en": en, "sw": sw, "files": {"en": status("en", key), "sw": status("sw", key)}}
                    for key, label, en, sw in PROMPTS],
        "sounds": [{"name": key, "label": label, "file": status("sounds", key)} for key, label in SOUNDS],
        "kiosks": kiosks,
    }
