"""The buzzer in the PC: a banner and a sound for what needs a person at the gate (a ticket left, paper, the printer)."""

from __future__ import annotations

from pathlib import Path

from app.desktop import i18n

BUZZER = Path(__file__).resolve().parents[1] / "assets" / "gate-alert.wav"
URGENT_EVERY = 10.0             # seconds between two sounds
NOTICE_EVERY = 900.0
COLOURS = {"urgent": "#B42318", "notice": "#B54708"}


def rows(answer) -> list[dict]:
    found = answer.get("alerts") if isinstance(answer, dict) else None
    return [row for row in found or [] if isinstance(row, dict) and row.get("id") and row.get("text")]


def banner(alerts: list[dict]) -> tuple[str, str]:
    """Text and colour; "" when nothing is wrong."""
    if not alerts:
        return "", ""
    texts = [i18n.tr(str(row["text"])) + (f" ({row['detail']})" if row.get("detail") else "") for row in alerts]
    return "\n".join(texts), COLOURS["urgent" if any(row.get("level") == "urgent" for row in alerts) else "notice"]


class Buzzer:
    """When to make a noise: at once for a new alert, then again while it lasts. Silence holds until something new comes."""

    def __init__(self) -> None:
        self.sounded: dict[str, float] = {}
        self.silenced: set[str] = set()

    def due(self, alerts: list[dict], now: float) -> bool:
        here = {str(row["id"]): row for row in alerts}
        self.sounded = {key: when for key, when in self.sounded.items() if key in here}
        self.silenced &= here.keys()
        late = [key for key, row in here.items() if key not in self.silenced and (
            key not in self.sounded or now - self.sounded[key] >= (URGENT_EVERY if row.get("level") == "urgent" else NOTICE_EVERY))]
        if late:
            for key, row in here.items():                       # one sound speaks for all of the same kind
                if key in late or row.get("level") == "urgent":
                    self.sounded[key] = now
        return bool(late)

    def silence(self, alerts: list[dict]) -> None:
        self.silenced |= {str(row["id"]) for row in alerts}


def sound() -> None:
    from app.desktop.kiosk_help import ring

    ring(BUZZER)
