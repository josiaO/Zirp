"""A report's tables as a PDF, made with ReportLab on this server: nothing is sent anywhere."""

from __future__ import annotations

import io
import os
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.branding import PRODUCT_NAME
from app.services.site_reports import Report, Section, is_number, text_of

ROWS = 1000             # of one table; a file for a person to read, the CSV has them all
MARGIN = 16 * mm
EDGE = 6                # points ReportLab leaves inside the margin
INK, MUTED, LINE, SOFT = (colors.HexColor(value) for value in ("#0f172a", "#5b6474", "#d5dae3", "#f1f4f9"))


@lru_cache(maxsize=1)
def _fonts() -> tuple[str, str]:
    """Windows' Arial has the letters of most languages. Without it the PDF's own Helvetica is used."""
    folder = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
    try:
        for name, file in (("ReportText", "arial.ttf"), ("ReportBold", "arialbd.ttf")):
            pdfmetrics.registerFont(TTFont(name, str(folder / file)))
        return "ReportText", "ReportBold"
    except (TTFError, OSError):
        return "Helvetica", "Helvetica-Bold"


def _plain(text: str) -> str:
    """Only what can be printed: no control characters, and without Arial only the letters Helvetica has."""
    text = "".join(letter if letter.isprintable() else " " for letter in text)
    return text.encode("cp1252", "replace").decode("cp1252") if _fonts()[0] == "Helvetica" else text


def _words(text: str) -> str:
    """Names come from people: a "<" in one is a letter here, never an instruction to ReportLab."""
    return escape(_plain(text))


class _Numbered(Canvas):
    """Page 2 of 5: the number of pages is known only at the end."""

    foot = ""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict] = []

    def showPage(self) -> None:  # noqa: N802 - ReportLab's name
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        for number, page in enumerate(self._pages, 1):
            self.__dict__.update(page)
            self.setFont(_fonts()[0], 8)
            self.setFillColor(MUTED)
            self.drawString(MARGIN + EDGE, 10 * mm, self.foot)
            self.drawRightString(A4[0] - MARGIN - EDGE, 10 * mm, f"Page {number} of {len(self._pages)}")
            super().showPage()
        super().save()


def _table(part: Section, width: float) -> Table:
    plain, bold = _fonts()
    size = 9 if len(part.columns) <= 6 else 7.5
    right = [is_number(part, place) for place in range(len(part.columns))]
    looks = {(strong, to_right): ParagraphStyle(f"cell{strong}{to_right}", fontName=bold if strong else plain, fontSize=size, leading=size + 2.5, textColor=INK,
                                                splitLongWords=1, **({"alignment": TA_RIGHT} if to_right else {}))
             for strong in (False, True) for to_right in (False, True)}

    def line(values: list, strong: bool = False) -> list[Paragraph]:
        return [Paragraph(_words(text_of(value)), looks[strong, right[place]]) for place, value in enumerate(values)]
    shown = part.rows[:ROWS]
    body = [line(part.columns, True), *(line(row) for row in shown), *([line(part.total, True)] if part.total is not None else [])]
    # Each column as wide as its longest text, and then all of them fitted to the page.
    wants = []
    for place, label in enumerate(part.columns):
        texts = [label, *(_plain(text_of(row[place])) for row in shown), *([text_of(part.total[place])] if part.total is not None else [])]
        wants.append(min(max(pdfmetrics.stringWidth(text, bold, size) for text in texts), width * .45) + 13)
    if (spare := width - sum(wants)) > 0:
        # Every table is as wide as the page: few columns keep their numbers together, many share the room.
        share = 0 if len(wants) < 4 else spare * .5 / (len(wants) - 1)
        wants = [wants[0] + spare - share * (len(wants) - 1), *(want + share for want in wants[1:])]
    scale = min(1, width / sum(wants))
    table = Table(body, colWidths=[want * scale for want in wants], repeatRows=1, hAlign="LEFT")
    style = [("BACKGROUND", (0, 0), (-1, 0), SOFT), ("LINEBELOW", (0, 0), (-1, -1), .4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]
    if part.total is not None:
        style += [("LINEABOVE", (0, -1), (-1, -1), .9, INK), ("NOSPLIT", (0, -2), (-1, -1))]
    table.setStyle(TableStyle(style))
    return table


def as_pdf(report: Report) -> bytes:
    plain, bold = _fonts()
    look = lambda name, size, font=plain, colour=INK, **more: ParagraphStyle(  # noqa: E731
        name, fontName=font, fontSize=size, leading=size * 1.3, textColor=colour, **more)
    muted, heading = look("muted", 8.5, colour=MUTED), look("heading", 11.5, bold, spaceBefore=12, spaceAfter=4)
    out = io.BytesIO()
    page = SimpleDocTemplate(out, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=15 * mm, bottomMargin=18 * mm,
                             title=_plain(f"{report.title} {report.period}"), author=PRODUCT_NAME, creator=PRODUCT_NAME)
    story = [Paragraph(_words(report.site), look("site", 10, colour=MUTED)), Paragraph(_words(report.title), look("title", 19, bold)),
             Paragraph(_words(report.period), look("period", 11, spaceAfter=3)),
             Paragraph(_words(f"Amounts in {report.currency}. Times are the site's own."), muted)]
    for part in report.sections:
        # A heading never stands alone at the foot of a page.
        story += [CondPageBreak(32 * mm), Paragraph(_words(part.title), heading)]
        if part.rows:
            story.append(_table(part, page.width - 2 * EDGE))
        else:
            story.append(Paragraph("Nothing in this period.", muted))
        notes = [part.note, f"Only the first {ROWS:,} of {len(part.rows):,} rows are here. The CSV file has all of them." if len(part.rows) > ROWS else ""]
        story += [item for note in notes if note for item in (Spacer(1, 3), Paragraph(_words(note), muted))]

    class Page(_Numbered):
        foot = _plain(f"{PRODUCT_NAME} · {report.title} · made {report.made}")
    page.build(story, canvasmaker=Page)
    return out.getvalue()
