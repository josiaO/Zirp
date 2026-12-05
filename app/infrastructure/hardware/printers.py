"""Printer adapters. Store a slip always; send ESC/POS to USB or LAN thermal, or file-only."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from app.config import settings


@dataclass
class ReceiptDocument:
    site_name: str
    plate: str
    entry_time: str
    entry_gate: str
    public_reference: str
    public_url: str
    payment_instructions: str
    body_text: str
    qr_payload: str
    qr_png: bytes = b""
    lines: list[str] = field(default_factory=list)
    rate: str = ""                     # short tariff, e.g. "45m free · TZS 1,000/hr"
    language: str = "en"               # "en", "sw" or "both"
    # Settings → Tickets (app/services/ticket_settings.py). Defaults print the classic 80 mm ticket.
    paper_width_mm: int = 80
    header_lines: list[str] = field(default_factory=list)
    footer_lines: list[str] = field(default_factory=list)
    help_phone: str = ""
    show_rate: bool = True
    show_gate: bool = True
    show_reference: bool = True
    show_exit_note: bool = True

    @property
    def columns(self) -> int:
        """Characters per line in font A: 32 on a 58 mm roll, 48 on 80 mm."""
        return 32 if int(self.paper_width_mm or 80) == 58 else 48


@dataclass
class PrintResult:
    ok: bool
    adapter_id: str
    status: str
    message: str
    simulated: bool = True
    path: str = ""


@runtime_checkable
class PrinterAdapter(Protocol):
    id: str

    async def health(self) -> dict[str, Any]: ...

    async def print_receipt(self, document: ReceiptDocument) -> PrintResult: ...


def _token_from_document(document: ReceiptDocument) -> str:
    """Public session token encoded in the QR — not the short operator reference."""
    text = (document.qr_payload or document.public_url or "").strip()
    for marker in ("/s/", "/p/"):
        if marker in text:
            return text.rsplit(marker, 1)[-1].split("?")[0].strip("/")
    return ""


def _qr_data_uri(png: bytes) -> str:
    if not png.startswith(b"\x89PNG"):
        return ""
    import base64
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def receipt_html(document: ReceiptDocument) -> str:
    """The ticket as a web page, laid out line for line like the thermal print.

    Used for the stored slip (``/media/receipts/<token>.html``) and the
    Settings → Tickets preview, so what an operator sees is what prints.
    """
    import html as _html

    png = document.qr_png if document.qr_png.startswith(b"\x89PNG") else qr_png_bytes(
        document.qr_payload or document.public_url or ""
    )
    uri = _qr_data_uri(png)
    if not uri:
        token = _token_from_document(document)
        uri = f"/p/{token}/qr.png" if token else ""
    rows = []
    for line in ticket_layout(document):
        if line.kind == "rule":
            rows.append('<div class="rule"></div>')
        elif line.kind == "dashes":
            rows.append('<div class="dashes"></div>')
        elif line.kind == "feed":
            rows.append('<div class="feed"></div>')
        elif line.kind == "qr":
            rows.append(f'<div class="qr"><img src="{_html.escape(uri, quote=True)}" alt="QR"></div>' if uri else "")
        elif line.kind == "row":
            rows.append(f'<div class="row"><span>{_html.escape(line.text.upper())}</span>'
                        f'<span>{_html.escape(line.value)}</span></div>')
        else:
            classes = " ".join(c for c in (line.align, line.size, "bold" if line.bold else "") if c)
            rows.append(f'<div class="{classes}">{_html.escape(line.text) or "&nbsp;"}</div>')
    cols = document.columns
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>{_html.escape(document.plate or 'Ticket')} - {_html.escape(document.site_name or '')}</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<style>"
        "body{margin:0;padding:24px 12px;background:#e9edf2;font:15px/1.35 ui-monospace,Consolas,'DejaVu Sans Mono',monospace;color:#111}"
        f".paper{{width:{cols}ch;max-width:100%;margin:0 auto;background:#fff;padding:18px 14px 26px;"
        "box-shadow:0 2px 10px rgba(0,0,0,.15);border-radius:2px;"
        "-webkit-mask:linear-gradient(#000 0 0) top/100% calc(100% - 8px) no-repeat,"
        "conic-gradient(from 135deg at bottom,#0000,#000 1deg 89deg,#0000 90deg) bottom/12px 8px repeat-x}"
        ".paper div{white-space:pre-wrap;word-break:break-word;min-height:1.35em}"
        ".center{text-align:center}.bold{font-weight:700}"
        ".wide{font-size:1.5em;letter-spacing:.06em}"
        ".big{font-size:2.1em;letter-spacing:.08em;line-height:1.2}"
        ".rule{border-top:2px solid #111;margin:6px 0;min-height:0!important}"
        ".dashes{border-top:2px dashed #888;margin:8px 0;min-height:0!important}"
        ".feed{min-height:.6em!important}"
        ".row{display:flex;justify-content:space-between;gap:1ch}.row span:last-child{text-align:right}"
        ".qr{text-align:center;margin:10px 0}.qr img{width:min(190px,70%);image-rendering:pixelated}"
        "@media print{body{background:#fff;padding:0}.paper{box-shadow:none;-webkit-mask:none}}"
        "</style></head><body>"
        f"<div class='paper' aria-label='Parking ticket'>{''.join(rows)}</div>"
        "</body></html>"
    )


def store_slip_files(document: ReceiptDocument) -> str:
    folder = settings.media_dir / "receipts"
    folder.mkdir(parents=True, exist_ok=True)
    token = _token_from_document(document)
    stem = token or document.public_reference or document.plate or "receipt"
    stem = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in stem)[:80] or "receipt"
    path = folder / f"{stem}.txt"
    path.write_text(document.body_text, encoding="utf-8")
    png = document.qr_png if document.qr_png.startswith(b"\x89PNG") else qr_png_bytes(
        document.qr_payload or document.public_url or ""
    )
    if png.startswith(b"\x89PNG"):
        (folder / f"{stem}.png").write_bytes(png)
        document.qr_png = png
    html_path = folder / f"{stem}.html"
    html_path.write_text(receipt_html(document), encoding="utf-8")
    return str(html_path)


def qr_png_bytes(payload: str) -> bytes:
    """PNG bitmap for a QR code. Used for slip storage and thermal raster printing."""
    payload = (payload or "").strip()
    if not payload:
        return b""
    try:
        import qrcode
    except Exception:
        return b""
    try:
        qr = qrcode.QRCode(
            version=None,
            box_size=6,
            border=2,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        if hasattr(image, "get_image"):
            image = image.get_image()
        if hasattr(image, "convert"):
            image = image.convert("RGB")
        buf = BytesIO()
        image.save(buf, format="PNG")
        png = buf.getvalue()
        return png if png.startswith(b"\x89PNG") else b""
    except Exception:
        return b""


def _prepare_qr_bitmap(png_bytes: bytes, *, max_width: int | None = None):
    """1-bit QR bitmap prepared for ESC/POS raster/column commands."""
    from PIL import Image, ImageOps

    img_original = Image.open(BytesIO(png_bytes)).convert("RGBA")
    base = Image.new("RGB", img_original.size, (255, 255, 255))
    base.paste(img_original, mask=img_original.split()[3])
    im = base.convert("L")
    width_dots = max(128, min(576, int(max_width or settings.printer_width_dots or 384)))
    w, h = im.size
    if w > width_dots:
        ratio = width_dots / float(w)
        im = im.resize((width_dots, max(1, int(h * ratio))), Image.Resampling.LANCZOS)
    im = ImageOps.invert(im)
    return im.convert("1")


def _document_qr_png(document: ReceiptDocument) -> bytes:
    if document.qr_png.startswith(b"\x89PNG"):
        return document.qr_png
    payload = (document.qr_payload or document.public_url or "").strip()
    return qr_png_bytes(payload)


def escpos_qr_native(data: str, *, module_size: int = 5, error_level: int = 49) -> bytes:
    """Epson-style ESC/POS QR (model 2). Works on most 58/80 mm thermal printers."""
    payload = (data or "").encode("utf-8", "replace")
    if not payload:
        return b""
    size = max(1, min(16, int(module_size)))
    ec = error_level if error_level in {48, 49, 50, 51} else 49
    parts = [
        b"\x1d(\x6b\x04\x00\x31A2\x00",  # model 2
        bytes([0x1D, 0x28, 0x6B, 0x03, 0x00, 0x31, 0x43, size]),
        bytes([0x1D, 0x28, 0x6B, 0x03, 0x00, 0x31, 0x45, ec]),
    ]
    store_len = len(payload) + 3
    parts.append(bytes([0x1D, 0x28, 0x6B, store_len % 256, store_len // 256, 0x31, 0x50, 0x30]) + payload)
    parts.append(b"\x1d(\x6b\x03\x00\x31Q0")
    return b"".join(parts)


def escpos_qr_raster(png_bytes: bytes, *, max_width: int | None = None) -> bytes:
    """GS v 0 raster QR bitmap."""
    if not png_bytes.startswith(b"\x89PNG"):
        return b""
    im = _prepare_qr_bitmap(png_bytes, max_width=max_width)
    width, height = im.size
    bytes_per_row = (width + 7) // 8
    header = bytes([
        0x1D, 0x76, 0x30, 0x00,
        bytes_per_row % 256, bytes_per_row // 256,
        height % 256, height // 256,
    ])
    return header + im.tobytes()


def escpos_qr_column(png_bytes: bytes, *, max_width: int | None = None) -> bytes:
    """ESC * column-format QR bitmap — works on more 58/80 mm printers than GS v 0."""
    if not png_bytes.startswith(b"\x89PNG"):
        return b""
    from PIL import Image

    im = _prepare_qr_bitmap(png_bytes, max_width=max_width)
    width_pixels = im.size[0]
    im = im.transpose(Image.ROTATE_270).transpose(Image.FLIP_LEFT_RIGHT)
    transposed_width, height_pixels = im.size
    line_height = 8
    header = bytes([0x1B, 0x2A, 0x00, width_pixels % 256, width_pixels // 256])
    parts = [b"\x1b3\x10"]
    left = 0
    while left < transposed_width:
        box = (left, 0, left + line_height, height_pixels)
        im_slice = im.transform((line_height, height_pixels), Image.EXTENT, box)
        parts.append(header + im_slice.tobytes() + b"\n")
        left += line_height
    parts.append(b"\x1b2")
    return b"".join(parts)


def escpos_qr_block(document: ReceiptDocument, *, caption: bytes = b"Scan QR", max_width: int | None = None) -> bytes:
    """Printable QR block for thermal ESC/POS printers."""
    payload = (document.qr_payload or document.public_url or "").strip()
    png = _document_qr_png(document)
    if not payload and not png:
        return b""
    mode = (settings.printer_qr_mode or "auto").strip().lower()
    block = b""
    if mode == "native":
        block = escpos_qr_native(payload) if payload else b""
    elif mode == "raster":
        block = escpos_qr_raster(png, max_width=max_width) if png else b""
    elif mode == "column":
        block = escpos_qr_column(png, max_width=max_width) if png else b""
    elif mode == "both":
        parts = []
        if payload:
            parts.append(escpos_qr_native(payload))
        if png:
            parts.append(escpos_qr_column(png, max_width=max_width) or escpos_qr_raster(png, max_width=max_width))
        block = b"".join(parts)
    else:
        # auto: column raster first (widest printer support), then GS v 0, then native QR
        if png:
            block = escpos_qr_column(png, max_width=max_width) or escpos_qr_raster(png, max_width=max_width)
        elif payload:
            block = escpos_qr_native(payload)
    if not block:
        return b""
    head = b"\n" + caption + b"\n\n" if caption else b"\n"
    return b"\x1ba\x01" + head + block + b"\n\n\x1ba\x00"


TICKET_COLUMNS = 48                    # 80 mm paper, font A (32 on 58 mm)


def _row(label: str, value: str, width: int = TICKET_COLUMNS) -> bytes:
    """``LABEL ........ value`` on one line (value wraps under it if too long)."""
    label, value = label.upper(), str(value or "-").replace("·", "-").replace("—", "-")
    gap = width - len(label) - len(value)
    text = f"{label}{' ' * gap}{value}" if gap >= 1 else f"{label}\n{value.rjust(width)}"
    return text.encode("utf-8", "replace") + b"\n"


@dataclass
class TicketLine:
    """One printed line. ``kind``: text, row (label + value), rule, dashes, qr, feed."""
    kind: str = "text"
    text: str = ""
    value: str = ""
    align: str = "left"          # left | center
    size: str = ""               # "" | wide (double width) | big (double width and height)
    bold: bool = False


def ticket_layout(document: ReceiptDocument) -> list[TicketLine]:
    """The entry ticket, line by line: what ESC/POS prints and the preview shows.

    Big plate, entry facts, the pay QR and the reference; the site's own
    header and footer lines and help phone from Settings → Tickets.
    ``document.language``: "en", "sw" or "both" (labels side by side, each
    instruction in English then Swahili).
    """
    import textwrap

    from app.domain.receipt_engine import ticket_label, ticket_phrases

    lang = document.language or "en"
    cols = document.columns
    half = cols // 2               # characters per line at double width

    def text(value: str, **style) -> list[TicketLine]:
        width = half if style.get("size") in ("wide", "big") else cols
        return [TicketLine(text=part, **style) for part in (textwrap.wrap(value, width) or [""])]

    def para(key: str, **style) -> list[TicketLine]:
        return [line for phrase in ticket_phrases(key, lang) for line in text(phrase, **style)]

    plate = " ".join(document.plate.split()) if document.plate else "-"
    out: list[TicketLine] = []
    out += text(document.site_name or "Parking", align="center", size="wide", bold=True)
    for extra in document.header_lines:
        out += text(extra, align="center")
    for title in ticket_phrases("title", lang):
        out += text(title, align="center", bold=True)
    out += text(" / ".join(ticket_phrases("keep", lang)), align="center")
    out += [TicketLine("rule")]
    out += text(_spaced_plate(plate), align="center", size="big", bold=True)
    out += [TicketLine("rule")]
    out.append(TicketLine("row", ticket_label("entry", lang), document.entry_time))
    if document.show_gate:
        out.append(TicketLine("row", ticket_label("gate", lang), document.entry_gate))
    if document.rate and document.show_rate:
        out.append(TicketLine("row", ticket_label("rate", lang), document.rate))
    out.append(TicketLine("dashes"))
    out += text(ticket_label("how", lang).upper(), align="center", bold=True)
    out += para("pay", align="center")
    if document.qr_payload or document.public_url or document.qr_png:
        out.append(TicketLine("qr"))
    if document.public_reference and document.show_reference:
        ref = ticket_label("ref", lang).upper() + " " + document.public_reference
        # Double width only when it fits on one line (a 58 mm roll fits 16 characters).
        out += text(ref, align="center", size="wide" if len(ref) <= half else "", bold=True)
    out.append(TicketLine("dashes"))
    if document.show_exit_note:
        out += para("valid", align="center")
    if document.help_phone:
        out += text(f"{ticket_label('help', lang)}: {document.help_phone}", align="center", bold=True)
    for extra in document.footer_lines:
        out += text(extra, align="center")
    return out


def escpos_bytes(document: ReceiptDocument) -> bytes:
    """ESC/POS for a 58 or 80 mm thermal printer, from :func:`ticket_layout`."""
    cols = document.columns
    sizes = {"": b"\x1d!\x00", "wide": b"\x1d!\x10", "big": b"\x1d!\x11"}
    # Thermal code pages have no "·" or "—": print plain ASCII separators.
    enc = lambda value: str(value or "").replace("·", "-").replace("—", "-").encode("utf-8", "replace")  # noqa: E731
    parts = [b"\x1b@"]
    bold = False
    for line in ticket_layout(document):
        # Bold before alignment; a double-size line sets its size after alignment and
        # resets it after its newline, so every line starts right after "ESC a n".
        if line.bold != bold:
            bold = line.bold
            parts.append(b"\x1bE\x01" if bold else b"\x1bE\x00")
        if line.kind == "qr":
            qr = escpos_qr_block(document, caption=b"", max_width=_qr_width(document))
            if qr:
                parts.append(qr)
            elif document.public_url:
                parts += [b"\x1ba\x00", b"URL: " + enc(document.public_url) + b"\n\n"]
            continue
        parts.append(b"\x1ba\x01" if line.align == "center" else b"\x1ba\x00")
        if line.kind == "rule":
            parts.append(b"=" * cols + b"\n")
        elif line.kind == "dashes":
            parts.append(b"- " * (cols // 2) + b"\n")
        elif line.kind == "feed":
            parts.append(b"\n")
        elif line.kind == "row":
            parts.append(_row(line.text, line.value, cols))
        elif line.size in ("wide", "big"):
            parts += [sizes[line.size], enc(line.text) + b"\n", sizes[""]]
        else:
            parts.append(enc(line.text) + b"\n")
    if bold:
        parts.append(b"\x1bE\x00")
    parts += [b"\n\n", b"\x1ba\x00", b"\x1dV\x00"]
    return b"".join(parts)


def _qr_width(document: ReceiptDocument) -> int | None:
    """A 58 mm head is 384 dots wide; on 80 mm keep the configured width."""
    if document.columns == 32:
        return min(384, int(settings.printer_width_dots or 384))
    return None


def _spaced_plate(plate: str) -> str:
    """T482ABC -> T 482 ABC (Tanzanian layout); anything else unchanged."""
    import re

    m = re.fullmatch(r"(T)(\d{3})([A-Z]{2,4})", plate.replace(" ", ""))
    return f"{m[1]} {m[2]} {m[3]}" if m else plate

def render_a4_png(document: ReceiptDocument) -> bytes:
    """A4 page at 150 dpi so a normal USB office printer can print it."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1240, 1754
    page = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(page)
    try:
        title_font = ImageFont.truetype("arial.ttf", 48)
        body_font = ImageFont.truetype("arial.ttf", 32)
    except Exception:
        try:
            title_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 48)
            body_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 32)
        except Exception:
            title_font = ImageFont.load_default()
            body_font = title_font
    y = 80
    draw.text((80, y), document.site_name or "SmartPark", fill=(20, 30, 50), font=title_font)
    y += 70
    draw.text((80, y), "PARKING ENTRY", fill=(31, 94, 255), font=title_font)
    y += 90
    for line in (
        f"Plate: {document.plate}",
        f"Entry: {document.entry_time}",
        f"Gate: {document.entry_gate}",
        f"Reference: {document.public_reference}",
        "",
        document.payment_instructions or "",
    ):
        draw.text((80, y), line, fill=(23, 32, 51), font=body_font)
        y += 48
    png = document.qr_png if document.qr_png.startswith(b"\x89PNG") else qr_png_bytes(
        document.qr_payload or document.public_url or ""
    )
    if png.startswith(b"\x89PNG"):
        try:
            qr = Image.open(BytesIO(png)).convert("RGB")
            qr = qr.resize((360, 360))
            page.paste(qr, (80, min(y + 20, height - 420)))
        except Exception:
            if document.public_url:
                draw.text((80, y + 20), document.public_url, fill=(23, 32, 51), font=body_font)
    buf = BytesIO()
    page.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _send_tcp(host: str, port: int, payload: bytes, timeout: float = 3.0) -> None:
    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)


def _run(cmd: list[str], timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _is_usb_port(port: str) -> bool:
    p = (port or "").upper()
    return p.startswith("USB") or "USB" in p or p.startswith("DOT4") or p.startswith("WSD")


def list_system_printers() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if os.name == "nt":
        rows.extend(_windows_printers())
    else:
        rows.extend(_cups_printers())
    seen = set()
    unique = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        unique.append(row)
    unique.sort(key=lambda r: (not r.get("is_default"), not r.get("is_usb"), str(r.get("name") or "").lower()))
    return unique


def _windows_printers() -> list[dict[str, Any]]:
    try:
        import win32print  # type: ignore
    except Exception:
        win32print = None
    rows: list[dict[str, Any]] = []
    if win32print is not None:
        try:
            default = ""
            try:
                default = win32print.GetDefaultPrinter() or ""
            except Exception:
                default = ""
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            for item in win32print.EnumPrinters(flags):
                name = item[2]
                port = ""
                try:
                    info = win32print.GetPrinter(win32print.OpenPrinter(name), 2)
                    port = str(info.get("pPortName") or "")
                except Exception:
                    port = ""
                rows.append({
                    "name": name,
                    "port": port,
                    "is_usb": _is_usb_port(port) or _is_usb_port(name),
                    "is_default": name == default,
                    "offline": False,
                })
            if rows:
                return rows
        except Exception:
            rows = []
    script = (
        "Get-CimInstance Win32_Printer | "
        "Select-Object Name,PortName,Default,WorkOffline | ConvertTo-Json -Compress"
    )
    try:
        proc = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout=8)
        text = (proc.stdout or "").strip()
        if not text:
            return rows
        data = json.loads(text)
        if isinstance(data, dict):
            data = [data]
        for item in data or []:
            name = str(item.get("Name") or "").strip()
            port = str(item.get("PortName") or "")
            if not name:
                continue
            rows.append({
                "name": name,
                "port": port,
                "is_usb": _is_usb_port(port) or _is_usb_port(name),
                "is_default": bool(item.get("Default")),
                "offline": bool(item.get("WorkOffline")),
            })
    except Exception:
        return rows
    return rows


def _cups_printers() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    default = ""
    try:
        dest = _run(["lpstat", "-d"], timeout=4)
        for part in (dest.stdout or "").split(":"):
            default = part.strip()
    except Exception:
        default = ""
    try:
        proc = _run(["lpstat", "-p"], timeout=4)
        for line in (proc.stdout or "").splitlines():
            bits = line.split()
            if len(bits) >= 2 and bits[0] == "printer":
                name = bits[1]
                rows.append({
                    "name": name,
                    "port": "usb" if "usb" in line.lower() else "",
                    "is_usb": "usb" in line.lower(),
                    "is_default": name == default,
                    "offline": "disabled" in line.lower() or "paused" in line.lower(),
                })
    except Exception:
        pass
    return rows


def send_escpos_to_system_printer(printer_name: str, payload: bytes) -> None:
    """Send raw ESC/POS bytes to a USB or shared Windows/CUPS printer."""
    name = (printer_name or "").strip()
    if not name:
        raise ValueError("printer name required")
    if not payload:
        raise ValueError("empty receipt payload")
    if os.name == "nt":
        _windows_raw_print(name, payload)
        return
    _cups_raw_print(name, payload)


def _windows_raw_print(printer_name: str, payload: bytes) -> None:
    try:
        import win32print  # type: ignore
    except Exception:
        win32print = None
    if win32print is not None:
        handle = win32print.OpenPrinter(printer_name)
        try:
            win32print.StartDocPrinter(handle, 1, ("SmartPark Receipt", None, "RAW"))
            try:
                win32print.StartPagePrinter(handle)
                try:
                    win32print.WritePrinter(handle, payload)
                finally:
                    win32print.EndPagePrinter(handle)
            finally:
                win32print.EndDocPrinter(handle)
        finally:
            win32print.ClosePrinter(handle)
        return
    import base64
    import ctypes
    from ctypes import wintypes

    encoded = base64.b64encode(payload).decode("ascii")
    quoted_name = printer_name.replace("'", "''")
    script = (
        f"$name = '{quoted_name}'; $bytes = [Convert]::FromBase64String('{encoded}'); "
        "Add-Type @'\n"
        "using System; using System.Runtime.InteropServices;\n"
        "public class RawPrinter {\n"
        " [DllImport(\"winspool.drv\", CharSet=CharSet.Unicode, SetLastError=true)]\n"
        " public static extern bool OpenPrinter(string p, out IntPtr h, IntPtr d);\n"
        " [DllImport(\"winspool.drv\", SetLastError=true)] public static extern bool ClosePrinter(IntPtr h);\n"
        " [DllImport(\"winspool.drv\", CharSet=CharSet.Unicode, SetLastError=true)]\n"
        " public static extern bool StartDocPrinter(IntPtr h, int lvl, [In] ref DOCINFO di);\n"
        " [DllImport(\"winspool.drv\", SetLastError=true)] public static extern bool EndDocPrinter(IntPtr h);\n"
        " [DllImport(\"winspool.drv\", SetLastError=true)] public static extern bool StartPagePrinter(IntPtr h);\n"
        " [DllImport(\"winspool.drv\", SetLastError=true)] public static extern bool EndPagePrinter(IntPtr h);\n"
        " [DllImport(\"winspool.drv\", SetLastError=true)]\n"
        " public static extern bool WritePrinter(IntPtr h, byte[] b, int n, out int w);\n"
        " [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]\n"
        " public struct DOCINFO { public string DocName; public string OutputFile; public string DataType; }\n"
        "}\n"
        "'@; "
        "$h = [IntPtr]::Zero; if (-not [RawPrinter]::OpenPrinter($name, [ref]$h, [IntPtr]::Zero)) { throw 'OpenPrinter failed' }; "
        "try { "
        "$di = New-Object RawPrinter+DOCINFO; $di.DocName='SmartPark Receipt'; $di.DataType='RAW'; "
        "if (-not [RawPrinter]::StartDocPrinter($h, 1, [ref]$di)) { throw 'StartDocPrinter failed' }; "
        "try { "
        "if (-not [RawPrinter]::StartPagePrinter($h)) { throw 'StartPagePrinter failed' }; "
        "try { $written = 0; if (-not [RawPrinter]::WritePrinter($h, $bytes, $bytes.Length, [ref]$written)) { throw 'WritePrinter failed' } } "
        "finally { [void][RawPrinter]::EndPagePrinter($h) } "
        "} finally { [void][RawPrinter]::EndDocPrinter($h) } "
        "} finally { [void][RawPrinter]::ClosePrinter($h) }"
    )
    proc = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout=20)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Windows raw print failed").strip()[:300])


def _cups_raw_print(printer_name: str, payload: bytes) -> None:
    cmd = ["lp", "-d", printer_name, "-o", "raw"]
    proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=15, check=False)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "lp raw failed").decode("utf-8", "replace").strip()[:300])


def send_to_system_printer(path: str, printer_name: str) -> None:
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(path)
    name = (printer_name or "").strip()
    if os.name == "nt":
        _windows_print(target, name)
        return
    cmd = ["lp"]
    if name:
        cmd.extend(["-d", name])
    cmd.extend(["-o", "media=A4", "-o", "fit-to-page", str(target)])
    proc = _run(cmd, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "lp failed").strip()[:300])


def _windows_print(path: Path, printer_name: str) -> None:
    name = (printer_name or "").strip()
    if name:
        quoted_file = str(path).replace("'", "''")
        quoted_name = name.replace("'", "''")
        script = (
            f"$p = '{quoted_file}'; $n = '{quoted_name}'; "
            "try { Start-Process -FilePath $p -Verb PrintTo -ArgumentList $n -WindowStyle Hidden -Wait } "
            "catch { Get-Content -Raw $p | Out-Printer -Name $n }"
        )
        proc = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout=20)
        if proc.returncode == 0:
            return
        paint = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "mspaint.exe"
        if paint.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:
            painted = _run([str(paint), "/pt", str(path), name], timeout=20)
            if painted.returncode == 0:
                return
        raise RuntimeError((proc.stderr or proc.stdout or "Windows print failed").strip()[:300])
    os.startfile(str(path), "print")  # type: ignore[attr-defined]


class SimulatedPrinterAdapter:
    """Stores the slip as a .txt/.png ready for any printer. Used when no paper printer is set."""

    id = "simulated"

    async def health(self) -> dict[str, Any]:
        printers = list_system_printers()
        return {
            "ok": True,
            "adapter_id": self.id,
            "configured": True,
            "printers": printers,
            "note": "Receipts are stored as text files. Choose a thermal receipt printer in Settings to print tickets.",
        }

    async def print_receipt(self, document: ReceiptDocument) -> PrintResult:
        path = store_slip_files(document)
        return PrintResult(
            ok=True,
            adapter_id=self.id,
            status="READY",
            message=f"Receipt ready for printing ({path})",
            simulated=True,
            path=path,
        )


class EscPosPrinterAdapter:
    id = "escpos"

    async def health(self) -> dict[str, Any]:
        host = (settings.printer_escpos_host or "").strip()
        return {
            "ok": bool(host),
            "adapter_id": self.id,
            "configured": bool(host),
            "host": host,
            "port": settings.printer_escpos_port,
            "printers": list_system_printers(),
            "note": "Set SMARTPARK_PRINTER_ESCPOS_HOST and SMARTPARK_PRINTER_ADAPTER=escpos for a LAN printer.",
        }

    async def print_receipt(self, document: ReceiptDocument) -> PrintResult:
        path = store_slip_files(document)
        host = (settings.printer_escpos_host or "").strip()
        if not host:
            return PrintResult(
                ok=False,
                adapter_id=self.id,
                status="NOT_CONFIGURED",
                message=f"Receipt archived at {path}, but no ESC/POS host is configured.",
                simulated=False,
                path=path,
            )
        try:
            payload = escpos_bytes(document)
            await asyncio.wait_for(
                asyncio.to_thread(_send_tcp, host, settings.printer_escpos_port, payload, 3.0),
                timeout=3.5,
            )
            return PrintResult(
                ok=True,
                adapter_id=self.id,
                status="PRINTED",
                message=f"Sent to {host}:{settings.printer_escpos_port}",
                simulated=False,
                path=path,
            )
        except Exception as exc:
            return PrintResult(
                ok=False,
                adapter_id=self.id,
                status="FAILED",
                message=f"Receipt archived at {path}; physical printer send failed: {exc}",
                simulated=False,
                path=path,
            )


class SystemPrinterAdapter:
    """USB or shared thermal receipt printer selected in Settings (ESC/POS raw)."""

    id = "system"

    def __init__(self, printer_name: str = ""):
        self.printer_name = (printer_name or settings.printer_name or "").strip()

    async def health(self) -> dict[str, Any]:
        printers = list_system_printers()
        names = {row["name"] for row in printers}
        chosen = self.printer_name
        return {
            "ok": bool(chosen) and (not names or chosen in names),
            "adapter_id": self.id,
            "configured": bool(chosen),
            "printer_name": chosen,
            "printers": printers,
            "note": "Plug in a USB thermal receipt printer (58 mm or 80 mm), pick it in Settings, then entry prints and the gate opens.",
        }

    async def print_receipt(self, document: ReceiptDocument) -> PrintResult:
        path = store_slip_files(document)
        name = self.printer_name
        if not name:
            return PrintResult(
                ok=True,
                adapter_id=self.id,
                status="FILE_ONLY",
                message=f"Receipt archived at {path}. No physical printer is selected.",
                simulated=True,
                path=path,
            )
        payload = escpos_bytes(document)
        try:
            await asyncio.wait_for(
                asyncio.to_thread(send_escpos_to_system_printer, name, payload),
                timeout=12.0,
            )
            return PrintResult(
                ok=True,
                adapter_id=self.id,
                status="PRINTED",
                message=f"Printed on {name}",
                simulated=False,
                path=path,
            )
        except Exception as exc:
            return PrintResult(
                ok=True,
                adapter_id=self.id,
                status="ARCHIVED",
                message=f"Receipt archived at {path}; physical printer send failed: {exc}",
                simulated=True,
                path=path,
            )


ADAPTERS: dict[str, PrinterAdapter] = {
    "simulated": SimulatedPrinterAdapter(),
    "escpos": EscPosPrinterAdapter(),
}


def printer_adapter(adapter_id: str | None = None, printer_name: str | None = None) -> PrinterAdapter:
    key = (adapter_id or settings.printer_adapter or "simulated").strip().lower()
    if key in {"system", "usb", "a4", "thermal"}:
        return SystemPrinterAdapter(printer_name or settings.printer_name)
    return ADAPTERS.get(key) or ADAPTERS["simulated"]
