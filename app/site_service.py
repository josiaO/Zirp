"""Site Service: FastAPI + camera events. No Qt UI. No NetSDK in-process."""

from __future__ import annotations

import os
import sys


def _database_startup_check(deployment) -> None:
    """Fail before importing the API when the persisted DB cannot be opened.

    The wizard tests a candidate URL in its own process.  The Windows task
    later resolves the persisted secret and creates the ORM engine again, so a
    missing DPAPI file/ACL or a changed PostgreSQL password otherwise appears
    only as "API did not start".  Keep this check small and side-effect free;
    migrations remain owned by the API lifespan.
    """
    from sqlalchemy import create_engine, text

    from app.database_config import POSTGRESQL, database_url
    from app.services.redaction import redact_text

    config = deployment.database
    if config.engine == POSTGRESQL and config.postgres_secret_reference:
        from app.infrastructure.secrets import resolve_secret

        if not resolve_secret(config.postgres_secret_reference):
            raise RuntimeError(
                "PostgreSQL password could not be read from the protected SmartParkEdge secret store "
                f"(reference {config.postgres_secret_reference}). Check the service account access to "
                "the SmartParkEdge data directory or run Deployment Configuration again."
            )

    url = database_url(config)
    connect_args = {"connect_timeout": 5} if config.engine == POSTGRESQL else {}
    engine = create_engine(url, future=True, pool_pre_ping=True, connect_args=connect_args)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        safe = redact_text(f"{type(exc).__name__}: {exc}")[:800]
        raise RuntimeError(f"{config.display_name} connection failed: {safe}") from exc
    finally:
        engine.dispose()


DATABASE_STARTUP_WAIT_SECONDS = 90.0
DATABASE_RETRY_SECONDS = 3.0


def _wait_for_database(deployment, *, wait_seconds: float = DATABASE_STARTUP_WAIT_SECONDS,
                       retry_seconds: float = DATABASE_RETRY_SECONDS, sleep=None, clock=None) -> None:
    """Retry the startup check while the database is unreachable.

    At boot PostgreSQL may start after this service, and a loaded PC can miss
    the 5 s connect timeout (seen on SITE-PC01). Exiting at once made NSSM
    throttle and pause the service. Configuration errors (a missing password)
    are not retried.
    """
    import logging
    import time

    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + max(0.0, float(wait_seconds))
    attempt = 0
    while True:
        attempt += 1
        try:
            _database_startup_check(deployment)
            if attempt > 1:
                logging.getLogger("smartpark").warning("DATABASE reachable after %d attempts", attempt)
            return
        except RuntimeError as exc:
            if "connection failed" not in str(exc) or clock() + retry_seconds > deadline:
                raise
            logging.getLogger("smartpark").warning(
                "DATABASE not reachable yet (attempt %d); retrying in %.0f s: %s", attempt, retry_seconds, str(exc)[:200],
            )
            sleep(retry_seconds)


def main() -> int:
    from app.services.logging_setup import configure_logging
    from app.services.runtime import acquire_instance_lock, install_crash_hooks
    from app.services.platform_capabilities import platform_snapshot

    install_crash_hooks("SmartParkSiteService")
    configure_logging("site-service")
    if not acquire_instance_lock("site-service"):
        print("SmartPark Site Service is already running.", file=sys.stderr)
        return 0
    from app.config import settings
    from app.deployment import CONFIGURED, load_deployment_config
    from app.database_config import apply_runtime_database_config
    import logging

    deployment = load_deployment_config()
    if not deployment.runs_local_gate_runtime:
        print("Operator Workstation does not start SmartPark Site Service.", file=sys.stderr)
        return 2
    if not deployment.configured or deployment.state != CONFIGURED:
        print("SmartPark deployment is not configured; complete Deployment Configuration first.", file=sys.stderr)
        return 2
    print(
        f"Zirp Site Service role={deployment.role} state={deployment.state} "
        f"database={deployment.database.display_name} node_role={os.environ.get('SMARTPARK_NODE_ROLE', 'SERVER')}",
        flush=True,
    )
    apply_runtime_database_config(deployment.database)
    try:
        _wait_for_database(deployment)
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        logging.getLogger("smartpark").error("DATABASE STARTUP FAILED: %s", message, exc_info=True)
        print(f"Zirp Site Service database startup failed: {message}", file=sys.stderr, flush=True)
        return 3
    # Rebuild the URL now the database answered: the host choice (loopback for
    # this computer's own address) may differ from the one made before waiting.
    apply_runtime_database_config(deployment.database)
    # Keep the offline detector/OCR cache with the Site Server data so a
    # scheduled task and the operator account use the same model files. This
    # does not warm FastALPR; the engine remains lazy and only loads when a
    # camera actually needs software recognition.
    os.environ.setdefault("SMARTPARK_ALPR_CACHE_DIR", str(settings.data_dir / "model-cache"))
    snap = platform_snapshot()
    if not snap["hvx_host_supported"]:
        print(f"Site Service on {snap['os']}: HVX host skipped. Prefer browser UI + rtsp adapters.")
    import uvicorn
    from app.api_main import app

    bind_host = deployment.server_bind_host if deployment.runs_local_gate_runtime else settings.api_host
    bind_port = int(deployment.server_bind_port or settings.api_port) if deployment.runs_local_gate_runtime else settings.api_port
    if deployment.is_site_server and int(settings.kiosk_tls_port or 0) > 0:      # kiosks connect to the Site Server only
        return _serve_with_kiosk_tls(uvicorn, app, bind_host, bind_port)
    uvicorn.run(
        app,
        host=bind_host,
        port=bind_port,
        log_level="warning",
        access_log=False,
        reload=False,
        workers=1,
        # Bound graceful shutdown so a Windows service stop cannot hang.
        timeout_graceful_shutdown=8,
    )
    return 0


def _kiosk_tls_socket(host: str, port: int, plain_port: int):
    import socket

    if port == plain_port:
        raise OSError(f"port {port} is already the port of the Site Service itself")
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):       # Windows: nobody else may share the port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except BaseException:
        sock.close()
        raise
    return sock


def _serve_with_kiosk_tls(uvicorn, app, bind_host: str, bind_port: int, lifespan: str = "auto") -> int:
    """The usual plain listener plus a TLS listener for Android kiosks, in one event loop.

    Gates, desktops and lane PCs live on the plain listener, so nothing about the
    secure one (a taken port, a damaged certificate, a crash) may stop it.
    """
    import asyncio
    import contextlib
    import logging

    from app.config import settings
    from app.services import kiosk_tls

    log = logging.getLogger("smartpark")
    common = dict(log_level="warning", access_log=False, reload=False, workers=1, timeout_graceful_shutdown=8)
    plain = uvicorn.Server(uvicorn.Config(app, host=bind_host, port=bind_port, lifespan=lifespan, **common))

    class SecureServer(uvicorn.Server):
        # A stop signal goes to the plain server; this one follows it.
        capture_signals = staticmethod(contextlib.nullcontext)

    secure = sock = None
    kiosk_tls.listener_problem = ""
    try:
        port = int(settings.kiosk_tls_port)
        cert, key = kiosk_tls.ensure_certificate(settings.data_dir / "kiosk-tls", settings.kiosk_tls_cert, settings.kiosk_tls_key)
        # The plain server owns the app lifespan (start-up, migrations); the TLS one only adds a socket.
        config = uvicorn.Config(kiosk_tls.kiosk_routes_only(app), host=settings.kiosk_tls_host, port=port,
                                ssl_certfile=str(cert), ssl_keyfile=str(key), lifespan="off", **common)
        config.load()
        pin = kiosk_tls.certificate_pin(cert)
        sock = _kiosk_tls_socket(settings.kiosk_tls_host, port, bind_port)
        secure = SecureServer(config)
        print(f"Kiosk TLS on {settings.kiosk_tls_host}:{port} pin {pin}", flush=True)
    except Exception as exc:  # noqa: BLE001 - see above
        kiosk_tls.listener_problem = f"The secure kiosk port {settings.kiosk_tls_port} could not be opened: {exc}"
        log.error("KIOSK TLS NOT RUNNING, encrypted kiosks cannot connect: %s", kiosk_tls.listener_problem)

    async def serve_secure() -> None:
        while not plain.started:         # not before the app itself has started
            await asyncio.sleep(0.05)
        try:
            await secure.serve(sockets=[sock])
            if plain.should_exit:
                return
            reason = "it stopped"
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            reason = str(exc) or type(exc).__name__
        kiosk_tls.listener_problem = f"The secure kiosk port {settings.kiosk_tls_port} stopped: {reason}"
        log.error("KIOSK TLS STOPPED, encrypted kiosks cannot connect: %s", reason)

    async def serve() -> None:
        task = asyncio.create_task(serve_secure()) if secure else None
        try:
            await plain.serve()
        finally:
            if task:
                if secure.started:
                    secure.should_exit = True
                else:
                    task.cancel()
                await asyncio.wait([task], timeout=10)

    try:
        asyncio.run(serve())
    finally:
        if sock:
            sock.close()
    return 0 if plain.started else 3         # 3: the app could not start, as uvicorn.run reports it


if __name__ == "__main__":
    from app.services.runtime import run_service

    raise SystemExit(run_service(main))
