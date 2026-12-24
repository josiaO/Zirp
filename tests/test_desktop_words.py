"""Every sentence a page says about its state or a result has a Kiswahili wording."""

from __future__ import annotations

import ast
from pathlib import Path

from app.desktop import i18n

DESKTOP = Path(__file__).resolve().parents[1] / "app" / "desktop"
# Functions that put words on the screen, and which of their arguments are words.
SPEAKERS = {
    "say": (1, 2), "hint": (1, 2), "warn": (1, 2), "problem": (1, 2), "confirm": (1, 2), "report": (1, 2),
    "show_empty": (0,), "show_setup": (0,), "show_not_allowed": (0,), "_command_said": (1, 2), "StatePanel": (),
}
NOT_WORDS = {"", "·"}


def _texts(node):
    """The sentence as the catalogue keeps it: every filled-in part is ``{}``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.JoinedStr):
        yield "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
    elif isinstance(node, ast.IfExp):
        yield from _texts(node.body)
        yield from _texts(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _texts(value)
    elif isinstance(node, ast.Tuple) and node.elts:
        yield from _texts(node.elts[0])             # an action: (its button, what it does)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        for left in _texts(node.left):
            for right in _texts(node.right):
                yield left + right


def spoken():
    for path in sorted(DESKTOP.rglob("*.py")):
        if "setup_parts" in path.parts or path.name == "states.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name not in SPEAKERS:
                continue
            words = [node.args[i] for i in SPEAKERS[name] if i < len(node.args)]
            if name in ("show_empty", "show_setup") and len(node.args) > 1:
                words.append(node.args[1])
            words += [k.value for k in node.keywords if k.arg in ("what", "loading", "action")]
            for word in words:
                for text in _texts(word):
                    yield f"{path.name}:{node.lineno}", text


def missing():
    catalog = i18n._CATALOGS["sw"]
    found = {}
    for where, text in spoken():
        bare = text.replace("{}", "").strip(" .:·\n")
        if bare in NOT_WORDS or not any(ch.isalpha() for ch in bare):
            continue
        if i18n._lookup(catalog, text.strip()) is None:
            found.setdefault(text, where)
    return found


def test_everything_said_has_a_swahili_wording():
    assert not missing(), "\n".join(f"{where}  {text!r}" for text, where in missing().items())
