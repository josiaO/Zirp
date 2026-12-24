"""What the desktop must not slide back into: failures nobody hears of, and pop-ups that stop a lane."""

from __future__ import annotations

import ast
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1] / "app" / "desktop"
FILES = sorted(DESKTOP.rglob("*.py"))

# Pop-ups that may stop the window, how many a file may have, and why.
POPUPS = {
    "states.py": (3, "the one question box, and the fallback before a window exists"),
    "calibration.py": (1, "a question with three answers"),
    "checklist.py": (1, "did the barrier open: a question with three answers"),
    "live_pane.py": (1, "the plate at the exit is not the ticket's: a person must look at the car"),
    "subscriptions_ui.py": (1, "the customer's link, to copy"),
    "main/10_auth.py": (1, "forget this kiosk's enrolment"),
    "main/30_parking.py": (3, "plate mismatch at the exit; do not take cash while a phone payment is open (twice)"),
    "main/80_window.py": (3, "keyboard shortcuts and other help the person asked for"),
    "main/99_entrypoint.py": (4, "before there is a window"),
    "setup_parts/30_validation.py": (1, "the setup wizard"),
    "setup_parts/40_navigation.py": (9, "the setup wizard"),
}


def name_of(path: Path) -> str:
    return path.relative_to(DESKTOP).as_posix()


def test_no_failure_is_dropped_without_a_word():
    silent = []
    for path in FILES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ExceptHandler):
                continue
            everything = node.type is None or getattr(node.type, "id", "") in ("Exception", "BaseException")
            if everything and all(isinstance(line, ast.Pass) for line in node.body):
                silent.append(f"{name_of(path)}:{node.lineno}")
    assert not silent, f"Say it, log it, or catch only what is expected: {silent}"


def popups(path: Path) -> list[int]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "QMessageBox" \
                and node.attr in ("information", "warning", "critical", "question", "about"):
            found.append(node.lineno)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "QMessageBox":
            found.append(node.lineno)
    return found


def test_results_and_errors_are_said_in_the_window_not_in_pop_ups():
    for path in FILES:
        lines, allowed = popups(path), POPUPS.get(name_of(path), (0, ""))[0]
        assert len(lines) <= allowed, f"{name_of(path)}:{lines}: use say, warn, problem or confirm from states.py"
