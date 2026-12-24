"""80 mm entry ticket: big plate, entry facts, a short rate, the pay QR and the reference."""

from __future__ import annotations

import pytest

from app.domain.receipt_engine import rate_line, render_entry_receipt
from app.infrastructure.hardware.printers import TICKET_COLUMNS, ReceiptDocument, _row, escpos_bytes, ticket_layout


def test_rate_line_is_short():
    rules = {"free_day_seconds": 2700, "day_block_fee": 1000, "day_block_seconds": 3600, "currency": "TZS"}
    assert rate_line(rules) == "45m free · TZS 1,000/hr"
    assert rate_line({"day_block_fee": 500, "day_block_seconds": 1800}) == "TZS 500/30m"
    assert rate_line({}) == ""


def test_ticket_text_order():
    content = render_entry_receipt(
        site_name="Harbour Park", plate="T482ABC", entry_time="18 Nov 2026 14:38", entry_lane="1# Entry",
        human_reference="8Q7K-4M2P", qr_payload="http://x/s/tok",
        tariff_rules={"free_day_seconds": 2700, "day_block_fee": 1000, "day_block_seconds": 3600},
    )
    lines = content.lines
    assert lines[0] == "Harbour Park" and lines[2] == "T482ABC"
    assert lines.index("Entry: 18 Nov 2026 14:38") < lines.index("Gate: 1# Entry") < lines.index("Rate: 45m free · TZS 1,000/hr")
    assert "Keep this ticket. Scan to pay." in lines and "Ref: 8Q7K-4M2P" in lines
    assert content.rate == "45m free · TZS 1,000/hr"


def test_thermal_ticket_layout():
    document = ReceiptDocument(
        site_name="Harbour Park", plate="T482ABC", entry_time="18 Nov 2026 14:38", entry_gate="1# Entry",
        public_reference="8Q7K-4M2P", public_url="", payment_instructions="", body_text="", qr_payload="",
        rate="45m free · TZS 1,000/hr",
    )
    data = escpos_bytes(document)
    assert b"\x1d!\x11T 482 ABC\n" in data                       # double-size, spaced plate
    assert _row("Entry", "18 Nov 2026 14:38") in data
    assert b"45m free - TZS 1,000/hr\n" in data                   # ASCII separator on paper
    assert b"REF 8Q7K-4M2P" in data and data.endswith(b"\x1dV\x00")
    assert len(_row("Gate", "1# Entry")) == TICKET_COLUMNS + 1


def _doc(language: str) -> ReceiptDocument:
    return ReceiptDocument(
        site_name="Harbour Park", plate="T482ABC", entry_time="18 Nov 2026 14:38", entry_gate="1# Entry",
        public_reference="8Q7K-4M2P", public_url="", payment_instructions="", body_text="", qr_payload="",
        rate="45m free · TZS 1,000/hr", language=language,
    )


def test_ticket_language_choice():
    sw = escpos_bytes(_doc("sw"))
    assert b"Tunza tiketi. Changanua kulipa." in sw and b"Keep this ticket" not in sw
    assert _row("Kuingia", "18 Nov 2026 14:38") in sw
    en = escpos_bytes(_doc("en"))
    assert b"Keep this ticket. Scan to pay." in en and b"KUINGIA" not in en


def test_bilingual_ticket_puts_both_languages_side_by_side():
    both = escpos_bytes(_doc("both"))
    assert _row("Entry / Kuingia", "18 Nov 2026 14:38") in both
    assert b"Keep this ticket. Scan to pay." in both and b"Tunza tiketi. Changanua kulipa." in both
    assert b"REF / KUMB 8Q7K-4M2P" in both
    for line in both.split(b"\n"):
        text = line.split(b"\x1ba")[-1]
        if not text.startswith((b"\x1b", b"\x1d")):
            assert len(text) <= TICKET_COLUMNS + 2, text


def test_swahili_text_and_rate():
    content = render_entry_receipt(
        site_name="Harbour Park", plate="T482ABC", entry_time="18 Nov 2026 14:38", entry_lane="1#",
        human_reference="8Q7K-4M2P", qr_payload="x", language="sw",
        tariff_rules={"free_day_seconds": 2700, "day_block_fee": 1000, "day_block_seconds": 3600},
    )
    assert "Ada: dk 45 bure · TZS 1,000/saa" in content.lines and "Tunza tiketi. Changanua kulipa." in content.lines
    assert rate_line({"free_day_seconds": 7200}, "sw") == "saa 2 bure"


LINK = "http://192.0.2.10:8760/s/" + "Ab3dEf6hIj" * 4 + "xyz"


def _printed_picture(data: bytes):
    """The QR as the printer puts it on paper: ESC * mode 33, one pixel per dot."""
    import re

    from PIL import Image

    strips = []
    for found in re.finditer(rb"\x1b\*\x21(..)", data, re.S):
        wide = found[1][0] + 256 * found[1][1]
        raw = data[found.end():found.end() + wide * 3]
        strips.append(Image.frombytes("1", (24, wide), raw).transpose(Image.Transpose.ROTATE_90).transpose(Image.Transpose.FLIP_TOP_BOTTOM))
    whole = Image.new("L", (strips[0].width, 24 * len(strips)), 255)
    for at, strip in enumerate(strips):
        whole.paste(strip.convert("L").point(lambda level: 255 - level), (0, 24 * at))
    return whole


@pytest.mark.parametrize("paper", [58, 80])
def test_the_printed_qr_is_small_square_and_scans(paper):
    document = _doc("both")
    document.paper_width_mm, document.qr_payload = paper, LINK
    picture = _printed_picture(escpos_bytes(document))
    black = picture.point(lambda level: 255 - level).getbbox()
    wide, high = black[2] - black[0], black[3] - black[1]
    assert wide == high and 20 <= wide / 8 <= 26                        # 8 dots to a millimetre
    cv2 = pytest.importorskip("cv2")
    import numpy

    assert cv2.QRCodeDetector().detectAndDecode(numpy.array(picture.convert("RGB")))[0] == LINK


@pytest.mark.parametrize("paper", [58, 80])
def test_the_large_ticket_has_a_bigger_qr_that_fits_and_scans(paper):
    document = _doc("both")
    document.paper_width_mm, document.qr_payload, document.ticket_size = paper, LINK, "large"
    data = escpos_bytes(document)
    picture = _printed_picture(data)
    black = picture.point(lambda level: 255 - level).getbbox()
    assert picture.width <= 384 and black[2] - black[0] == black[3] - black[1] >= 30 * 8
    assert b"\x1d!\x01" in data and data.rstrip(b"\n").endswith(b"\x1dV\x00")
    assert data.rindex(b"\x1d!\x00") > data.rindex(b"\x1d!\x01")            # back to normal text at the end
    cv2 = pytest.importorskip("cv2")
    import numpy

    assert cv2.QRCodeDetector().detectAndDecode(numpy.array(picture.convert("RGB")))[0] == LINK


@pytest.mark.parametrize("language, most", [("en", 8), ("sw", 8), ("both", 10)])
def test_the_ticket_stays_short(language, most):
    document = _doc(language)
    document.qr_payload, document.paper_width_mm = LINK, 58
    layout = ticket_layout(document)
    assert len([line for line in layout if line.kind != "qr"]) <= most and all(line.kind in ("text", "row", "qr") for line in layout)


@pytest.mark.parametrize("feed", [None, 5, 30, 60])
def test_the_last_words_pass_the_blade_before_the_cut(feed):
    document = _doc("both")
    if feed is not None:
        document.cut_feed_mm = feed
    data = escpos_bytes(document)
    after_words = data[data.rindex(b"Changanua getini ukiombwa.") + len(b"Changanua getini ukiombwa.\n"):]
    assert after_words.endswith(b"\x1dV\x00") and data.count(b"\x1dV") == 1
    assert after_words.count(b"\n") * 4 >= (30 if feed is None else feed)
