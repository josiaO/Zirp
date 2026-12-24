"""Installed Windows entry with role-aware server/client startup."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import traceback
import urllib.request

from app.branding import PRODUCT_NAME

log = logging.getLogger("smartpark.desktop")


# First startup can include Alembic migrations, database bootstrap and an
# offline FastALPR model warm-up.  Twelve seconds is enough for a warm dev
# process, but routinely too short for a Windows USB installation.
SITE_SERVICE_START_TIMEOUT_SECONDS = 90.0
_site_service_process: subprocess.Popen | None = None


def install_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    here = Path(__file__).resolve()
    # app/desktop/launch.py -> install root. python64/python.exe -> parent.
    if here.parent.name == "desktop":
        return here.parents[2]
    return Path(sys.executable).resolve().parent.parent


def _prepend_path(*folders: Path) -> None:
    parts = [str(p) for p in folders if p and p.is_dir()]
    if not parts:
        return
    current = os.environ.get("PATH", "")
    os.environ["PATH"] = os.pathsep.join(parts + [current]) if current else os.pathsep.join(parts)
    if os.name == "nt":
        add = getattr(os, "add_dll_directory", None)
        if add:
            for folder in parts:
                try:
                    add(folder)
                except OSError as exc:
                    log.info("Folder not added for libraries: %s", exc)


def _prepare_env(root: Path) -> None:
    os.chdir(root)
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    os.environ["PYTHONPATH"] = str(root)
    os.environ["SMARTPARK_HOME"] = str(root)
    vendor = root / "vendor"
    py64 = root / "python64"
    site = py64 / "Lib" / "site-packages"
    pyside = site / "PySide6"
    shiboken = site / "shiboken6"
    plugins = pyside / "plugins"
    platforms = plugins / "platforms"
    _prepend_path(py64, py64 / "Scripts", pyside, shiboken, vendor)
    if vendor.is_dir():
        os.environ["SMARTPARK_HVX_VENDOR_DIR"] = str(vendor)
    if plugins.is_dir():
        os.environ["QT_PLUGIN_PATH"] = str(plugins)
    if platforms.is_dir():
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(platforms)
    _apply_installed_role()


def installed_role_path() -> Path:
    base = Path(os.environ.get("PROGRAMDATA") or Path.home()) if os.name == "nt" else Path.home()
    return base / "SmartParkEdge" / "install" / "role.json"


def _apply_installed_role() -> None:
    """Role and station chosen in the Windows installer (written by zirpctl).

    Shortcuts start pythonw directly, so the installer's choice is read here.
    Explicit environment variables still win.

    Windows PowerShell 5.1 writes UTF-8 files with a byte-order mark; read
    with utf-8-sig so such a file is not silently ignored (it was, and the
    wizard then offered Site Server on a PC installed as an Edge Node).
    """
    import json

    try:
        data = json.loads(installed_role_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for key, env in (("deployment_role", "SMARTPARK_ROLE_LOCKED"), ("station", "SMARTPARK_STATION"),
                     ("installer_role", "SMARTPARK_INSTALLER_ROLE"),
                     ("deployment_profile", "SMARTPARK_DEPLOYMENT_PROFILE")):
        value = str(data.get(key) or "").strip()
        if value and not os.environ.get(env):
            os.environ[env] = value


def _log_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("PROGRAMDATA") or Path.home()) / "SmartParkEdge" / "logs"
    else:
        base = Path.home() / ".local" / "share" / "smartpark-edge" / "logs"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start_hvx_host(root: Path) -> None:
    """Start the 32-bit NetSDK sidecar. No-op outside Windows (DLL is PE32 only)."""
    if os.name != "nt":
        return
    if _port_open(8765):
        return
    py32 = root / "python32" / "python.exe"
    host = root / "tools" / "hvx_sdk_host" / "hvx_host.py"
    if not py32.is_file() or not host.is_file():
        return
    env = os.environ.copy()
    vendor = root / "vendor"
    if vendor.is_dir():
        env["SMARTPARK_HVX_VENDOR_DIR"] = str(vendor)
        env["PATH"] = str(vendor) + os.pathsep + env.get("PATH", "")
    subprocess.Popen(
        [str(py32), str(host)],
        cwd=str(host.parent),
        env=env,
        creationflags=0x08000000,  # CREATE_NO_WINDOW
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _site_service_launch_tail() -> str:
    try:
        path = _log_dir() / "site-service-launch.log"
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        useful = [line.strip() for line in lines if line.strip()]
        if useful:
            return " Last output: " + " | ".join(useful[-8:])[-1200:]
    except OSError as exc:
        log.info("The Site Service's last output could not be read: %s", exc)
    return ""


def wait_for_api(timeout: float = 60.0, base_url: str = "http://127.0.0.1:8760", process=None) -> None:
    base_url = base_url.rstrip("/")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process is not None:
            return_code = process.poll()
            if return_code is not None:
                raise RuntimeError(
                    f"{PRODUCT_NAME} Site Service exited with code {return_code} before becoming ready."
                    f"{_site_service_launch_tail()}"
                )
        try:
            with urllib.request.urlopen(f"{base_url}/health/live", timeout=1) as resp:
                if resp.status == 200:
                    return
        except Exception:
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=1) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
                continue
            return
        time.sleep(0.2)
    # A registered Windows task has no Popen handle to inspect.  Always attach
    # the companion launch log so database authentication, migration, ACL and
    # port failures are actionable instead of becoming a generic timeout.
    raise RuntimeError(f"{PRODUCT_NAME} API did not start on {base_url}.{_site_service_launch_tail()}")


def start_site_service(root: Path, config=None) -> bool:
    """Run FastAPI in its own process so a UI crash cannot take parking down.

    The return value distinguishes a successful process spawn from a missing
    runtime. The desktop never embeds Uvicorn and never starts a second API
    process merely because startup is slow or another launcher won a race.
    """
    global _site_service_process
    port = int(getattr(config, "server_bind_port", None) or 8760)
    if _port_open(port):
        _site_service_process = None
        return True
    py = root / "python64" / "python.exe"
    if not py.is_file():
        py = Path(sys.executable)
    if not py.is_file():
        return False
    flags = 0
    if os.name == "nt":
        flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    env["SMARTPARK_HOME"] = str(root)
    if config is not None:
        env["SMARTPARK_API_HOST"] = str(config.server_bind_host or "127.0.0.1")
        env["SMARTPARK_API_PORT"] = str(int(config.server_bind_port or 8760))
    # Keep the child console hidden on Windows, but preserve its early
    # interpreter/import errors.  The structured site-service log is created
    # later by the application; this companion log covers failures before
    # logging is configured and makes a packaged install supportable.
    launch_log = _log_dir() / "site-service-launch.log"
    try:
        with launch_log.open("ab") as output:
            _site_service_process = subprocess.Popen(
                [str(py), "-m", "app.site_service"],
                cwd=str(root),
                env=env,
                creationflags=flags,
                stdout=output,
                stderr=output,
                start_new_session=os.name != "nt",
            )
    except OSError:
        _site_service_process = None
        return False
    return True


def start_pipeline_services(root: Path, modules=None) -> None:
    """Launch service owners; their instance locks reject duplicate launches."""
    python = root / "python64" / "python.exe"
    if not python.is_file():
        python = Path(sys.executable)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    env["SMARTPARK_HOME"] = str(root)
    selected = modules or ("app.media_service", "app.recognition_worker")
    names = {"app.media_service": "media-service", "app.recognition_worker": "recognition-worker"}
    for module in selected:
        name = names[module]
        with (_log_dir() / f"{name}-launch.log").open("ab") as output:
            subprocess.Popen(
                [str(python), "-m", module], cwd=str(root), env=env,
                creationflags=(0x00000200 | 0x08000000) if os.name == "nt" else 0,
                stdout=output, stderr=output, start_new_session=os.name != "nt",
            )


_SCHEDULED_SITE_SERVICE = "SmartPark Site Service"
_SCHEDULED_DEPENDENTS = {
    "SmartPark HVX Host": "hvx",
    "SmartPark Media Service": "app.media_service",
    "SmartPark Recognition Worker": "app.recognition_worker",
}


def _scheduled_task_query(name: str):
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", name, "/V", "/FO", "LIST"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result
    except (OSError, subprocess.TimeoutExpired):
        return None


def _scheduled_task_exists(name: str) -> bool:
    result = _scheduled_task_query(name)
    return bool(result is not None and result.returncode == 0)


def _scheduled_site_service_exists() -> bool:
    """Return whether the installer registered the Windows Site Service task."""
    return _scheduled_task_exists(_SCHEDULED_SITE_SERVICE)


def _scheduled_task_failure(name: str, action: str = "start") -> RuntimeError:
    result = _scheduled_task_query(name)
    details = ""
    if result is None:
        details = " schtasks.exe could not be executed."
    else:
        output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
        details = f" Output: {output[-1600:]}" if output else f" Exit code: {result.returncode}."
    return RuntimeError(
        f"Windows scheduled task '{name}' could not {action}.{details} "
        "Inspect the task's Last Run Result, Run As User, action, and working directory in Task Scheduler."
    )


def _start_scheduled_site_service() -> bool:
    """Ask Windows to start the registered task; never create a duplicate API."""
    try:
        result = subprocess.run(
            ["schtasks.exe", "/Run", "/TN", _SCHEDULED_SITE_SERVICE],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _start_scheduled_task(name: str) -> bool:
    try:
        result = subprocess.run(
            ["schtasks.exe", "/Run", "/TN", name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# Windows services registered by the installer (packaging/installer/bin/zirpctl.ps1, NSSM).
_SERVICE_SITE = "SmartParkSiteService"
_SERVICE_HVX = "SmartParkHvxHost"
_SERVICE_DEPENDENTS = {
    "SmartParkMediaService": "app.media_service",
    "SmartParkRecognitionWorker": "app.recognition_worker",
}
_SERVICE_STOP_ORDER = ("SmartParkRecognitionWorker", "SmartParkMediaService", _SERVICE_SITE, _SERVICE_HVX)


def _windows_service_state(name: str) -> str | None:
    """RUNNING / STOPPED / START_PENDING …, or None when the service is not installed."""
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(["sc.exe", "query", name], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    for line in (result.stdout or "").splitlines():
        if "STATE" in line and ":" in line:
            parts = line.split(":", 1)[1].split()
            if len(parts) >= 2:
                return parts[1].strip().upper()
    return None


def _start_windows_service(name: str) -> bool:
    try:
        result = subprocess.run(["sc.exe", "start", name], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    # 1056 = already running.
    return result.returncode in (0, 1056)


def _stop_windows_service(name: str) -> None:
    try:
        subprocess.run(["sc.exe", "stop", name], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _service_failure(name: str) -> RuntimeError:
    return RuntimeError(
        f"Windows service '{name}' could not be started. If this account may not start Zirp, ask an administrator "
        f"or a member of 'Zirp technicians'. Open services.msc to see its status, and check "
        f"{_log_dir() / 'services' / (name + '.log')}. The desktop will not start a second copy."
    )


_NEED_KEYS = {
    "app.media_service": "media_service_needed",
    "app.recognition_worker": "recognition_worker_needed",
}


def pipeline_needs(local_url: str) -> dict:
    """Ask the Site Service which helpers its cameras need; on any doubt, all of them."""
    import json

    try:
        with urllib.request.urlopen(f"{local_url.rstrip('/')}/health/pipeline", timeout=5) as response:
            data = json.loads(response.read().decode("utf-8") or "{}")
        if isinstance(data, dict) and data.get("known"):
            return data
    except Exception as exc:
        log.info("Which helpers the cameras need is not known (%s): starting all of them", type(exc).__name__)
    return {"media_service_needed": True, "recognition_worker_needed": True}


def _needed(module: str, needs: dict) -> bool:
    return bool(needs.get(_NEED_KEYS.get(module, ""), True))


def _ensure_windows_services(root: Path, local_url: str) -> None:
    """Services own the runtime: start what is stopped, never spawn duplicates."""
    if _windows_service_state(_SERVICE_HVX) is not None:
        # Someone who may not start services can still open the desktop while they run.
        if _windows_service_state(_SERVICE_HVX) != "RUNNING" and not _start_windows_service(_SERVICE_HVX):
            raise _service_failure(_SERVICE_HVX)
    elif _scheduled_task_exists("SmartPark HVX Host"):
        # The vendor SDK host stays a logon task until proven in Session 0.
        if not _start_scheduled_task("SmartPark HVX Host"):
            raise _scheduled_task_failure("SmartPark HVX Host")
    else:
        start_hvx_host(root)
    if _windows_service_state(_SERVICE_SITE) != "RUNNING" and not _start_windows_service(_SERVICE_SITE):
        raise _service_failure(_SERVICE_SITE)
    wait_for_api(timeout=SITE_SERVICE_START_TIMEOUT_SECONDS, base_url=local_url)
    # QY/HVX-only sites need neither MediaMTX nor the Recognition Worker; do
    # not start them (they only take CPU and memory). They start again here
    # as soon as a generic IP camera is added.
    needs = pipeline_needs(local_url)
    missing = []
    for service, module in _SERVICE_DEPENDENTS.items():
        if not _needed(module, needs):
            continue
        state = _windows_service_state(service)
        if state is None:
            missing.append(module)
        elif state != "RUNNING" and not _start_windows_service(service):
            raise _service_failure(service)
    if missing:
        start_pipeline_services(root, modules=missing)


def ensure_background_services(root: Path | None = None, config=None) -> None:
    from app.deployment import SITE_SERVER, load_deployment_config

    root = root or install_root()
    config = config or load_deployment_config()
    if config.role not in {SITE_SERVER, "EDGE_NODE"}:
        # Operator workstations are thin clients. They must never start a
        # local API, database, camera SDK, MediaMTX or recognition process.
        return
    port = int(config.server_bind_port or 8760)
    local_url = f"http://127.0.0.1:{port}"
    # The installer owns the Windows scheduled task.  The desktop may open
    # immediately after installation or after the wizard saves deployment.json
    # while that task is still booting.  Starting a second Python API here can
    # win the instance-lock race, leave the real task without the port, and
    # produce WinError 10061.  Prefer the task and wait for its one API owner.
    if os.name == "nt" and _windows_service_state(_SERVICE_SITE) is not None:
        _ensure_windows_services(root, local_url)
        return
    if os.name == "nt" and _scheduled_site_service_exists():
        # The camera SDK host must be available before Site Service begins its
        # camera reconciliation loop. Starting Site Service first causes a
        # connect/disconnect storm during every boot on Windows.
        missing_modules = []
        if _scheduled_task_exists("SmartPark HVX Host"):
            if not _start_scheduled_task("SmartPark HVX Host"):
                raise _scheduled_task_failure("SmartPark HVX Host")
        else:
            start_hvx_host(root)
        if not _start_scheduled_site_service():
            raise _scheduled_task_failure(_SCHEDULED_SITE_SERVICE)
        wait_for_api(timeout=SITE_SERVICE_START_TIMEOUT_SECONDS, base_url=local_url)
        needs = pipeline_needs(local_url)
        for task_name, module in _SCHEDULED_DEPENDENTS.items():
            if task_name == "SmartPark HVX Host" or not _needed(module, needs):
                continue
            if _scheduled_task_exists(task_name):
                if not _start_scheduled_task(task_name):
                    raise _scheduled_task_failure(task_name)
            else:
                missing_modules.append(module)
        if missing_modules:
            start_pipeline_services(root, modules=missing_modules)
        return
    # No registered task owns the local services on this installation, so the
    # desktop is the explicit owner of the direct-process fallback.
    start_hvx_host(root)
    if _port_open(port):
        # A TCP listener is not proof that the Zirp API owns the port.  Verify
        # the health endpoint before showing the login dialog; otherwise a
        # stale process or a transient port race can lead to WinError 10061
        # on the first login request.
        wait_for_api(timeout=SITE_SERVICE_START_TIMEOUT_SECONDS, base_url=local_url)
        needs = pipeline_needs(local_url)
        modules = [m for m in ("app.media_service", "app.recognition_worker") if _needed(m, needs)]
        if modules:
            start_pipeline_services(root, modules=modules)
        return
    if not start_site_service(root, config=config):
        raise RuntimeError(
            f"{PRODUCT_NAME} Site Service could not be started on {local_url}. "
            f"Check {_log_dir() / 'site-service-launch.log'} and verify that the bundled Python executable is present."
        )
    try:
        wait_for_api(
            timeout=SITE_SERVICE_START_TIMEOUT_SECONDS,
            base_url=local_url,
            process=_site_service_process,
        )
    except RuntimeError as exc:
        raise RuntimeError(
            f"{PRODUCT_NAME} Site Service was started but did not become ready on {local_url}. "
            "Check the Site Service log and site-service-launch.log in the SmartParkEdge logs folder; "
            f"the desktop will not start a second API process. {exc}"
        ) from exc
    needs = pipeline_needs(local_url)
    modules = [m for m in ("app.media_service", "app.recognition_worker") if _needed(m, needs)]
    if modules:
        start_pipeline_services(root, modules=modules)


def _end_scheduled_task(name: str) -> None:
    """Stop one installed task if it is currently running."""
    if os.name != "nt" or not _scheduled_task_exists(name):
        return
    try:
        subprocess.run(
            ["schtasks.exe", "/End", "/TN", name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def stop_background_services(config=None) -> None:
    """Stop local runtime owners before a saved deployment is reconfigured."""
    global _site_service_process
    port = int(getattr(config, "server_bind_port", None) or os.environ.get("SMARTPARK_API_PORT") or 8760)
    if os.name == "nt":
        # Stop consumers before their API and hardware host so no worker keeps
        # an old database configuration alive during repair.
        for service in _SERVICE_STOP_ORDER:
            if _windows_service_state(service) not in (None, "STOPPED"):
                _stop_windows_service(service)
        for name in (
            "SmartPark Recognition Worker",
            "SmartPark Media Service",
            "SmartPark Site Service",
            "SmartPark HVX Host",
        ):
            _end_scheduled_task(name)
    process = _site_service_process
    _site_service_process = None
    if process is not None and process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
    deadline = time.time() + 8.0
    while time.time() < deadline and _port_open(port):
        time.sleep(0.2)
    if _port_open(port):
        raise RuntimeError(
            f"The previous local service still owns port {port}; the repaired configuration was not started."
        )


def restart_background_services(root: Path | None = None, config=None) -> None:
    """Apply a repaired deployment file without leaving the old runtime live."""
    stop_background_services(config=config)
    ensure_background_services(root=root, config=config)


def disable_background_services() -> None:
    """Remove transitional server tasks from an Operator Workstation."""
    if os.name != "nt":
        return
    for name in (
        "SmartPark Site Service",
        "SmartPark Recognition Worker",
        "SmartPark HVX Host",
        "SmartPark Media Service",
    ):
        try:
            subprocess.run(["schtasks.exe", "/Delete", "/TN", name, "/F"], check=False, capture_output=True)
        except OSError:
            pass


def _fail(exc: BaseException) -> int:
    text = traceback.format_exc()
    log = _log_dir() / "launch.log"
    log.write_text(text, encoding="utf-8")
    message = f"{PRODUCT_NAME} failed to start.\n\n{exc}\n\nDetails: {log}"
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, PRODUCT_NAME, 0x10)
        except Exception:
            print(message, file=sys.stderr)
    else:
        print(message, file=sys.stderr)
    return 1


def main() -> int:
    from app.services.logging_setup import configure_logging
    from app.services.runtime import acquire_instance_lock, install_crash_hooks, set_process_name

    root = install_root()
    _prepare_env(root)
    set_process_name("SmartParkDesktop")
    install_crash_hooks("SmartParkDesktop")
    configure_logging("desktop")
    from app.desktop.elevation import parse_setup_arguments

    setup_only, role_lock = parse_setup_arguments(sys.argv[1:])
    if setup_only:
        # The elevated wizard started by a waiting desktop (app.desktop.elevation).
        # That desktop holds the instance lock; this copy runs the wizard only.
        try:
            from app.desktop.main import setup_main
            return int(setup_main(role_lock) or 0)
        except Exception as exc:
            return _fail(exc)
    if not acquire_instance_lock("desktop"):
        message = f"{PRODUCT_NAME} is already open."
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, PRODUCT_NAME, 0x40)
        except Exception:
            print(message, file=sys.stderr)
        return 0
    try:
        from app.desktop.main import main as desktop_main
        return int(desktop_main() or 0)
    except Exception as exc:
        return _fail(exc)


if __name__ == "__main__":
    raise SystemExit(main())
