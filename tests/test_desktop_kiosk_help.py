"""The desk's kiosk help banner text."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.desktop.kiosk_help import help_call_line, kiosk_help_banner


NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def call(**extra):
    base = {"id": "a1", "device_name": "Exit kiosk", "reason": "note_stuck", "plate": "T000TEST", "status": "open",
            "rings": 1, "created_at": (NOW - timedelta(seconds=12)).isoformat(), "audio": ".m4a"}
    return {**base, **extra}


def test_banner_names_the_kiosk_the_problem_and_how_long_ago():
    assert kiosk_help_banner([], NOW) == ""
    assert kiosk_help_banner([call(status="resolved")], NOW) == ""
    text = kiosk_help_banner([call(), call(id="b2", device_name="Entry kiosk")], NOW)
    assert text.startswith("Kiosk help: Exit kiosk note stuck · T000TEST · voice message · 12 s ago")
    assert text.endswith("(+1 more)")


def test_answered_calls_say_who_is_coming_and_repeated_presses_count():
    line = help_call_line(call(status="coming", answered_by="Desk", rings=3, audio=""), NOW)
    assert "asked 3 times" in line and "Desk is on the way" in line and "voice" not in line
    assert kiosk_help_banner([call(status="coming")], NOW).startswith("Kiosk help (answered): ")
