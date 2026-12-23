def _schedule_local_watch(camera_id: int, handle: int) -> None:
    """Keep software sampling independent from the native capture poller."""
    existing = _local_watch_tasks.get(int(camera_id))
    if existing is not None and not existing.done():
        return
    task = asyncio.create_task(
        _local_watch_once(camera_id, handle),
        name=f"camera-software-watch-{camera_id}",
    )
    _local_watch_tasks[int(camera_id)] = task

    def _finished(done: asyncio.Task) -> None:
        if _local_watch_tasks.get(int(camera_id)) is done:
            _local_watch_tasks.pop(int(camera_id), None)
        _consume_background_task(done)

    task.add_done_callback(_finished)


_coil_poll_tasks: dict[int, asyncio.Task] = {}


def _schedule_coil_poll(camera_id: int, handle: int) -> None:
    """Run the loop/boom input scan in the background, one per camera at a time."""
    existing = _coil_poll_tasks.get(int(camera_id))
    if existing is not None and not existing.done():
        return
    task = asyncio.create_task(
        _poll_coil_and_read(camera_id, handle, background=True),
        name=f"camera-coil-{camera_id}",
    )
    _coil_poll_tasks[int(camera_id)] = task

    def _finished(done: asyncio.Task) -> None:
        if _coil_poll_tasks.get(int(camera_id)) is done:
            _coil_poll_tasks.pop(int(camera_id), None)
        _consume_background_task(done)

    task.add_done_callback(_finished)


async def _outbox_loop():
    from app.services.queues import parking_outbox
    from app.services.health import note_worker_failure

    last_token = None
    pending_known = False
    while True:
        sleep_for = float(settings.parking_event_poll_seconds)
        try:
            box = parking_outbox()
            change_token = getattr(box, "change_token", None)
            token = change_token() if callable(change_token) else None
            # An empty durable queue does not need a SQLite SELECT on every
            # tick. File metadata detects cross-process enqueue activity; the
            # database is opened only after the outbox changes or work is
            # already known to be pending.
            if not pending_known and token is not None and token == last_token:
                await asyncio.sleep(sleep_for)
                continue
            last_token = token
            items = box.pending(limit=20)
            for item in items:
                payload = item.get("payload") or {}
                from app.services.events import recognition_from_outbox
                recognized = recognition_from_outbox(item)
                if recognized is None and item.get("kind") != "plate-event":
                    box.ack(item["id"])
                    continue
                # Durable idempotency: a crash after business processing but before
                # ACK redelivers the row; the processed mark (same SQLite file,
                # committed with the ACK) and the capture event_id (main DB) both
                # stop it from creating a second capture/session.
                event_key = str((recognized or {}).get("event_id") or payload.get("event_id") or "") or None
                if event_key and box.was_processed(event_key):
                    box.ack(item["id"])
                    continue
                # Age is measured from when the event was queued. A backlog
                # (Site Service restart, database outage, earlier failure)
                # must not open a barrier for a car that has already left.
                event_age = max(0.0, time.time() - float(item.get("ts") or time.time()))
                action_age_limit = float(getattr(settings, "outbox_max_action_age_seconds", 20.0) or 20.0)
                stale_event = event_age > action_age_limit
                try:
                    async with loop_session(short_session) as db:
                        if recognized is not None:
                            from app.services.modules import is_enabled
                            if not await run_db(is_enabled, "recognition.alpr", db):
                                sleep_for = max(1.0, sleep_for * 10)
                                continue
                            camera = await run_db(db.get, Camera, int(recognized.get("camera_id") or 0)) if recognized.get("camera_id") else None
                            if camera is None or not camera.enabled:
                                box.ack(item["id"], processed_key=event_key)
                                continue
                            if event_key and await run_db(db.scalar, select(VehicleCapture.id).where(VehicleCapture.event_id == event_key)) is not None:
                                box.ack(item["id"], processed_key=event_key)
                                continue
                            jpeg = b""
                            crop = b""
                            reference = str(recognized.get("image_ref") or "")
                            if reference.startswith("/media/"):
                                pieces = reference.removeprefix("/media/").split("/")
                                if len(pieces) == 2:
                                    evidence = media_path(*pieces)
                                    if evidence is not None:
                                        jpeg = await run_db(evidence.read_bytes)
                            crop_ref = str(recognized.get("plate_crop_ref") or "")
                            if crop_ref.startswith("/media/"):
                                pieces = crop_ref.removeprefix("/media/").split("/")
                                if len(pieces) == 2:
                                    evidence = media_path(*pieces)
                                    if evidence is not None:
                                        crop = await run_db(evidence.read_bytes)
                            from app.services import hybrid_fusion
                            if await run_db(hybrid_fusion.routes_camera, camera, db):
                                await run_db(release_connection, db)
                                await hybrid_fusion.offer_local(db, camera, recognized, jpeg=jpeg, crop=crop)
                                box.ack(item["id"], processed_key=event_key)
                                continue
                            if adapter_has_native_plates(camera):
                                from app.services.ocr_policy import LOCAL_ONLY, camera_recognition_mode
                                if camera_recognition_mode(camera) != LOCAL_ONLY:
                                    # Native camera not fused by the worker path: the
                                    # in-process native/fusion loop stays authoritative.
                                    box.ack(item["id"], processed_key=event_key)
                                    continue
                            capture = {**recognized, "plate_raw": recognized.get("raw_plate"),
                                       "score": recognized.get("confidence") or recognized.get("recognition_confidence") or 0}
                            if stale_event:
                                # Keep the evidence, but route it to operator
                                # review instead of an automatic decision.
                                log.warning(
                                    "stale recognition event held for review camera_id=%s plate=%s age_seconds=%.1f",
                                    camera.id, recognized.get("plate"), event_age,
                                )
                                capture = {**capture, "needs_review": True, "stale_replay": True}
                            await _persist_capture_event(db, camera, capture, jpeg, crop)
                            box.ack(item["id"], processed_key=event_key)
                            continue
                        gate = await run_db(db.get, Gate, int(payload.get("gate_id") or 0)) if payload.get("gate_id") else None
                        from app.services.modules import is_enabled
                        if not await run_db(is_enabled, "parking.sessions", db):
                            # Keep pending business work for an explicit profile
                            # re-enable rather than processing it while disabled.
                            sleep_for = max(1.0, sleep_for * 10)
                            continue
                        camera = await run_db(db.get, Camera, int(payload.get("camera_id") or 0)) if payload.get("camera_id") else None
                        if gate is None and camera is None and not payload.get("plate"):
                            box.ack(item["id"])
                            continue
                        side = str(payload.get("side") or "ENTRY").upper()
                        capture_id = int(payload.get("capture_id") or 0)
                        if stale_event:
                            log.warning(
                                "stale plate-event retry dropped (no barrier action) camera_id=%s plate=%s side=%s age_seconds=%.1f",
                                payload.get("camera_id"), payload.get("plate"), side, event_age,
                            )
                            note_worker_failure("outbox", f"stale {side} decision for {payload.get('plate')} not executed after {event_age:.0f}s")
                            box.ack(item["id"])
                            continue
                        if camera is not None and capture_id:
                            capture_row = await run_db(db.get, VehicleCapture, capture_id)
                            if capture_row is None or capture_row.camera_id != camera.id:
                                box.ack(item["id"])
                                continue
                            if side == "ENTRY":
                                from app.application.live_parking import handle_live_entry
                                await handle_live_entry(
                                    db, camera=camera, capture=capture_row, gate=gate, source="outbox",
                                )
                            else:
                                from app.application.live_parking import handle_live_exit
                                await handle_live_exit(
                                    db, camera=camera, capture=capture_row, gate=gate, source="outbox",
                                )
                        else:
                            box.ack(item["id"])
                            continue
                    box.ack(item["id"], processed_key=event_key)
                except Exception as exc:
                    # Never let one failing row block every later event (the
                    # old ``break`` retried the same head row forever). Count
                    # the attempt, dead-letter it after a bounded number of
                    # tries, and continue with the next event. A database
                    # link outage is different: it is not the event's fault,
                    # so keep every event, count nothing, and pause.
                    from app.services.db_link import handle_outbox_failure

                    box.note_failure()
                    note_worker_failure("outbox", str(exc))
                    try:
                        outcome = handle_outbox_failure(box, item, exc)
                    except Exception:
                        log.exception("could not record outbox failure id=%s", item.get("id"))
                        outcome = "recorded"
                    if outcome == "link-down":
                        log.warning("database link down; %d queued event(s) kept for later", box.depth())
                        sleep_for = max(sleep_for, 2.0)
                        break
                    log.exception("outbox event failed id=%s kind=%s", item.get("id"), item.get("kind"))
                    if outcome == "dead-lettered":
                        log.error("outbox event moved to dead letter after repeated failures id=%s", item.get("id"))
                    continue
            pending_known = bool(items)
            last_token = box.change_token()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("parking outbox loop iteration failed")
        await asyncio.sleep(sleep_for)


async def _fusion_flush_loop():
    """Decide hybrid candidates whose counterpart never arrived (bounded wait)."""
    from app.services import hybrid_fusion
    from app.services.health import note_worker_failure

    while True:
        try:
            await hybrid_fusion.flush(short_session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            note_worker_failure("hybrid-fusion", str(exc))
        await asyncio.sleep(0.5)


async def _onvif_capture(camera_id: int, capture: dict, jpeg: bytes) -> None:
    """Profile M plate metadata enters the same path as an HVX native read."""
    from app.services.dedup import native_callbacks
    from app.services import hybrid_fusion

    plate = str(capture.get("plate") or "")
    image_id = int(capture.get("image_id") or 0)
    # Not ``camera_events``: _persist_capture_event asks that one before the
    # barrier decision, and a read marked here already was dropped there (the
    # car got a photo, but no visit and no barrier).
    if native_callbacks.seen(camera_id=camera_id, plate=plate, image_id=image_id):
        return
    native = native_from_sdk_capture(capture)
    if not native.get("plate"):
        return
    coil_watch.observe(camera_id, True, source="onvif-metadata")
    async with loop_session(short_session) as db:
        row = await run_db(db.get, Camera, camera_id)
        if row is None or not row.enabled:
            return
        if await run_db(hybrid_fusion.routes_camera, row, db):
            await run_db(release_connection, db)
            await hybrid_fusion.offer_native(db, row, native, jpeg=jpeg, crop=b"", capture=capture)
            return
        await _persist_capture_event(db, row, capture, jpeg, b"")


async def _onvif_events_loop():
    """Keep one Profile M poller per ONVIF camera that advertises plate events."""
    from app.services import onvif_runtime
    from app.services.health import note_worker_failure

    while True:
        try:
            await onvif_runtime.reconcile(short_session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            note_worker_failure("onvif-events", str(exc))
        await asyncio.sleep(5.0)


def _module_enabled(module: str) -> bool:
    from app.services.modules import is_enabled

    with short_session() as db:
        return bool(is_enabled(module, db))


async def _payments_reconcile_loop():
    """Settle PENDING external intents whose webhook never arrived.

    Runs only while payments.core is enabled and an external provider is the
    active mobile provider; an LPR-only site never touches provider code.
    """
    from app.services import mobile_payments
    from app.services.health import note_worker_failure
    from app.services.modules import is_enabled

    from app.services.node_scope import is_processing_node
    if settings.node_role == "CLIENT" or is_processing_node():
        return

    while True:
        delay = max(5.0, float(settings.payments_reconcile_seconds or 60.0))
        try:
            enabled = await run_db(_module_enabled, "payments.core")
            if enabled and mobile_payments.active_mobile_provider_id() in mobile_payments.external_provider_ids():
                await mobile_payments.reconcile_pending(SessionLocal)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            note_worker_failure("payments-reconcile", str(exc))
        await asyncio.sleep(delay)


_hvx_restore_attempts: dict[int, float] = {}


async def _live_hvx_specs(specs: list[tuple[int, int]], ips: dict[int, str]) -> list[tuple[int, int]]:
    """(camera id, handle) with the handle each camera has on this host *now*.

    The stored handle is shared through the database and is reassigned after
    a host restart; draining it can file one lane's plate events under the
    other lane's camera. Cameras the host has no session for are skipped.
    Without a readable connection list the stored handles are used as before.
    """
    host = HVXHostClient()
    resolved: list[tuple[int, int]] = []
    seen: set[int] = set()
    for camera_id, stored in specs:
        try:
            live = await host.handle_for_ip(ips.get(camera_id, ""))
        except Exception:
            live = stored
        if live is None or int(live) in seen:
            continue
        seen.add(int(live))
        resolved.append((camera_id, int(live)))
    return resolved


def _record_live_sdk_handle(camera_id: int, handle: int) -> None:
    from app.services.stream_roles import hvx_profiles

    with short_session() as db:
        row = db.get(Camera, camera_id)
        if row is None or (row.sdk_handle is not None and int(row.sdk_handle) == handle):
            return
        row.sdk_handle = handle
        row.stream_profiles = hvx_profiles(handle)
        db.commit()
    log.info("camera=%s SDK session number is now %s on this host", camera_id, handle)


def _hvx_cameras_to_restore() -> list[Camera]:
    """Enabled cameras with a stored SDK session that belong to this PC (detached rows)."""
    from app.services.node_scope import camera_active_on_this_installation, camera_in_recognition_scope

    with short_session() as db:
        # sdk_handle is stored with the shared camera record, so it can also
        # describe a session owned by a different lane PC.  Never restore
        # those rows on this host; otherwise a restart on lane 2 can log into
        # lane 1 cameras merely because the shared DB contains their handle.
        return [
            camera for camera in db.scalars(
                select(Camera).where(Camera.enabled == True, Camera.sdk_handle.is_not(None))
            ).all()
            if (
                camera_in_recognition_scope(camera, db=db)
                if getattr(settings, "recognition_gate_id", None)
                else camera_active_on_this_installation(camera, db=db)
            )
        ]


async def _restore_hvx_sessions(info: dict) -> None:
    if not info.get("available") or not isinstance(info.get("connections"), list):
        return
    connected = {int(row["handle"]): str(row.get("ip") or "") for row in info["connections"]}
    cameras = await run_db(_hvx_cameras_to_restore)
    by_ip = {ip: handle for handle, ip in connected.items() if ip}
    for camera in cameras:
        live = by_ip.get(str(camera.ip_address or ""))
        if live is not None:
            # Connected on this host, possibly under another session number
            # (the stored one is shared with other PCs and reshuffles on every
            # reconnect). Logging in again here re-connected all four cameras
            # about once a minute on SITE-PC01 and dropped their video. Record
            # the live number instead.
            _hvx_restore_attempts.pop(camera.id, None)
            if camera.sdk_handle is None or int(camera.sdk_handle) != int(live):
                await run_db(_record_live_sdk_handle, int(camera.id), int(live))
            continue
        now = time.monotonic()
        if now - _hvx_restore_attempts.get(camera.id, float("-inf")) < 30.0:
            continue
        _hvx_restore_attempts[camera.id] = now
        log.info("Restoring SDK session: camera=%s address=%s previous_handle=%s", camera.id, camera.ip_address, camera.sdk_handle)
        async with loop_session(short_session) as db:
            current = await run_db(db.get, Camera, camera.id)
            if current is not None and current.enabled and current.sdk_handle is not None:
                await run_db(release_connection, db)
                await apply_sdk_connect(current, db, None, raise_on_host_error=False)


def _out_of_scope_handles(connections: list, ips: set[str]) -> list[int]:
    from app.services.node_scope import camera_active_on_this_installation

    with short_session() as db:
        cameras = {
            str(camera.ip_address): camera
            for camera in db.scalars(select(Camera).where(Camera.enabled == True)).all()
            if str(camera.ip_address or "") in ips
        }
        return [
            int(row["handle"])
            for row in connections
            if row.get("handle") is not None
            and str(row.get("ip") or "") in cameras
            and not camera_active_on_this_installation(cameras[str(row.get("ip") or "")], db=db)
        ]


async def _disconnect_out_of_scope_hvx_sessions(info: dict) -> None:
    """Release local SDK handles that no longer belong to this node's gate.

    Camera rows and SDK handles are shared in the multi-PC database, but the
    HVX host is local to this process. Disconnect only handles reported by this
    host and never rewrite the shared ``sdk_handle`` column, which may belong
    to the other lane PC.
    """
    connections = info.get("connections") if isinstance(info, dict) else None
    if not isinstance(connections, list):
        return
    ips = {str(row.get("ip") or "") for row in connections if row.get("ip")}
    if not ips:
        return
    stale_handles = await run_db(_out_of_scope_handles, connections, ips)
    if not stale_handles:
        return
    hvx = HVXHostClient()
    for handle in stale_handles:
        try:
            await hvx.disconnect(handle, force=True)
            log.info("Released out-of-scope SDK session: handle=%s", handle)
        except Exception as exc:
            log.warning("Could not release out-of-scope SDK session handle=%s: %s", handle, exc)


async def _hvx_watch_loop():
    from app.services.circuit import breaker
    from app.services.runtime import mark_hardware

    hvx_breaker = breaker("hvx-host")
    while True:
        try:
            info = await asyncio.wait_for(HVXHostClient().info(), timeout=1.0)
            ok = bool(info.get("available"))
            if ok:
                hvx_breaker.success()
            else:
                hvx_breaker.failure()
            mark_hardware(ok)
            if ok:
                await _disconnect_out_of_scope_hvx_sessions(info)
                await _restore_hvx_sessions(info)
        except asyncio.CancelledError:
            raise
        except Exception:
            hvx_breaker.failure()
            mark_hardware(False)
        await asyncio.sleep(5.0)


async def _maybe_local_ipcam_alpr(camera_id: int) -> None:
    """Periodic FastALPR for cameras that have no onboard plate engine."""
    # QY/native cameras are serviced by the SDK callback lane.  Keep this
    # guard here as well as in the scheduler so an endpoint, stale task, or
    # future caller cannot start a second generic recognition path.
    camera = await _watch_camera_async(camera_id)
    if camera is None:
        return
    # A connected native handle owns the HVX/QY event lane.  Before SDK
    # login, however, a software-mode camera may already have a valid
    # DETECT frame from a commissioning/media path.  Let this helper read
    # that existing bounded frame; it must not open a second native or
    # generic camera connection.
    if adapter_requires_native_stream(camera.adapter_id) and camera.sdk_handle is not None:
        return
    from app.recognition_worker import worker_owns_software_reads_async
    if await worker_owns_software_reads_async(camera_id):
        from app.services.mediamtx_detect import stop_detect_consumer
        stop_detect_consumer(camera_id)
        return
    from app.services.media_gateway import gateway
    # If the optional sidecar became ready after a direct fallback was started,
    # switch the legacy Site Service reader before consuming its old mailbox.
    from app.infrastructure.media.registry import mediamtx_detect_active
    if await run_db(mediamtx_detect_active, camera_id):
        camera = await run_db(_detached_camera, camera_id)
        if camera is None or not software_ocr_enabled(camera):
            return
        gateway.release_detect(camera_id)
        from app.services.mediamtx_detect import ensure_detect_consumer
        ensure_detect_consumer(_live_spec(camera, need_detect=True))
    jpeg = _current_recognition_jpeg(camera_id)
    if jpeg[:2] != b"\xff\xd8":
        from app.infrastructure.media.registry import mediamtx_detect_active
        camera = await run_db(_detached_camera, camera_id)
        if camera is None or not software_ocr_enabled(camera):
            return
        if await run_db(mediamtx_detect_active, camera_id):
            from app.services.mediamtx_detect import ensure_detect_consumer
            ensure_detect_consumer(_live_spec(camera, need_detect=True))
            return
        acquire_detect(_live_spec(camera, need_detect=True))
        return
    # Several frames a second reach this point; only a frame that may show an
    # arriving car opens a database session (on an Edge Node the database is
    # across the network, and this runs on the event loop).
    if not software_ocr_enabled(camera):
        return
    fp = hash(jpeg)
    if fp and _alpr_fp.get(camera_id) == fp:
        gateway.note_ai_sample(camera_id, dropped=True)
        return
    if not await _video_arrival_ready(camera, jpeg):
        gateway.note_ai_sample(camera_id, dropped=True)
        return
    async with loop_session(short_session) as db:
        camera = await run_db(db.get, Camera, camera_id)
        if camera is None or not software_ocr_enabled(camera):
            return
        await run_db(release_connection, db)
        alpr = await _run_local_alpr(db, camera, jpeg, presence=True, force=False)
        if _note_arrival_result(camera.id, alpr):
            _alpr_fp[camera_id] = fp


def _detached_camera(camera_id: int) -> Camera | None:
    """One camera row, read in a worker thread and detached (columns only)."""
    with short_session() as db:
        camera = db.get(Camera, camera_id)
        expunge = getattr(db, "expunge", None)
        if camera is not None and callable(expunge):
            try:
                expunge(camera)
            except Exception:
                pass                          # not session-bound (tests, a stub row)
        return camera


def _camera_event_config() -> tuple[set[int], list[tuple[int, int]], dict[int, str], list[int]]:
    """Which cameras the event loop services: (inactive ids, SDK specs, SDK addresses, video-only ids).

    Read in a worker thread every couple of seconds. On an Edge Node the
    database is across the network; on the event loop a slow answer froze
    this PC's barrier decisions and live video.
    """
    from app.services.modules import is_enabled
    from app.services.node_scope import camera_active_on_this_installation

    with short_session() as db:
        rows = list(db.scalars(select(Camera).where(Camera.enabled == True)).all()) if is_enabled("recognition.alpr", db) else []
        active = [c for c in rows if camera_active_on_this_installation(c, db=db)]
        active_ids = {int(c.id) for c in active}
        inactive = {int(c.id) for c in rows if int(c.id) not in active_ids}
        hvx_specs = [(int(c.id), int(c.sdk_handle)) for c in active if c.sdk_handle is not None]
        hvx_ips = {int(c.id): str(c.ip_address or "") for c in active if c.sdk_handle is not None}
        ipcam_ids = [
            int(c.id) for c in active
            if c.sdk_handle is None
            and not adapter_requires_native_stream(c.adapter_id)
            and c.status in {
                CameraStatus.VIDEO_CONNECTED.value, CameraStatus.SDK_CONNECTED.value,
            }
        ]
    return inactive, hvx_specs, hvx_ips, ipcam_ids


async def _camera_event_loop():
    """Pull QY plate callbacks and FastALPR frames so cars are not missed while the UI is idle."""
    from app.services.circuit import breaker
    from app.services.health import note_camera, note_worker_failure
    from app.config import settings as cfg

    poll = float(getattr(cfg, "camera_event_poll_seconds", 0.25) or 0.25)
    config_refresh = max(2.0, poll * 8.0)
    idle_config_refresh = max(10.0, config_refresh * 5.0)
    last_config_refresh = 0.0
    config_loaded = False
    hvx_specs: list[tuple[int, int]] = []
    hvx_ips: dict[int, str] = {}
    ipcam_ids: list[int] = []
    inactive_ids: set[int] = set()
    while True:
        try:
            now = time.monotonic()
            refresh = not config_loaded or (now - last_config_refresh) >= config_refresh
            clear_inactive_ids: set[int] = set()
            if refresh:
                new_inactive, hvx_specs, hvx_ips, ipcam_ids = await run_db(_camera_event_config)
                clear_inactive_ids = new_inactive - inactive_ids
                inactive_ids = new_inactive
                last_config_refresh = now
                config_loaded = True
            async def service_hvx(camera_id: int, handle: int) -> None:
                started_one = time.perf_counter()
                camera_breaker = breaker(f"hvx-camera-{camera_id}")
                # Software video recognition must survive an SDK/GPIO outage,
                # but it must never occupy the native capture poller.
                _schedule_local_watch(camera_id, handle)
                if not camera_breaker.allow():
                    note_camera(camera_id, sdk_callback="circuit-open")
                    return
                try:
                    # Drain callback metadata first, then process OCR/persistence
                    # in detached tasks. A slow FastALPR call cannot starve the
                    # next camera callback or GPIO edge.
                    await _drain_camera_events(camera_id, handle, defer_local_alpr=True)
                    # GPIO input reads are slow SDK calls; never let them hold
                    # up the next plate-event drain. One scan per camera at a time.
                    _schedule_coil_poll(camera_id, handle)
                    camera_breaker.success()
                    note_camera(camera_id, sdk_callback="ok", last_event_at=time.time())
                except Exception as exc:
                    camera_breaker.failure()
                    note_worker_failure("camera-events", str(exc))
                    note_camera(camera_id, sdk_callback="error")
                finally:
                    note_camera(camera_id, event_latency_ms=int((time.perf_counter() - started_one) * 1000))

            async def service_ipcam(camera_id: int) -> None:
                started_one = time.perf_counter()
                try:
                    await _maybe_local_ipcam_alpr(camera_id)
                    note_camera(camera_id, sdk_callback="local-alpr", last_event_at=time.time())
                except Exception as exc:
                    note_worker_failure("camera-events", str(exc))
                    note_camera(camera_id, sdk_callback="error")
                finally:
                    note_camera(camera_id, event_latency_ms=int((time.perf_counter() - started_one) * 1000))

            async def clear_inactive_camera(camera_id: int) -> None:
                remember_last_car(camera_id, None)
                remember_plate_box(camera_id, None)
                from app.services.recognition_runtime import runtime
                lane = runtime.lane(camera_id)
                lane.clear_current_plate()
                lane.visit.reset()
                # Scope changes must release local consumers immediately. The
                # shared database can contain this camera because another lane
                # PC owns it, so do not leave this process's decoder running
                # merely because the row is still enabled globally.
                from app.services.mediamtx_detect import stop_detect_consumer
                from app.services.mediamtx_live import stop_live_consumer
                from app.services.media_gateway import gateway
                live_task = stop_live_consumer(camera_id)
                stop_detect_consumer(camera_id)
                gateway.stop_producer(camera_id, force=True)
                if live_task is not None:
                    await asyncio.gather(live_task, return_exceptions=True)

            # Cameras are independent failure domains. Draining them serially
            # meant one slow OCR/HTTP call could delay every other gate by
            # several seconds and leave cars undetected. Service lanes
            # concurrently; the ALPR inference limit separately caps CPU work.
            jobs: list[asyncio.Task] = []
            jobs.extend(
                asyncio.create_task(service_hvx(camera_id, handle), name=f"hvx-event-{camera_id}")
                for camera_id, handle in await _live_hvx_specs(hvx_specs, hvx_ips)
            )
            jobs.extend(
                asyncio.create_task(clear_inactive_camera(camera_id), name=f"camera-idle-{camera_id}")
                for camera_id in clear_inactive_ids
            )
            jobs.extend(
                asyncio.create_task(service_ipcam(camera_id), name=f"ipcam-event-{camera_id}")
                for camera_id in ipcam_ids
            )
            if jobs:
                await asyncio.gather(*jobs, return_exceptions=True)
            from app.services.recognition_runtime import IDLE, runtime
            runtime.watchdog_once()
            absence = float(getattr(cfg, "live_plate_fresh_seconds", 4.0) or 4.0)
            for camera_id, _handle in hvx_specs:
                if coil_watch.occupied(camera_id):
                    continue
                lane = runtime.lane(camera_id)
                lane.visit.observe(presence=False, absence_seconds=absence)
                if lane.visit.state == IDLE:
                    remember_last_car(camera_id, None)
                    remember_plate_box(camera_id, None)
                    lane.clear_current_plate()
                    remember_alpr(camera_id, {})
            for camera_id in ipcam_ids:
                lane = runtime.lane(camera_id)
                if lane.inflight:
                    continue
                if not lane.visit.vehicle_present and lane.visit.state == IDLE:
                    continue
                if not coil_watch.occupied(camera_id):
                    lane.visit.observe(presence=False, absence_seconds=absence)
                if lane.visit.state == IDLE:
                    remember_last_car(camera_id, None)
                    remember_plate_box(camera_id, None)
                    lane.clear_current_plate()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            note_worker_failure("camera-events", str(exc))
            await asyncio.sleep(1.0)
            continue
        await asyncio.sleep(poll if (hvx_specs or ipcam_ids) else idle_config_refresh)


async def _ingest_camera_event(db: Session, camera: Camera) -> dict | None:
    if camera.sdk_handle is not None:
        await _drain_camera_events(int(camera.id), int(camera.sdk_handle))
    latest = latest_for_camera(db, camera.id)
    return capture_dict(latest) if latest else None
