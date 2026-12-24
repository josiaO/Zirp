"""The nightly backup, copied to another disk or another computer.

The Site Service looks every few minutes whether the newest nightly backup is
already there. A share that is switched off is tried again every hour, so a
copy is late, not lost. Only files that Zirp itself put there are ever removed.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.services.database_dump import backup_files

COPIES_KEPT = 14
OURS = re.compile(r"^zirp-\d{8}-\d{6}-[\w-]+\.(dump|sql)$")
_SHARE = re.compile(r"^\\\\([^\\/:*?\"<>|]+)\\([^\\/:*?\"<>|]+)(\\[^:*?\"<>|]*)?$")
_ALREADY_CONNECTED = {85, 1219}     # this computer already uses that share, with this or another login


class CopyFailed(RuntimeError):
    """For the person who set the folder; never with a password in it."""


def check_folder(text: str, data_dir: Path) -> str:
    """The folder as it will be used. ValueError when a copy there would not help."""
    folder = str(text or "").strip().rstrip("/")
    if not folder:
        return ""
    if folder.startswith("//"):
        folder = folder.replace("/", "\\")
    if folder.startswith("\\\\"):
        if folder.startswith(("\\\\.\\", "\\\\?\\")) or ".." in folder.split("\\") or not _SHARE.match(folder):
            raise ValueError(r"Write a network folder as \\computer\share or \\computer\share\folder")
        if folder[2:].split("\\", 1)[0].lower() in {"localhost", "127.0.0.1", os.environ.get("COMPUTERNAME", "").lower() or "localhost"}:
            raise ValueError("That is this computer. Choose a folder on another computer or another disk.")
        return folder.rstrip("\\")
    path = Path(folder)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(r"Write the whole path, for example E:\Zirp backups or \\computer\share\folder")
    if os.name == "nt" and path.drive.lower() == Path(data_dir).absolute().drive.lower():
        raise ValueError(f"{path.drive} is the disk Zirp already keeps its backups on. Choose another disk or another computer.")
    return str(path)


def _share_root(folder: str) -> str:
    found = _SHARE.match(folder)
    return f"\\\\{found.group(1)}\\{found.group(2)}" if found else ""


@contextmanager
def signed_in(folder: str, user: str, password: str) -> Iterator[None]:
    """Sign in to the share for as long as the copy takes.

    Through Windows itself, not ``net use``: a command line shows its password
    to everybody on the computer.
    """
    root = _share_root(folder)
    if os.name != "nt" or not root or not user:
        yield
        return
    import ctypes
    from ctypes import wintypes

    class NetResource(ctypes.Structure):
        _fields_ = [("dwScope", wintypes.DWORD), ("dwType", wintypes.DWORD), ("dwDisplayType", wintypes.DWORD),
                    ("dwUsage", wintypes.DWORD), ("lpLocalName", wintypes.LPWSTR), ("lpRemoteName", wintypes.LPWSTR),
                    ("lpComment", wintypes.LPWSTR), ("lpProvider", wintypes.LPWSTR)]

    mpr = ctypes.WinDLL("mpr", use_last_error=True)
    wanted = NetResource(dwType=1, lpRemoteName=root)     # 1: a disk
    code = mpr.WNetAddConnection2W(ctypes.byref(wanted), password, user, 4)     # 4: only until sign-out
    if code and code not in _ALREADY_CONNECTED:
        raise CopyFailed(f"{root} did not accept the sign-in: {ctypes.FormatError(code).strip()}")
    try:
        yield
    finally:
        if not code:
            mpr.WNetCancelConnection2W(root, 0, False)


def _digest(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def copy_file(source: Path, folder: str) -> Path:
    """Copy, read it back, and only then give it its name. Then drop our own oldest copies."""
    target_dir = Path(folder)
    target = target_dir / f"zirp-{source.name}"
    partial = target.with_name(target.name + ".partial")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(target_dir).free < source.stat().st_size + 50 * 1024**2:
            raise CopyFailed(f"{folder} is full.")
        try:
            shutil.copyfile(source, partial)
            if _digest(partial) != _digest(source):
                raise CopyFailed(f"The copy in {folder} is not the same as the backup.")
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        about = Path(f"{source}.json")
        if about.is_file():
            shutil.copyfile(about, f"{target}.json")
    except OSError as exc:
        raise CopyFailed(f"{folder} cannot be used: {exc.strerror or type(exc).__name__}") from exc
    for old in [path for path in backup_files(target_dir) if OURS.match(path.name)][COPIES_KEPT:]:
        for path in (old, Path(f"{old}.json")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
    return target


def copy_backup(source: Path, folder: str, user: str = "", password: str = "") -> Path:
    with signed_in(folder, user, password):
        return copy_file(source, folder)
