"""What needs a person at the gate now, and who is told.

A source (the ticket printer today; an ESP32 with its own sensors later) says
with :func:`report` everything that is wrong with it at this moment. What it no
longer names is over. Outputs get the whole list after each change: the desktop
reads it over HTTP and sounds the buzzer in the PC, and a lamp or a buzzer on
an ESP32 registers with :func:`add_output`. A source knows no output, and an
output knows no source.

Kept in memory: after a restart the sources say it again within seconds.
Nothing here opens a gate or holds one closed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from typing import Any

from app.models import utcnow

log = logging.getLogger("smartpark")

URGENT, NOTICE = "urgent", "notice"             # urgent: a car is or soon will be stuck

KINDS: dict[str, tuple[str, str]] = {
    "TICKET_LEFT": (URGENT, "A ticket is still in the printer. The driver has not taken it."),
    "DRIVER_WAITING": (URGENT, "A car is waiting at the entry. Its ticket needs staff."),
    "PAPER_OUT": (URGENT, "The ticket printer is out of paper. Put in a new roll."),
    "PRINTER_OPEN": (URGENT, "The ticket printer is open. Close its cover."),
    "PRINTER_STOPPED": (URGENT, "The ticket printer is not printing or does not answer. Check its power, its cable and its paper."),
    "PAPER_LOW": (NOTICE, "The paper in the ticket printer is almost finished. Get a new roll ready."),
}


@dataclass(frozen=True)
class Alert:
    source: str
    code: str
    level: str
    text: str
    detail: str
    since: str

    @property
    def id(self) -> str:
        return f"{self.source}:{self.code}:{self.since}"


Output = Callable[[list[Alert]], None]
_lock = threading.Lock()
_active: dict[tuple[str, str], Alert] = {}
_outputs: list[Output] = []


def add_output(output: Output) -> None:
    """Called with all alerts after each change. It must return at once: hand slow work (network) to a thread."""
    _outputs.append(output)


def remove_output(output: Output) -> None:
    if output in _outputs:
        _outputs.remove(output)


def report(source: str, problems: dict[str, str] | Iterable[str]) -> None:
    """Everything wrong with ``source`` now: codes of KINDS, with a detail (a plate, a gate) if there is one."""
    named = dict(problems) if isinstance(problems, dict) else {code: "" for code in problems}
    now = utcnow().isoformat()
    with _lock:
        before = {key: alert for key, alert in _active.items() if key[0] == source}
        after = {}
        for code, detail in named.items():
            old = before.get((source, code))
            level, text = KINDS[code]
            after[(source, code)] = old if old is not None and old.detail == detail else Alert(source, code, level, text, detail, now)
        if after == before:
            return
        for key in before:
            _active.pop(key, None)
        _active.update(after)
        alerts = _sorted()
    for key in after.keys() - before.keys():
        log.warning("DEVICE ALERT %s: %s", source, key[1])
    for key in before.keys() - after.keys():
        log.info("DEVICE ALERT OVER %s: %s", source, key[1])
    for output in list(_outputs):
        try:
            output(alerts)
        except Exception:
            log.exception("an alert output failed")             # a dead lamp must not silence the PC


def _sorted() -> list[Alert]:
    return sorted(_active.values(), key=lambda alert: (alert.level != URGENT, list(KINDS).index(alert.code)))


def active() -> list[Alert]:
    with _lock:
        return _sorted()


def lamp(alerts: list[Alert]) -> str:
    """One colour for a light: red, amber or green."""
    return "red" if any(alert.level == URGENT for alert in alerts) else "amber" if alerts else "green"


def describe() -> dict[str, Any]:
    alerts = active()
    return {"lamp": lamp(alerts), "buzzer": any(alert.level == URGENT for alert in alerts),
            "alerts": [{"id": alert.id, **asdict(alert)} for alert in alerts]}
