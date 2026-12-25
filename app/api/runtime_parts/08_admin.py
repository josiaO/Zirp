@app.get("/backup")
def backup_status(db: Session = Depends(get_db), _: User = Depends(require_any("dashboard.view", "settings.manage"))):
    from app.services.backup import public_backup_status
    return public_backup_status(db)


@app.patch("/backup")
def backup_update(
    payload: BackupSettingsUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("settings.manage")),
    token: str | None = Depends(oauth2_scheme),
):
    from app.services import step_up
    from app.services.backup import changes_a_destination, public_backup_status, save_backup_settings
    if changes_a_destination(db, payload.model_dump(exclude_unset=True)):
        step_up.demand(db, token, user)       # the whole database would go to a new place
    try:
        save_backup_settings(db, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    write_audit(db, user, "backup.update", "site", "backup", "")
    db.commit()
    return public_backup_status(db)


@app.post("/backup/offline")
def backup_mark_offline(db: Session = Depends(get_db), user: User = Depends(require("settings.manage"))):
    from app.services.backup import mark_offline_saved
    status = mark_offline_saved(db)
    write_audit(db, user, "backup.offline", "site", "backup", status.get("last_offline_at") or "")
    db.commit()
    return status


@app.post("/backup/snooze")
def backup_snooze(db: Session = Depends(get_db), _: User = Depends(require_any("dashboard.view", "settings.manage"))):
    from app.services.backup import snooze_offline_reminder
    return snooze_offline_reminder(db)


@app.get("/backup/download")
def backup_download(db: Session = Depends(get_db), user: User = Depends(require("settings.manage"))):
    from starlette.background import BackgroundTask

    from app.services.backup import content_type, mark_offline_saved, temporary_dump

    # Sent from the disk, in pieces: a backup can be larger than this service may grow.
    release_connection(db)      # pg_dump has its own; do not keep one of the pool's for as long as it runs
    holder = temporary_dump(db)
    try:
        dump = holder.__enter__()
    except Exception as exc:
        raise HTTPException(409, str(exc)) from exc
    done = BackgroundTask(holder.__exit__, None, None, None)
    try:
        mark_offline_saved(db)
        write_audit(db, user, "backup.download", "site", "backup", dump.name)
        db.commit()
    except Exception:
        holder.__exit__(None, None, None)
        raise
    return FileResponse(dump, media_type=content_type(dump), filename=dump.name, background=done)


@app.post("/backup/cloud")
def backup_cloud(db: Session = Depends(get_db), user: User = Depends(require("settings.manage"))):
    from app.services.backup import push_cloud_backup
    try:
        status = push_cloud_backup(db)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
    write_audit(db, user, "backup.cloud", "site", "backup", "ok")
    db.commit()
    return status


@app.post("/backup/copy")
def backup_copy_now(db: Session = Depends(get_db), user: User = Depends(require("settings.manage"))):
    from app.services.backup import copy_newest
    from app.services.backup_copy import CopyFailed
    try:
        status = copy_newest(db)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except CopyFailed as exc:
        raise HTTPException(502, str(exc)) from exc
    write_audit(db, user, "backup.copy", "site", "backup", "ok")
    db.commit()
    return status


@app.get("/dashboard")
def dashboard_stats(db: Session = Depends(get_db), _: User = Depends(require_any("dashboard.view", "cameras.view"))):
    from app.services.cache import dashboard_cache
    from app.services.runtime import startup_state
    from app.services import figures
    from app.services.dashboard_summary import period_bounds
    from app.services.site_policy import site_policy, format_money
    from app.services.lane_status import lane_operator_status

    cached = dashboard_cache.get("overview")
    if cached is not None:
        return cached
    policy = site_policy(db)
    lanes = lane_operator_status(db)
    cams = list(db.scalars(select(Camera)).all())
    connected = sum(1 for c in cams if c.status in ("SDK_CONNECTED", "VIDEO_CONNECTED"))
    offline = sum(1 for c in cams if c.enabled and c.status in ("OFFLINE", "SDK_FAILED", "UNKNOWN"))
    registered = db.scalar(select(func.count(RegisteredVehicle.id)).where(RegisteredVehicle.enabled.is_(True))) or 0
    today = period_bounds("today", datetime.now(timezone.utc), policy)
    start, end = today["start"], today["end"]
    inside = figures.inside_now(db)
    revenue_today = figures.collected(db, start, end).amount
    review = db.scalar(
        select(func.count(AccessDecision.id)).where(AccessDecision.outcome.in_(("WAITING_RECEIPT", "DENIED_PAYMENT")))
    ) or 0
    alerts = []
    if offline:
        alerts.append(f"{offline} camera(s) not live")
    if review:
        alerts.append(f"{int(review)} recent hold/unpaid decisions")
    from app.services.retention import disk_state
    disk = disk_state()
    body = {
        "cameras": len(cams),
        "sdk_connected": connected,
        "vehicles_inside": inside.count,
        "registered_plates": int(registered),
        "entries_today": figures.entries(db, start, end),
        "exits_today": figures.exits(db, start, end).count,
        "revenue_today": float(revenue_today),
        "revenue_today_label": format_money(revenue_today, policy),
        "unpaid_active": inside.unpaid,
        "subscribers_inside": inside.count - inside.casual,
        "alerts": alerts,
        "disk": disk,
        "receipt_policies": list(RECEIPT_POLICIES),
        "runtime": {"state": startup_state(), "version": settings.app_version},
        "currency": policy.get("currency"),
        "timezone": policy.get("timezone"),
        "lanes": lanes.get("lanes") or [],
    }
    return dashboard_cache.set("overview", body)


@app.get("/dashboard/summary")
def dashboard_summary_route(
    period: str = "today",
    db: Session = Depends(get_db),
    _: User = Depends(require_any("dashboard.view", "cameras.view")),
):
    """Traffic, money and gate health for one period (today, yesterday, 7d, 30d)."""
    from app.services.cache import dashboard_cache
    from app.services.dashboard_summary import PERIODS, dashboard_summary

    if period not in PERIODS:
        raise HTTPException(422, f"period must be one of {', '.join(PERIODS)}")
    cached = dashboard_cache.get(f"summary:{period}")
    if cached is not None:
        return cached
    # Today moves every few seconds; a finished or long period can wait 30 s.
    return dashboard_cache.set(f"summary:{period}", dashboard_summary(db, period), ttl=3.0 if period == "today" else 30.0)


@app.get("/dashboard/breakdown")
def dashboard_breakdown_route(
    period: str = "today",
    db: Session = Depends(get_db),
    user: User = Depends(require_any("dashboard.view", "cameras.view")),
):
    """The period by gate, by reason and by hour, as in the back office; by person only for who may approve cash or see the Manager view."""
    from app.security import user_permissions
    from app.services.cache import dashboard_cache
    from app.services.dashboard_summary import PERIODS
    from app.services.manager_view import breakdown

    if period not in PERIODS:
        raise HTTPException(422, f"period must be one of {', '.join(PERIODS)}")
    people = bool(user_permissions(user) & {"*", "cash.approve", "manager.view"})
    key = f"breakdown:{period}:{people}"
    return dashboard_cache.get(key) or dashboard_cache.set(key, breakdown(db, period, people=people), ttl=20.0 if period == "today" else 60.0)


@app.get("/printers/status")
async def printer_status(
    db: Session = Depends(get_db),
    _: User = Depends(require_any("hardware.view", "sessions.view", "fees.view", "simulation.run")),
):
    def _settings():
        cfg = parking_settings(db)
        release_connection(db)
        return cfg

    cfg = await run_db(_settings)
    adapter = printer_adapter(cfg.get("printer_adapter"), printer_name=cfg.get("printer_name") or "")
    health = await adapter.health()
    printers = health.get("printers")
    if printers is None:
        printers = list_system_printers()

    def _signal():
        from app.infrastructure.hardware.ticket_sensor import PrinterLine
        from app.services import ticket_watch

        return ticket_watch.describe(db, PrinterLine(str(cfg.get("printer_adapter") or ""), str(cfg.get("printer_name") or "")))

    signal = await run_db(_signal)
    return {
        "ticket_taken": signal,
        "adapter_id": adapter.id,
        **health,
        "printer_name": cfg.get("printer_name") or health.get("printer_name") or "",
        "printers": printers,
        "policies": list(RECEIPT_POLICIES),
    }


@app.get("/device-alerts")
def device_alert_list(_: User = Depends(require_any("alerts.view", "hardware.view", "sessions.view", "exits.confirm"))):
    """What needs a person at the gate now, with one lamp colour and a buzzer for whatever shows it."""
    from app.services import device_alerts

    return device_alerts.describe()


@app.get("/printers/test/ticket")
def printer_test_ticket(_: User = Depends(require_any("hardware.view", "simulation.run"))):
    """How far the test ticket is: printing, take it now, taken, or not reported by this printer."""
    from app.services import ticket_watch

    return ticket_watch.test_state()


@app.post("/printers/test")
async def printer_test(
    payload: dict = Body(default_factory=dict),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("hardware.view", "simulation.run")),
):
    from app.infrastructure.hardware.printers import ReceiptDocument
    import threading

    from app.infrastructure.hardware.ticket_sensor import PrinterLine
    from app.models import utcnow
    from app.services import ticket_watch
    from app.services.ticket_settings import ticket_site_name
    from app.services.receipts import _qr_png, public_receipt_url, resolve_public_base_url
    from app.services.site_policy import format_when, site_policy

    def _settings():
        cfg = parking_settings(db)
        if "printer_adapter" in (payload or {}):
            # The printer picked on the screen, tried before it is saved.
            cfg = {**cfg, "printer_adapter": str(payload["printer_adapter"] or "simulated"),
                   "printer_name": str(payload.get("printer_name") or "")}
        base_url = resolve_public_base_url(db)
        site, now = ticket_site_name(db), format_when(utcnow(), site_policy(db), zone=True)
        release_connection(db)
        return cfg, base_url, site, now

    cfg, base_url, site, now = await run_db(_settings)
    token = "TEST"
    public_url = public_receipt_url(token, base_url=base_url)
    document = ReceiptDocument(
        site_name=site,
        plate="T000TST",
        entry_time=now,
        entry_gate="TEST",
        public_reference=token,
        public_url=public_url,
        payment_instructions="Zirp thermal printer test ticket. Scan the QR code.",
        body_text="Zirp test receipt\nPlate: T000TST\n",
        qr_payload=public_url,
        qr_png=_qr_png(public_url),
        lines=["Zirp test receipt"],
    )
    from app.services.ticket_settings import ticket_settings

    def _paper():
        cfg = ticket_settings(db)
        release_connection(db)
        return cfg

    paper = await run_db(_paper)
    # Same roll width and cut as real tickets, so a test print shows whether lines fit and the ticket comes out whole.
    document.paper_width_mm = paper["paper_width_mm"]
    document.cut_feed_mm = paper["cut_feed_mm"]
    document.ticket_size = paper["ticket_size"]
    adapter = printer_adapter(cfg.get("printer_adapter"), printer_name=cfg.get("printer_name") or "")
    line = PrinterLine(str(cfg.get("printer_adapter") or ""), str(cfg.get("printer_name") or ""))
    if ticket_watch.busy(line):
        raise HTTPException(409, "A driver is taking a ticket from this printer now. Try again in a moment.")
    if not ticket_watch.test_state().get("done", True):
        raise HTTPException(409, "A test ticket is still in the printer. Take it first.")
    before = await asyncio.to_thread(ticket_watch.begin_test, line)
    try:
        printed = await adapter.print_receipt(document)
    except BaseException:
        ticket_watch.test_failed()
        raise
    watching = before is not None and printed.status == "PRINTED"
    if watching:
        threading.Thread(target=ticket_watch.follow_test, args=(line, before), name="ticket-taken-test", daemon=True).start()
    else:
        ticket_watch.test_failed()

    def _finish():
        write_audit(db, user, "printer.test", "printer", adapter.id, printed.message)
        db.commit()

    await run_db(_finish)
    said = dict(printed.__dict__)
    if adapter.id == "simulated":
        said["message"] = "Saved as a file only. No printer is chosen, so no paper comes out."
    elif printed.status in ("ARCHIVED", "FAILED"):
        said["message"] = "The test ticket did not print. " + printed.message.split("physical printer send failed: ", 1)[-1]
    elif printed.status == "PRINTED":
        said["message"] = "Sent to the printer. If no paper came out, check its paper, its cover and that it is switched on."
    said["printed"] = printed.status == "PRINTED"
    said["watching"] = watching
    return said


@app.get("/access-plans")
def list_access_plans(db: Session = Depends(get_db), _: User = Depends(require("subscribers.view"))):
    ensure_access_plans(db)
    return [plan_dict(row) for row in db.scalars(
        select(AccessPlan).options(selectinload(AccessPlan.vehicles)).order_by(AccessPlan.id)
    ).all()]


@app.post("/access-plans")
def create_access_plan(payload: AccessPlanCreate, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    row = AccessPlan(
        name=payload.name.strip(), kind=payload.kind.strip().upper(),
        auto_open=payload.auto_open, print_receipt=payload.print_receipt,
        enabled=payload.enabled, notes=payload.notes or "",
    )
    db.add(row)
    commit_or_conflict(db, "A plan with that name already exists")
    db.refresh(row)
    write_audit(db, user, "plan.create", "access_plan", str(row.id), row.name)
    return plan_dict(row)


@app.patch("/access-plans/{plan_id}")
def update_access_plan(plan_id: int, payload: AccessPlanUpdate, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    row = db.get(AccessPlan, plan_id)
    if not row:
        raise HTTPException(404, "Plan not found")
    data = payload.model_dump(exclude_unset=True)
    if "kind" in data and data["kind"]:
        data["kind"] = str(data["kind"]).strip().upper()
    for key, value in data.items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    write_audit(db, user, "plan.update", "access_plan", str(row.id), row.name)
    return plan_dict(row)


@app.get("/vehicles")
def list_vehicles(db: Session = Depends(get_db), _: User = Depends(require("subscribers.view"))):
    ensure_access_plans(db)
    return [vehicle_dict(row) for row in db.scalars(
        select(RegisteredVehicle).options(joinedload(RegisteredVehicle.plan)).order_by(RegisteredVehicle.plate)
    ).all()]


@app.post("/vehicles")
def create_vehicle(payload: VehicleCreate, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    ensure_access_plans(db)
    plate = normalize_plate(payload.plate)
    if not plate:
        raise HTTPException(400, "Enter a number plate")
    plan_id = payload.plan_id
    if plan_id is None:
        first = db.scalar(select(AccessPlan).order_by(AccessPlan.id))
        plan_id = first.id if first else None
    if plan_id and db.get(AccessPlan, plan_id) is None:
        raise HTTPException(404, "Access plan not found")
    if payload.group_id and db.get(VehicleGroup, payload.group_id) is None:
        raise HTTPException(404, "Vehicle group not found")
    row = RegisteredVehicle(
        plate=plate, owner_name=payload.owner_name or "", plan_id=plan_id,
        enabled=payload.enabled, valid_from=payload.valid_from, valid_until=payload.valid_until,
        notes=payload.notes or "", group_id=payload.group_id or None,
    )
    db.add(row)
    commit_or_conflict(db, "That number plate is already registered")
    db.refresh(row)
    write_audit(db, user, "vehicle.register", "registered_vehicle", str(row.id), plate)
    return vehicle_dict(row)


@app.patch("/vehicles/{vehicle_id}")
def update_vehicle(vehicle_id: int, payload: VehicleUpdate, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    row = db.get(RegisteredVehicle, vehicle_id)
    if not row:
        raise HTTPException(404, "Vehicle not found")
    data = payload.model_dump(exclude_unset=True)
    if "plate" in data:
        data["plate"] = normalize_plate(data["plate"] or "")
        if not data["plate"]:
            raise HTTPException(400, "Enter a number plate")
    if data.get("plan_id") and db.get(AccessPlan, data["plan_id"]) is None:
        raise HTTPException(404, "Access plan not found")
    if "group_id" in data:
        data["group_id"] = data["group_id"] or None
        if data["group_id"] and db.get(VehicleGroup, data["group_id"]) is None:
            raise HTTPException(404, "Vehicle group not found")
    for key, value in data.items():
        setattr(row, key, value)
    commit_or_conflict(db, "That number plate is already registered")
    db.refresh(row)
    write_audit(db, user, "vehicle.update", "registered_vehicle", str(row.id), row.plate)
    return vehicle_dict(row)


@app.post("/vehicles/bulk")
def create_vehicles_bulk(payload: VehicleBulkCreate, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    """Register many plates at once. One bad row does not skip the others that succeed."""
    from app.core.plate import normalize_plate as norm
    ensure_access_plans(db)
    created = []
    errors = []
    for index, item in enumerate(payload.vehicles):
        plate = norm(item.plate)
        if not plate:
            errors.append({"index": index, "error": "Enter a number plate"})
            continue
        plan_id = item.plan_id
        if plan_id is None:
            first = db.scalar(select(AccessPlan).order_by(AccessPlan.id))
            plan_id = first.id if first else None
        if plan_id and db.get(AccessPlan, plan_id) is None:
            errors.append({"index": index, "plate": plate, "error": "Access plan not found"})
            continue
        row = RegisteredVehicle(
            plate=plate, owner_name=item.owner_name or "", plan_id=plan_id,
            enabled=item.enabled, valid_from=item.valid_from, valid_until=item.valid_until,
            notes=item.notes or "", group_id=item.group_id or None,
        )
        db.add(row)
        try:
            db.commit()
            db.refresh(row)
        except IntegrityError:
            db.rollback()
            errors.append({"index": index, "plate": plate, "error": "That number plate is already registered"})
            continue
        write_audit(db, user, "vehicle.register", "registered_vehicle", str(row.id), plate)
        db.commit()
        created.append(vehicle_dict(row))
    return {"ok": True, "created": created, "errors": errors}


@app.post("/vehicles/bulk-delete")
def delete_vehicles_bulk(payload: VehicleBulkDelete, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    deleted = []
    for vehicle_id in payload.ids:
        row = db.get(RegisteredVehicle, int(vehicle_id))
        if row is None:
            continue
        plate = row.plate
        db.delete(row)
        deleted.append(vehicle_id)
        write_audit(db, user, "vehicle.delete", "registered_vehicle", str(vehicle_id), plate)
    db.commit()
    return {"ok": True, "deleted": deleted}


@app.delete("/vehicles/{vehicle_id}")
def delete_vehicle(vehicle_id: int, db: Session = Depends(get_db), user: User = Depends(require("subscribers.manage"))):
    row = db.get(RegisteredVehicle, vehicle_id)
    if not row:
        raise HTTPException(404, "Vehicle not found")
    plate = row.plate
    db.delete(row)
    db.commit()
    write_audit(db, user, "vehicle.delete", "registered_vehicle", str(vehicle_id), plate)
    return {"ok": True}


@app.get("/vehicles/lookup/{plate}")
def lookup_vehicle(plate: str, db: Session = Depends(get_db), _: User = Depends(require("subscribers.view"))):
    return lookup_entitlement(db, plate).__dict__


@app.get("/roles")
def list_roles(db: Session = Depends(get_db), _: User = Depends(require("users.view"))):
    return [{"id": r.id, "name": r.name, "permissions": sorted(r.permissions()), "system_role": r.system_role}
            for r in db.scalars(select(Role).order_by(Role.id)).all()]


from app.services.owner_alerts import user_changed


@app.get("/users")
def list_users(db: Session = Depends(get_db), _: User = Depends(require("users.view"))):
    return [user_dict(u) for u in load_users(db)]


@app.get("/users/{user_id}")
def get_user(user_id: int, db: Session = Depends(get_db), _: User = Depends(require("users.view"))):
    user = load_user(db, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    return user_dict(user)


@app.post("/users")
def add_user(payload: UserCreate, db: Session = Depends(get_db), actor: User = Depends(require_confirmed("users.manage"))):
    user = create_user(
        db,
        username=payload.username.strip(),
        full_name=payload.full_name.strip(),
        password=payload.password,
        status=payload.status,
        roles=payload.roles,
    )
    write_audit(db, actor, "user.create", "user", str(user.id), f"Created {user.username}")
    created = user_dict(user)
    user_changed(db, actor, None, created)
    return created


@app.patch("/users/{user_id}")
def patch_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db), actor: User = Depends(require_confirmed("users.manage"))):
    user = load_user(db, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    before = user_dict(user)
    user = update_user(
        db,
        user,
        full_name=payload.full_name,
        password=payload.password,
        status=payload.status,
        roles=payload.roles,
        must_change=user_id != actor.id,
    )
    after = user_dict(user)
    fields = [name for name in ("full_name", "status") if before[name] != after[name]] + (["password"] if payload.password else [])
    if set(before["roles"]) != set(after["roles"]):
        fields.append(f"roles {'+'.join(sorted(before['roles'])) or 'none'} -> {'+'.join(sorted(after['roles'])) or 'none'}")
    write_audit(db, actor, "user.update", "user", str(user.id), f"Updated {user.username}: {', '.join(fields) or 'nothing'}")
    user_changed(db, actor, before, after, password=bool(payload.password))
    return after


@app.delete("/users/{user_id}")
def remove_user(user_id: int, db: Session = Depends(get_db), actor: User = Depends(require_confirmed("users.manage"))):
    user = load_user(db, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    username, before = user.username, user_dict(user)
    delete_user(db, user, actor.id)
    write_audit(db, actor, "user.delete", "user", str(user_id), f"Deleted {username}")
    user_changed(db, actor, before, None)
    return {"ok": True}


@app.get("/audit")
def audits(db: Session = Depends(get_db), _: User = Depends(require("audit.view"))):
    from app.models import AuditLog
    rows=db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(200)).all()
    return [{"id":x.id,"user_id":x.user_id,"action":x.action,"target_type":x.target_type,"target_id":x.target_id,"detail":x.detail,"created_at":x.created_at,
             "actor":x.actor or "","client_ip":x.client_ip or "","machine":x.machine or "","sealed":x.seal_seq is not None} for x in rows]


@app.get("/audit/verify")
def verify_audit(db: Session = Depends(get_db), _: User = Depends(require("audit.view"))):
    """Whether any sealed audit row was changed or removed outside Zirp."""
    from app.services.audit_chain import verify
    return verify(db)


# Subsystem route registration lives beside the subsystem, while this module
# remains the stable ASGI/compatibility entry point.  The explicit handler map
# makes the migration seam auditable and preserves ``app.api_main`` imports.
from app.api.registry import register_subsystem_routers

register_subsystem_routers(app, globals())
