"""Keys and passwords of outside services, kept in the SecretStore.

They used to be plain-text lines in ``zirp.env``, and every change copied the
old file to ``zirp.env.bak``, so a replaced key stayed on the disk. Each one now
has a fixed reference (``payment:clickpesa_api_key``); the file never holds it.

* ``load``    puts the stored values into ``settings`` when a service starts;
* ``migrate`` moves values an older version left in ``zirp.env`` (Site Service);
* ``save``    is called by ``env_tool.write_env``, the one writer of that file,
  so the screens and the ``env`` command cannot store a secret anywhere else.

A value in the service's own process environment still wins, as before.
``SMARTPARK_SECRETS_BACKEND=db`` only concerns camera passwords: it has no
place for these, so the platform's own store is used.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Any

from app.infrastructure.secrets import SecretStore, SecretStoreError

log = logging.getLogger("smartpark")

KINDS: dict[str, str] = {
    "clickpesa_api_key": "payment",
    "clickpesa_checksum_key": "payment",
    "mobile_money_webhook_secret": "payment",
    "flutterwave_secret_key": "payment",
    "flutterwave_secret_hash": "payment",
    "alerts_resend_api_key": "alerts",
    "alerts_smtp_password": "alerts",
    "alerts_sms_custom_token": "alerts",
    "alerts_africastalking_api_key": "alerts",
    "alerts_webhook_secret": "alerts",
    "gemini_api_key": "ai",
    "default_camera_password": "camera",
}
_PREFIX = "SMARTPARK_"
_ASSIGNMENT = re.compile(r"^(\s*(?:#\s*)?(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*?)\s*$")
_URL_LOGIN = re.compile(r"://[^/\s:@]*:[^@\s]+@")


def ref(name: str) -> str:
    return f"{KINDS[name]}:{name}"


def _name_of(key: str) -> str:
    key = key.upper()
    name = key[len(_PREFIX):].lower() if key.startswith(_PREFIX) else ""
    return name if name in KINDS else ""


def _store() -> SecretStore:
    from app.infrastructure import secrets as backend

    store = backend.secret_store()
    if store.backend != "db":
        return store
    return backend.DPAPISecretStore() if os.name == "nt" else backend.FileSecretStore()


def read(name: str) -> str | None:
    """The stored value, or None when there is none (or it can't be read)."""
    try:
        store = _store()
        if not store.exists(ref(name)):
            return None
        value = store.get(ref(name))
    except (SecretStoreError, OSError, ValueError) as exc:
        log.error("the stored %s could not be read (%s); enter it again on the settings screen", name, type(exc).__name__)
        return None
    from app.services.redaction import register_secret

    register_secret(value)
    return value


def save(name: str, value: str | None) -> None:
    """Store a value, or forget it (None or empty). Raises OSError when it can't be kept."""
    store = _store()
    try:
        if value is None or value == "":
            store.delete(ref(name))
            return
        store.put(ref(name), value)
        kept = store.get(ref(name))
    except SecretStoreError as exc:
        raise OSError(f"{name} could not be stored") from exc
    if kept != value:
        raise OSError(f"{name} could not be read back after storing it")
    from app.services.redaction import register_secret

    register_secret(value)


def load(target: Any = None) -> list[str]:
    """Put every stored value into *target* (the running settings). Returns the names."""
    if target is None:
        from app.config import settings as target
    loaded = []
    for name in KINDS:
        if _PREFIX + name.upper() in os.environ:
            continue
        value = read(name)
        if value is not None:
            setattr(target, name, value)
            loaded.append(name)
    return loaded


def fingerprint(value: str | None) -> str:
    """Tells two values apart without showing either: the end of a SHA-256."""
    value = str(value or "")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[-4:] if value else ""


# ---------------------------------------------------------------- the file --
def without_secrets(text: str) -> str:
    """An env file's text with every secret value blanked, commented-out ones too."""
    from app.env_tool import is_secret

    lines = []
    for line in text.splitlines():
        match = _ASSIGNMENT.match(line)
        if match and match.group(4):
            key = match.group(2).upper()
            field = key[len(_PREFIX):].lower() if key.startswith(_PREFIX) else ""
            if _name_of(key) or (field and is_secret(field)) or _URL_LOGIN.search(match.group(4)):
                line = "".join(match.group(1, 2, 3))
        lines.append(line)
    return "\n".join(lines) + ("\n" if lines else "")


def _rewrite(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def clean_backup(path: Path) -> bool:
    """Blank secrets in the ``.bak`` an older version left beside *path*."""
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        return False
    before = backup.read_text(encoding="utf-8-sig")
    after = without_secrets(before)
    if after.splitlines() == before.splitlines():
        return False
    _rewrite(backup, after)
    return True


def migrate(env_path: str | Path | None = None) -> list[str]:
    """Move plain-text values out of ``zirp.env``. Safe to run at every start.

    A line in the file wins over a stored value: somebody typed it after the
    last start. Each value is stored and read back before its line goes, so an
    interrupted move loses nothing.
    """
    from app.env_tool import env_file_path, read_env, write_env

    path = env_file_path(env_path)
    found = {key: value for key, value in read_env(path).items() if _name_of(key)}
    if found:
        # An empty line in the file is a template's placeholder, not a wish to forget a key.
        write_env(path, {key: value for key, value in found.items() if value}, drop=[k for k, v in found.items() if not v])
    if path.exists():
        # Commented-out keys are plain text too.
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        cleaned = []
        for line in lines:
            match = _ASSIGNMENT.match(line)
            hidden = match and match.group(1).lstrip().startswith("#") and match.group(4) and _name_of(match.group(2))
            cleaned.append("".join(match.group(1, 2, 3)) if hidden else line)
        if cleaned != lines:
            _rewrite(path, "\n".join(cleaned) + "\n")
    clean_backup(path)
    return sorted(_name_of(key) for key, value in found.items() if value)


def start(service: str, *, move: bool = False) -> None:
    """Called once by each service. Never raises: a lost key must not stop a lane."""
    if move:
        try:
            moved = migrate()
            if moved:
                log.info("%s: moved from zirp.env to the secret store: %s", service, ", ".join(moved))
        except Exception as exc:
            log.error("%s: keys could not be moved out of zirp.env (%s); they still work from there", service, type(exc).__name__)
    try:
        load()
    except Exception as exc:
        log.error("%s: stored keys could not be loaded (%s)", service, type(exc).__name__)
