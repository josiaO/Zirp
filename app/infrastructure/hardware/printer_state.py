"""What a ticket printer says about itself: paper low, paper out, open.

Everything above this file works with :class:`PrinterState` only. A printer
that does not speak ESC/POS, or a paper sensor on an ESP32, needs one reader
here that returns the same thing; nothing else changes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.infrastructure.hardware.ticket_sensor import PrinterLine, usable

OFFLINE_CAUSE, PAPER_SENSORS = "100402", "100404"               # DLE EOT 2 and 4, the same for all ESC/POS makers
COVER_OPEN, STOPPED_NO_PAPER = 0x04, 0x20                       # in the first answer
PAPER_NEAR_END, PAPER_END = 0x0C, 0x60                          # in the second


@dataclass(frozen=True)
class PrinterState:
    """None: the printer did not say. That is never read as "all is well", and never as a fault either."""

    paper_low: bool | None = None
    paper_out: bool | None = None
    open: bool | None = None

    @property
    def answered(self) -> bool:
        return self.paper_out is not None or self.open is not None


def from_escpos(offline_cause: bytes | None, paper: bytes | None) -> PrinterState:
    cause, roll = usable(OFFLINE_CAUSE, offline_cause), usable(PAPER_SENSORS, paper)
    out = None
    if cause is not None or roll is not None:
        out = bool(cause and cause[0] & STOPPED_NO_PAPER) or bool(roll and roll[0] & PAPER_END)
    return PrinterState(
        paper_low=None if roll is None else bool(roll[0] & PAPER_NEAR_END),
        paper_out=out,
        open=None if cause is None else bool(cause[0] & COVER_OPEN),
    )


def _escpos(line: PrinterLine) -> PrinterState:
    return from_escpos(line.ask(OFFLINE_CAUSE), line.ask(PAPER_SENSORS))


READERS: dict[str, Callable[[PrinterLine], PrinterState]] = {}  # by printer adapter; the others speak ESC/POS


def read_state(line: PrinterLine) -> PrinterState:
    return READERS.get(line.adapter, _escpos)(line)
