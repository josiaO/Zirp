"""The rule for people's passwords: at least 10 characters, and not one that is guessed first.

Used wherever a person's password is set. Machine credentials are generated
and do not pass through here.
"""

from __future__ import annotations

import re

MIN_LENGTH = 10

_LOOKALIKES = str.maketrans("@4031!$57", "aaoeiisst")
# Words that open most guessing lists, alone or with numbers and signs around
# them, plus the ones people here would try: the product, the trade, the place.
_COMMON = frozenset("""
password passwords passcode passw admin administrator adminadmin root superuser user username guest login welcome
letmein changeme default secret master monkey dragon football baseball basketball superman batman sunshine princess
iloveyou trustno whatever starwars computer internet samsung michael jordan jennifer liverpool arsenal chelsea manchester
qwerty qwertyuiop qwertyui qwert asdfghjkl asdfgh asdf zxcvbnm zxcvbn qazwsx qazwsxedc qweasd qweasdzxc
abcdef abcdefgh abcdefghij abcabc abcd test testing tester temp temporary
zirp zirpparking smartpark smartparkedge parking carpark parkinglot gate kiosk cashier operator supervisor camera hikvision dahua
karibu nenosiri jambo habari tanzania daressalaam dar arusha dodoma mwanza zanzibar kilimanjaro serengeti simba yanga mungu
""".split())


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", text)


def _repeats(text: str) -> bool:
    """One character or a short piece over and over: aaaaaaaaaa, abababab, passwordpassword."""
    return text in (text + text)[1:-1]


def problem(password: str, *, username: str = "") -> str:
    """Why this password can't be used, in words for the person typing it; empty when it is fine."""
    password = str(password or "")
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    lower = password.lower()
    if not _letters(lower):
        return "Don't use only numbers or signs. Three or four unrelated words are easy to remember."
    if _repeats(lower) or len(set(lower)) < 5:
        return "This password repeats itself. Three or four unrelated words are easy to remember."
    name = re.sub(r"[^a-z0-9]", "", str(username or "").lower())
    if len(name) >= 3 and name in re.sub(r"[^a-z0-9]", "", lower):
        return "Don't use the user name in the password."
    # P@ssw0rd2026! is still "password": numbers around the word come off
    # before the signs and digits inside it are read as letters.
    core = re.sub(r"^[\d\W_]+|[\d\W_]+$", "", lower)
    if _letters(lower) in _COMMON or _letters(core.translate(_LOOKALIKES)) in _COMMON:
        return "This password is one of the first that would be guessed. Three or four unrelated words are easy to remember."
    return ""


def check(password: str, *, username: str = "") -> None:
    reason = problem(password, username=username)
    if reason:
        raise ValueError(reason)
