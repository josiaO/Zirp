"""When the site database was last backed up, where copies go, and what needs attention.

The nightly backup itself is made by the "Zirp Nightly Backup" task (zirpctl
backup -Daily). ``run_due`` is the Site Service's part: copy the newest one to
another disk or computer and send the cloud copy when they are due.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import SiteSetting, User
from app.services.database_dump import SCRIPT_SUFFIX, backup_files, dump_suffix, dump_to_file

log = logging.getLogger("smartpark.backup")

BACKUP_KEY = "backup"
STALE_AFTER = timedelta(hours=36)          # one night missed is still seen the next day
RETRY_AFTER = timedelta(hours=1)
TEST_EVERY = timedelta(days=30)
CLOUD_TOKEN, SHARE_PASSWORD = "backup:cloud-token", "backup:share-password"
TEMP_PREFIX = "zirp-backup-"
CLOUD_TIMEOUT = 120      # seconds without any progress, not for the whole upload


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def default_backup_settings() -> dict[str, Any]:
    return {
        "reminder_days": 7,
        "last_offline_at": None,
        "snooze_until": None,
        "cloud_enabled": False,
        "cloud_url": "",
        "cloud_interval_hours": 24,
        "last_cloud_at": None,
        "last_cloud_ok": None,
        "last_cloud_error": "",
        "last_cloud_try_at": None,
        "copy_enabled": False,
        "copy_folder": "",
        "copy_user": "",
        "last_copy_at": None,
        "last_copy_name": "",
        "last_copy_error": "",
        "last_copy_try_at": None,
        "last_test_at": None,
        "last_test_ok": None,          # None: could not be tried
        "last_test_name": "",
        "last_test_message": "",
    }


def backup_settings(db: Session) -> dict[str, Any]:
    row = db.get(SiteSetting, BACKUP_KEY)
    current = default_backup_settings()
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    current.update({k: v for k, v in stored.items() if k in current or k == "cloud_token"})
    if current["last_cloud_ok"] is False and current["last_cloud_try_at"] is None:
        # Earlier versions wrote a failed try down as the last cloud backup.
        current["last_cloud_try_at"], current["last_cloud_at"] = current["last_cloud_at"], None
    return current


def _secret_store():
    from app.services.integration_secrets import _store

    return _store()


def _read_secret(ref: str) -> str:
    try:
        store = _secret_store()
        return store.get(ref) if store.exists(ref) else ""
    except Exception as exc:
        log.error("%s could not be read (%s); enter it again under Reports, Backup", ref, type(exc).__name__)
        return ""


def _keep_secret(ref: str, value: str) -> None:
    store = _secret_store()
    if value:
        store.put(ref, value)
    else:
        store.delete(ref)


def _cloud_token(cfg: dict[str, Any]) -> str:
    # In the settings row only on a site that has not saved anything here since the update.
    return str(cfg.get("cloud_token") or "") or _read_secret(CLOUD_TOKEN)


def _write(db: Session, changes: dict[str, Any]) -> dict[str, Any]:
    """Change some keys of the stored settings; the others stay as they are now."""
    current = {**backup_settings(db), **changes}
    if current.get("cloud_token"):         # out of the database, and so out of every backup of it
        _keep_secret(CLOUD_TOKEN, str(current["cloud_token"]))
    current.pop("cloud_token", None)
    row = db.get(SiteSetting, BACKUP_KEY)
    if row is None:
        db.add(SiteSetting(key=BACKUP_KEY, value=current))
    else:
        row.value = current
    db.commit()
    return current


def save_backup_settings(db: Session, updates: dict[str, Any]) -> dict[str, Any]:
    current = backup_settings(db)
    for key in ("reminder_days", "cloud_interval_hours"):
        if updates.get(key) is None:
            continue
        number = int(updates[key])
        if number < 1:
            raise ValueError(f"{key.replace('_', ' ')} must be at least 1")
        current[key] = number
    if updates.get("cloud_enabled") is not None:
        current["cloud_enabled"] = bool(updates["cloud_enabled"])
    if updates.get("cloud_url") is not None:
        url = str(updates["cloud_url"] or "").strip()
        if url and not url.startswith("https://"):
            raise ValueError("Cloud backup address must use https://")
        if url and url != current["cloud_url"]:
            from app.services import outbound

            outbound.check_when_saving(url)
        current["cloud_url"] = url
    if updates.get("cloud_token") is not None:
        current.pop("cloud_token", None)
        _keep_secret(CLOUD_TOKEN, str(updates["cloud_token"]))
    if updates.get("snooze_until") is not None:
        current["snooze_until"] = updates["snooze_until"]
    if updates.get("copy_folder") is not None:
        from app.services.backup_copy import check_folder

        folder = check_folder(updates["copy_folder"], settings.data_dir)
        if folder != current["copy_folder"]:
            current.update(copy_folder=folder, last_copy_name="", last_copy_error="", last_copy_try_at=None)
    if updates.get("copy_user") is not None:
        current["copy_user"] = str(updates["copy_user"]).strip()[:200]
    if updates.get("copy_password") is not None:
        _keep_secret(SHARE_PASSWORD, str(updates["copy_password"]))
        current["last_copy_try_at"] = None
    if updates.get("copy_enabled") is not None:
        current["copy_enabled"] = bool(updates["copy_enabled"])
    if current["copy_enabled"] and not current["copy_folder"]:
        raise ValueError("Set the folder for the copies first")
    return _write(db, current)


def changes_a_destination(db: Session, updates: dict[str, Any]) -> bool:
    """Would the whole site database go somewhere new, or with another login?"""
    current = backup_settings(db)
    return any(updates.get(key) not in (None, "", current.get(key)) for key in
               ("cloud_url", "cloud_token", "copy_folder", "copy_user", "copy_password"))


def nightly_backups() -> list[Path]:
    """Newest first. None also when the folder cannot be read: it is for the services and administrators only."""
    return backup_files(Path(settings.data_dir) / "backups" / "daily")


def last_nightly() -> datetime | None:
    """When the newest copy of the "Zirp Nightly Backup" task (zirpctl backup -Daily) was finished."""
    files = nightly_backups()
    try:
        return datetime.fromtimestamp(files[0].stat().st_mtime, timezone.utc) if files else None
    except OSError:
        return None


def _warnings(db: Session, cfg: dict[str, Any], moment: datetime) -> tuple[datetime | None, list[str]]:
    """When the last good backup was made, and what a person must know. Never hidden by "Remind me tomorrow"."""
    from app.services.node_scope import is_processing_node

    if is_processing_node():       # the Site Server keeps the backups
        return None, []
    times = [last_nightly(), _parse(cfg.get("last_offline_at")), _parse(cfg.get("last_cloud_at"))]
    good = max((when for when in times if when), default=None)
    found = []
    if good is None:
        first = db.scalar(select(func.min(User.created_at)))
        if first is not None and first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        if first is not None and moment - first > STALE_AFTER:
            found.append("There is no backup of this site yet. Zirp makes one every night at 02:30: is the Site Server on at night?")
    elif moment - good > STALE_AFTER:
        found.append(f"The last good backup is {_age(moment - good)} old. Zirp makes one every night at 02:30: "
                     "is the Site Server on, and is there room on its disk?")
    if cfg.get("last_test_ok") is False:
        found.append(f"The backup {cfg.get('last_test_name') or ''} could not be restored in a test. "
                     "Make a new one now, and keep the older ones.".replace("  ", " "))
    if cfg.get("copy_enabled") and cfg.get("last_copy_error"):
        last = _parse(cfg.get("last_copy_at"))
        if last is None or moment - last > STALE_AFTER:
            found.append(f"The backup is not being copied to another place: {cfg['last_copy_error']}")
    return good, found


def _age(span: timedelta) -> str:
    hours = int(span.total_seconds() // 3600)
    return f"{hours} hours" if hours < 72 else f"{hours // 24} days"


def public_backup_status(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    cfg = backup_settings(db)
    moment = now or _now()
    last_off = _parse(cfg.get("last_offline_at"))
    snooze = _parse(cfg.get("snooze_until"))
    reminder_days = int(cfg.get("reminder_days") or 7)
    due_at = (last_off + timedelta(days=reminder_days)) if last_off else moment
    snoozed = bool(snooze and snooze > moment)
    offline_due = (not snoozed) and (last_off is None or moment >= due_at)
    if last_off is None:
        offline_message = "No offline backup has been saved on this computer yet."
    elif offline_due:
        offline_message = f"The last offline backup was {last_off.date().isoformat()}. Save a new copy."
    else:
        offline_message = f"Offline backup is up to date (last saved {last_off.date().isoformat()})."

    last_cloud = _parse(cfg.get("last_cloud_at"))
    interval = int(cfg.get("cloud_interval_hours") or 24)
    cloud_due = bool(cfg.get("cloud_enabled") and cfg.get("cloud_url")) and (
        last_cloud is None or moment >= last_cloud + timedelta(hours=interval)
    )
    good, warnings = _warnings(db, cfg, moment)
    return {
        "file_type": dump_suffix(db.get_bind()).lstrip("."),
        "reminder_days": reminder_days,
        "last_offline_at": cfg.get("last_offline_at"),
        "offline_due": offline_due,
        "offline_message": offline_message,
        "cloud_enabled": bool(cfg.get("cloud_enabled")),
        "cloud_url": cfg.get("cloud_url") or "",
        "cloud_token_set": bool(_cloud_token(cfg)),
        "cloud_interval_hours": interval,
        "last_cloud_at": cfg.get("last_cloud_at"),
        "last_cloud_ok": cfg.get("last_cloud_ok"),
        "last_cloud_error": cfg.get("last_cloud_error") or "",
        "cloud_due": cloud_due,
        "last_good_at": _iso(good),
        "warnings": warnings,
        "copy_enabled": bool(cfg.get("copy_enabled")),
        "copy_folder": cfg.get("copy_folder") or "",
        "copy_user": cfg.get("copy_user") or "",
        "copy_password_set": bool(_read_secret(SHARE_PASSWORD)),
        "last_copy_at": cfg.get("last_copy_at"),
        "last_copy_error": cfg.get("last_copy_error") or "",
        "last_test_at": cfg.get("last_test_at"),
        "last_test_ok": cfg.get("last_test_ok"),
        "last_test_message": cfg.get("last_test_message") or "",
        "cloud_message": (
            "Cloud backup is due." if cloud_due
            else ("Cloud backup is scheduled." if cfg.get("cloud_enabled") and cfg.get("cloud_url")
                  else "Cloud backup is off until you add an address.")
        ),
    }


def mark_offline_saved(db: Session) -> dict[str, Any]:
    _write(db, {"last_offline_at": _iso(_now()), "snooze_until": None})
    return public_backup_status(db)


def snooze_offline_reminder(db: Session, *, hours: int = 24) -> dict[str, Any]:
    until = _iso(_now() + timedelta(hours=max(1, hours)))
    save_backup_settings(db, {"snooze_until": until})
    return public_backup_status(db)


@contextmanager
def temporary_dump(db: Session) -> Iterator[Path]:
    """A backup that is gone when the caller is done with it."""
    folder = _new_dump_folder()
    try:
        yield dump_to_file(db, folder / backup_filename(db))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _new_dump_folder() -> Path:
    base = Path(tempfile.gettempdir())
    for left in base.glob(f"{TEMP_PREFIX}*"):      # a copy that a stopped service could not remove
        try:
            if time.time() - left.stat().st_mtime > 86400:
                shutil.rmtree(left, ignore_errors=True)
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The backup and its token go to the address that was typed, nowhere else."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def _send_to_cloud(dump: Path, url: str, token: str) -> None:
    from app.services import outbound

    outbound.check(url)
    with open(dump, "rb") as body:
        # Sent from the disk as it is read; the size is known, so no chunking.
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", content_type(dump))
        request.add_header("Content-Length", str(dump.stat().st_size))
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=CLOUD_TIMEOUT) as response:
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            status = exc.code
    if not 200 <= status < 300:
        raise RuntimeError(f"Cloud backup returned {status}")


def push_cloud_backup(db: Session) -> dict[str, Any]:
    from app.services.redaction import redact_text

    cfg = backup_settings(db)
    url = str(cfg.get("cloud_url") or "").strip()
    if not cfg.get("cloud_enabled") or not url:
        raise ValueError("Turn on cloud backup and set an address first")
    # Written down before the work: a service that is stopped half way does not start over at once.
    _write(db, {"last_cloud_try_at": _iso(_now())})
    error = ""
    try:
        with temporary_dump(db) as dump:
            _send_to_cloud(dump, url, _cloud_token(cfg))
    except Exception as exc:
        error = redact_text(str(exc))[:300] or "Cloud backup failed"
    now = _iso(_now())
    _write(db, {"last_cloud_ok": not error, "last_cloud_error": error, "last_cloud_try_at": now,
                **({} if error else {"last_cloud_at": now})})
    if error:
        raise RuntimeError(error)
    return {**public_backup_status(db), "ok": True}


def copy_newest(db: Session) -> dict[str, Any]:
    """Copy the newest nightly backup to the other place now. Raises when it did not work."""
    from app.services.backup_copy import CopyFailed, copy_backup

    cfg = backup_settings(db)
    if not cfg.get("copy_enabled") or not cfg.get("copy_folder"):
        raise ValueError("Turn on the copy and set a folder first")
    files = nightly_backups()
    if not files:
        raise ValueError("There is no nightly backup on this computer yet. The first one is made at 02:30.")
    _write(db, {"last_copy_try_at": _iso(_now())})
    try:
        copy_backup(files[0], cfg["copy_folder"], cfg.get("copy_user") or "", _read_secret(SHARE_PASSWORD))
    except CopyFailed as exc:
        _write(db, {"last_copy_error": str(exc)[:300], "last_copy_try_at": _iso(_now())})
        raise
    _write(db, {"last_copy_at": _iso(_now()), "last_copy_name": files[0].name, "last_copy_error": ""})
    return {**public_backup_status(db), "ok": True}


def _may_try(last_try: str | None, moment: datetime) -> bool:
    when = _parse(last_try)
    # A try "in the future" (the clock was set back) must not hold it up.
    return when is None or not timedelta(0) <= moment - when < RETRY_AFTER


def run_due(db: Session, *, now: datetime | None = None) -> list[str]:
    """Do what is due; one that fails is tried again in an hour. Returns what was done."""
    moment = now or _now()
    cfg = backup_settings(db)
    done = []
    files = nightly_backups() if cfg.get("copy_enabled") and cfg.get("copy_folder") else []
    if files and files[0].name != cfg.get("last_copy_name") and _may_try(cfg.get("last_copy_try_at"), moment):
        try:
            copy_newest(db)
            done.append("copy")
        except Exception as exc:
            db.rollback()
            log.warning("BACKUP copy failed: %s", exc)
    if cfg.get("cloud_enabled") and cfg.get("cloud_url") and _may_try(cfg.get("last_cloud_try_at"), moment):
        last = _parse(cfg.get("last_cloud_at"))
        if last is None or moment >= last + timedelta(hours=int(cfg.get("cloud_interval_hours") or 24)):
            try:
                push_cloud_backup(db)
                done.append("cloud")
            except Exception as exc:
                db.rollback()
                log.warning("BACKUP cloud copy failed: %s", exc)
    return done


async def due_loop(interval: float = 300.0) -> None:
    import asyncio

    from app.db import SessionLocal

    def work() -> None:
        with SessionLocal() as db:
            run_due(db)

    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(work)
        except Exception as exc:       # the database is away: the next round tries again
            log.warning("BACKUP check failed: %s", type(exc).__name__)


def restore_test_due(db: Session, *, now: datetime | None = None) -> bool:
    cfg = backup_settings(db)
    last = _parse(cfg.get("last_test_at"))
    return cfg.get("last_test_ok") is not True or last is None or (now or _now()) - last >= TEST_EVERY


def run_restore_test(db: Session, backup: Path) -> dict[str, Any]:
    """Restore a backup into a scratch database and write down how it went."""
    from app.services.backup_check import BackupCheckError, check_backup
    from app.services.redaction import redact_text

    try:
        found = check_backup(backup)
        ok, message = True, f"Restored in a test: {found['visits']} visits and {found['payments']} payments."
    except BackupCheckError as exc:
        ok, message = False, redact_text(str(exc))[:400]
    except Exception as exc:           # no room, no PostgreSQL programs here: says nothing about the backup
        ok, message = None, f"Could not be tested: {redact_text(str(exc))[:300]}"
    _write(db, {"last_test_at": _iso(_now()), "last_test_ok": ok, "last_test_name": backup.name, "last_test_message": message})
    return {"ok": ok, "message": message}


def backup_filename(db: Session, now: datetime | None = None) -> str:
    stamp = (now or _now()).strftime("%Y%m%d-%H%M")
    return f"smartpark-backup-{stamp}{dump_suffix(db.get_bind())}"


def content_type(path: Path) -> str:
    return "application/sql" if path.suffix == SCRIPT_SUFFIX else "application/octet-stream"
