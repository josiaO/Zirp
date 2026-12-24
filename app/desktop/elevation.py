"""Run the setup wizard with Windows administrator rights where it needs them.

On a Site Server or an Edge Node the site's secrets (database password, payment
keys, camera passwords) live in ``%ProgramData%\\SmartParkEdge\\secrets`` and
``config``, which ``zirpctl`` restricts to SYSTEM and Administrators. The
desktop itself never needs them: it talks to the Site Service over HTTP. Only
the setup wizard writes and re-reads them, so on those roles the desktop starts
the wizard in a separate, elevated copy of itself (one UAC prompt) and waits.

Operator Workstations and kiosks keep no site secrets and are never elevated:
their users are usually not administrators.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

SETUP_FLAG = "--setup"
ROLE_LOCK_FLAG = "--role-lock"

# Installer roles (HKLM\SOFTWARE\Zirp\Role, install\role.json) that run services
# and so hold site secrets.
ROLES_WITH_SECRETS = frozenset({"COMBINED", "SERVER", "EDGE"})

ERROR_CANCELLED = 1223


class ElevationRefused(RuntimeError):
    """The administrator-rights prompt was cancelled or could not be shown."""


def installer_role() -> str:
    return str(os.environ.get("SMARTPARK_INSTALLER_ROLE") or "").strip().upper()


def is_elevated() -> bool:
    if os.name != "nt":
        return True
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def setup_needs_elevation(role: str | None = None, *, elevated: bool | None = None) -> bool:
    """True when this PC's wizard must run elevated: Windows, a role with secrets, not admin yet."""
    if os.name != "nt" and role is None:
        return False
    role = installer_role() if role is None else str(role or "").strip().upper()
    if role not in ROLES_WITH_SECRETS:
        return False
    return not (is_elevated() if elevated is None else elevated)


def setup_arguments(role_lock: str | None) -> list[str]:
    args = ["-m", "app.desktop.launch", SETUP_FLAG]
    if role_lock:
        args += [ROLE_LOCK_FLAG, str(role_lock).strip().upper()]
    return args


def parse_setup_arguments(argv: list[str]) -> tuple[bool, str]:
    """(setup mode?, role lock) from a command line."""
    if SETUP_FLAG not in argv:
        return False, ""
    role_lock = ""
    if ROLE_LOCK_FLAG in argv:
        index = argv.index(ROLE_LOCK_FLAG)
        if index + 1 < len(argv):
            role_lock = argv[index + 1].strip().upper()
    return True, role_lock


def _quote(argument: str) -> str:
    if not argument or any(ch in argument for ch in ' \t"'):
        return '"' + argument.replace('"', '\\"') + '"'
    return argument


def run_elevated_setup(role_lock: str | None, *, root: Path | None = None, pump=None) -> bool:  # pragma: no cover - Windows UAC
    """Start the wizard elevated and wait. True when it was completed (Finish)."""
    executable = Path(sys.executable)
    windowed = executable.with_name("pythonw.exe")
    if windowed.is_file():
        executable = windowed
    return _run_elevated(executable, setup_arguments(role_lock), root or Path(__file__).resolve().parents[2], pump=pump) == 0


def zirpctl_path() -> Path | None:
    """The installed zirpctl.ps1 beside this release (``<Zirp>\\versions\\<version>``), or None on a source copy."""
    release = Path(__file__).resolve().parents[2]
    if release.parent.name.lower() != "versions":
        return None
    script = release.parent.parent / "bin" / "zirpctl.ps1"
    return script if script.is_file() else None


def run_zirpctl(arguments: list[str], *, pump=None) -> int:  # pragma: no cover - Windows UAC
    """Run the installed zirpctl with administrator rights, hidden, and wait. Its exit code."""
    script = zirpctl_path()
    if script is None:
        raise ElevationRefused("This copy of Zirp was not installed with the Zirp installer.")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return _run_elevated(powershell, ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *arguments],
                         script.parent, show=0, pump=pump)


def _run_elevated(executable: Path, arguments: list[str], directory: Path, *, show: int = 1, pump=None) -> int:  # pragma: no cover
    """Start a program through the Windows administrator prompt and wait for its exit code.

    ``pump`` is called while waiting (the caller's Qt event processing), so the
    desktop does not look frozen behind the prompt and the program.
    """
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = str(executable)
    info.lpParameters = " ".join(_quote(a) for a in arguments)
    info.lpDirectory = str(directory)
    info.nShow = show
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = kernel32.GetLastError()
        if error == ERROR_CANCELLED:
            raise ElevationRefused("The administrator-rights prompt was cancelled.")
        raise ElevationRefused(f"Windows could not start it with administrator rights (error {error}).")
    if not info.hProcess:
        raise ElevationRefused("Windows did not return the started process.")
    try:
        WAIT_TIMEOUT = 0x102
        while kernel32.WaitForSingleObject(info.hProcess, 100) == WAIT_TIMEOUT:
            if pump is not None:
                pump()
            else:
                time.sleep(0.1)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


ELEVATION_REFUSED_TEXT = (
    "Setting up this computer changes the site's protected settings (database password, payment keys), "
    "so Windows must allow it as an administrator. Run Zirp again and answer Yes, or ask someone with an "
    "administrator account on this computer to do it."
)
