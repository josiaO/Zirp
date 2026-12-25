"""One thing at a time on the ticket printer: a status question must never land inside the bytes of a ticket."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator

_turn = threading.Lock()
_last_print = 0.0


@contextmanager
def printing() -> Iterator[None]:
    """A ticket is being sent. It waits for a question that is out, which takes under a second."""
    global _last_print
    with _turn:
        _last_print = time.monotonic()
        try:
            yield
        finally:
            _last_print = time.monotonic()


@contextmanager
def asking(wait: float = 1.0) -> Iterator[bool]:
    """True: ask now. False: a ticket is being sent, so ask later."""
    mine = _turn.acquire(timeout=wait)
    try:
        yield mine
    finally:
        if mine:
            _turn.release()


def last_print() -> float:
    """When the newest ticket was sent (time.monotonic), 0 when none since the start."""
    return _last_print
