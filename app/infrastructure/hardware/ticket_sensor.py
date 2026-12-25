"""Asking a ticket printer whether its ticket has been taken.

Some ticket printers have a sensor where the paper comes out and tell about it
in a status answer. Others print and cut but know nothing about the ticket, and
no software can change that. So the signal is never assumed: Settings → Parking
rules → *Print test ticket* watches the answers while a real ticket is printed
and pulled out, and only a signal that was seen to work may open a gate.

Only status questions are sent here (``DLE EOT``). They print nothing.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

from app.config import settings
from app.infrastructure.hardware.printer_turn import asking

ANSWER_SECONDS = 0.4


@dataclass(frozen=True)
class Signal:
    """Where in which answer the ticket shows. ``here``: the masked value while a ticket is in the printer."""

    ask: str                    # the question, in hex
    byte: int
    mask: int
    here: int
    documented: bool = False    # printer makers describe this bit; any other one has to work twice

    def ticket_here(self, answer: bytes | None) -> bool | None:
        """None: no usable answer, which is never read as "taken"."""
        clean = usable(self.ask, answer)
        return None if clean is None or self.disturbed(answer) or len(clean) <= self.byte else clean[self.byte] & self.mask == self.here

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Any) -> "Signal | None":
        try:
            found = cls(str(value["ask"]), int(value["byte"]), int(value["mask"]), int(value["here"]), bool(value.get("documented")))
        except (KeyError, TypeError, ValueError):
            return None
        return found if found.ask in QUESTIONS and found.mask and not found.here & ~found.mask else None

    def disturbed(self, answer: bytes | None) -> bool:
        """The cover is open or the paper is out: a ticket that only moved then looks taken."""
        clean = usable(self.ask, answer)
        return self.ask == PRINTER_STATUS and clean is not None and bool(clean[0] & STOPPED)


FULL_STATUS = "100414"
# "Ticket present at output" in the full status of kiosk ticket printers (Custom and compatible ones).
TICKET_AT_OUTPUT = Signal(FULL_STATUS, 2, 0x20, 0x20, True)
# Each question with the bits that may turn out to follow the ticket. Bits that makers use for paper, cover,
# feed button and errors are left out: a cover opened during the wait must never look like a taken ticket.
# Bit 0x80 of 100401 follows the ticket on Cashino printers. Their manuals say 1 is "not torn away yet"; a real one
# answered the other way round (0x12 with a ticket, 0x92 without), so the test tickets decide which way it goes.
# Bit 0x20 is set while the cover is open or the paper is out.
PRINTER_STATUS, TORN_AWAY, STOPPED = "100401", 0x80, 0x20
QUESTIONS: dict[str, int] = {FULL_STATUS: 0, PRINTER_STATUS: 0x04 | TORN_AWAY, "100402": 0, "100404": 0, "100405": 0x6C, "10040803": 0x6C}


def usable(question: str, answer: bytes | None) -> bytes | None:
    """The answer to this question, without noise. A single status byte has fixed bits: 0xx1xx10 (the first is free in 100401)."""
    if not answer:
        return None
    if question == FULL_STATUS:
        start = answer.find(b"\x10\x0f")
        found = answer[start:start + 6] if start >= 0 else b""
        return found if len(found) == 6 else None
    fixed = 0x13 if question == PRINTER_STATUS else 0x93
    return answer if len(answer) == 1 and answer[0] & fixed == 0x12 else None


class PrinterLine:
    """Questions to one printer, one at a time. Opened for each question, so printing is never kept waiting."""

    def __init__(self, adapter: str, name: str = "") -> None:
        self.adapter, self.name = (adapter or "").strip().lower(), (name or "").strip()
        self.lock = threading.Lock()

    @property
    def key(self) -> str:
        """The same for a USB printer that was moved to another socket."""
        if self.adapter in ("escpos", "network"):
            return f"network:{(settings.printer_escpos_host or '').strip()}:{int(settings.printer_escpos_port or 9100)}"
        return f"system:{self.name.split('#')[0] if self.name.startswith('usb://') else self.name}"

    def can_ask(self) -> bool:
        if self.adapter in ("escpos", "network"):
            return bool((settings.printer_escpos_host or "").strip())
        if self.adapter not in ("system", "usb", "thermal") or not self.name or os.name != "nt":
            return False
        from app.infrastructure.hardware import windows_printing

        return windows_printing.status_path(self.name) is not None

    def waiting_jobs(self) -> int:
        if self.adapter not in ("system", "usb", "thermal") or not self.name or os.name != "nt":
            return 0
        from app.infrastructure.hardware import windows_printing

        return windows_printing.waiting_jobs(self.name)

    def ask(self, question: str) -> bytes:
        """b"" when the printer gives no answer or cannot be reached."""
        with self.lock, asking() as free:
            try:
                if not free or self.waiting_jobs():
                    return b""                                  # a ticket is on its way: a question would land inside it
                if self.adapter in ("escpos", "network"):
                    return self._ask_network(bytes.fromhex(question))
                from app.infrastructure.hardware import windows_printing

                path = windows_printing.status_path(self.name)
                return windows_printing.ask_device(path, bytes.fromhex(question), ANSWER_SECONDS) if path else b""
            except (OSError, RuntimeError):
                return b""

    def _ask_network(self, question: bytes) -> bytes:
        got = b""
        with socket.create_connection((settings.printer_escpos_host.strip(), int(settings.printer_escpos_port or 9100)), timeout=1.0) as line:
            line.sendall(question)
            end = time.monotonic() + ANSWER_SECONDS
            while (left := end - time.monotonic()) > 0:
                line.settimeout(left if not got else min(left, 0.05))
                try:
                    part = line.recv(64)
                except TimeoutError:
                    break
                if not part:
                    break
                got += part
        return got


class TakenWatch:
    """Decides from one answer after another. The ticket must be seen in the printer, and then gone twice in a row."""

    def __init__(self, signal: Signal, *, already_here: bool = False, started: float = 0.0) -> None:
        self.signal = signal
        # An older ticket still hanging there: the new one pushes it out, so what is seen at first is not the new one.
        self.count_from = started + (4.0 if already_here else 0.0)
        self.seen_at: float | None = None
        self.gone = 0

    def feed(self, answer: bytes | None, now: float) -> bool:
        here = self.signal.ticket_here(answer)
        if self.signal.disturbed(answer):
            self.seen_at, self.gone = None, 0                   # somebody opened the printer: see the ticket again first
        elif here is None:
            self.gone = 0
        elif here:
            self.gone = 0
            if self.seen_at is None and now >= self.count_from:
                self.seen_at = now
        elif self.seen_at is not None:
            self.gone += 1
        return self.gone >= 2


def signals_that_changed(before: dict[str, bytes], after: dict[str, bytes]) -> list[Signal]:
    """Bits that a printed ticket switched, the documented one first."""
    found = []
    if TICKET_AT_OUTPUT.ticket_here(after.get(FULL_STATUS)) and TICKET_AT_OUTPUT.ticket_here(before.get(FULL_STATUS)) is False:
        found.append(TICKET_AT_OUTPUT)
    for question, mask in QUESTIONS.items():
        old, new = usable(question, before.get(question)), usable(question, after.get(question))
        if not mask or old is None or new is None:
            continue
        changed = (old[0] ^ new[0]) & mask
        found += [Signal(question, 0, bit, new[0] & bit) for bit in (1 << place for place in range(8)) if changed & bit]
    return [signal for signal in found if not signal.disturbed(before.get(signal.ask)) and not signal.disturbed(after.get(signal.ask))]
