"""Access plans and registered plates. Registered plates auto-open; casuals use receipts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.plate import correct_ocr_confusions, normalize_plate, plate_similarity
from app.domain.site import DEFAULT_SITE_ID
from app.models import AccessPlan, RegisteredVehicle, as_utc, utcnow

REGISTERED_FUZZY_MIN = 0.85

DEFAULT_PLANS = (
    {"name": "Monthly Tenant", "kind": "MONTHLY", "auto_open": True, "print_receipt": False},
    {"name": "Annual Tenant", "kind": "ANNUAL", "auto_open": True, "print_receipt": False},
    {"name": "Staff", "kind": "STAFF", "auto_open": True, "print_receipt": False},
    {"name": "VIP", "kind": "VIP", "auto_open": True, "print_receipt": False},
    {"name": "Contractor", "kind": "CONTRACTOR", "auto_open": True, "print_receipt": True},
)


@dataclass
class Entitlement:
    kind: str = "CASUAL"
    auto_open: bool = False
    print_receipt: bool = False
    plan_id: int | None = None
    plan_name: str = ""
    vehicle_id: int | None = None
    owner_name: str = ""
    plate: str = ""
    # Linked vehicles: the authorization group this car shares an entitlement with.
    group_id: int | None = None
    group_name: str = ""
    group_kind: str = ""
    company_name: str = ""
    belongs_to: str = ""          # "Company: ACME Ltd" / "Private: J. Owner" for the operator
    # Temporary visitor authorization (no registered vehicle).
    visitor_pass_id: int | None = None
    visitor_name: str = ""
    host_name: str = ""

    @property
    def registered(self) -> bool:
        return self.kind != "CASUAL" and (self.vehicle_id is not None or self.visitor_pass_id is not None)


def ensure_access_plans(db: Session, *, site_id: int = DEFAULT_SITE_ID) -> list[AccessPlan]:
    rows = list(db.scalars(
        select(AccessPlan).where(AccessPlan.site_id == site_id).order_by(AccessPlan.id)
    ).all())
    if rows:
        return rows
    for spec in DEFAULT_PLANS:
        db.add(AccessPlan(site_id=site_id, **spec))
    db.commit()
    return list(db.scalars(
        select(AccessPlan).where(AccessPlan.site_id == site_id).order_by(AccessPlan.id)
    ).all())


def _in_window(vehicle: RegisteredVehicle, at: datetime) -> bool:
    now_ts = (as_utc(at) or utcnow()).timestamp()
    start = as_utc(vehicle.valid_from)
    finish = as_utc(vehicle.valid_until)
    if start is not None and start.timestamp() > now_ts:
        return False
    if finish is not None and finish.timestamp() < now_ts:
        return False
    return True


def _fuzzy_match_vehicle(
    db: Session,
    plate: str,
    *,
    at: datetime | None = None,
    min_similarity: float = REGISTERED_FUZZY_MIN,
    site_id: int = DEFAULT_SITE_ID,
) -> RegisteredVehicle | None:
    """Match OCR reads that are close to a saved plate (1–2 character edits)."""
    now = at or utcnow()
    best: RegisteredVehicle | None = None
    best_score = 0.0
    for row in db.scalars(
        select(RegisteredVehicle)
        .options(joinedload(RegisteredVehicle.plan))
        .where(
            RegisteredVehicle.site_id == site_id,
            RegisteredVehicle.enabled.is_(True),
        )
    ):
        if not _in_window(row, now):
            continue
        plan = row.plan
        if plan is not None and not plan.enabled:
            continue
        score = plate_similarity(plate, row.plate)
        if score >= min_similarity and score > best_score:
            best_score = score
            best = row
    return best


def lookup_entitlement(
    db: Session,
    plate: str,
    *,
    at: datetime | None = None,
    site_id: int = DEFAULT_SITE_ID,
    strict: bool = False,
) -> Entitlement:
    plate = normalize_plate(plate)
    if not plate:
        return Entitlement()
    vehicle = db.scalar(
        select(RegisteredVehicle)
        .options(joinedload(RegisteredVehicle.plan))
        .where(
            RegisteredVehicle.site_id == site_id,
            RegisteredVehicle.plate == plate,
        )
    )
    if vehicle is None and strict:
        # Automatic barrier authority must not be granted from a fuzzy plate
        # guess. Recognition may reach a stable exact plate before calling us;
        # otherwise the vehicle follows the normal casual/operator fallback.
        # Visitor passes are exact-plate only too.
        return _visitor_entitlement(db, plate, at=at, site_id=site_id) or Entitlement(plate=plate)
    if vehicle is None:
        known = [
            row.plate
            for row in db.scalars(select(RegisteredVehicle).where(
                RegisteredVehicle.site_id == site_id,
                RegisteredVehicle.enabled.is_(True),
            )).all()
        ]
        from app.services.site_policy import site_policy

        validation = str(site_policy(db).get("plate_validation") or "NONE")
        fixed = correct_ocr_confusions(plate, known_plates=known, policy=validation)
        if fixed.get("plate") and fixed["plate"] != plate:
            vehicle = db.scalar(
                select(RegisteredVehicle)
                .options(joinedload(RegisteredVehicle.plan))
                .where(
                    RegisteredVehicle.site_id == site_id,
                    RegisteredVehicle.plate == fixed["plate"],
                )
            )
    if vehicle is None:
        vehicle = _fuzzy_match_vehicle(db, plate, at=at, site_id=site_id)
    if vehicle is None:
        return _visitor_entitlement(db, plate, at=at, site_id=site_id) or Entitlement(plate=plate)
    if not vehicle.enabled:
        return Entitlement(plate=plate)
    now = at or utcnow()
    if not _in_window(vehicle, now):
        return Entitlement(plate=plate, owner_name=vehicle.owner_name, vehicle_id=vehicle.id)
    plan = vehicle.plan
    if plan is not None and not plan.enabled:
        return Entitlement(plate=plate, owner_name=vehicle.owner_name, vehicle_id=vehicle.id)
    group = _group_for(db, vehicle)
    if group is not None and not group.enabled:
        # A suspended group suspends every member's entitlement.
        return Entitlement(plate=plate, owner_name=vehicle.owner_name, vehicle_id=vehicle.id)
    if group is not None and getattr(group, "billing", "MANUAL") == "SUBSCRIPTION":
        # Access is what was paid for: a period covering now, at the bought
        # plan's access level. No paid period = an ordinary paying visitor.
        from app.models import SubscriptionPlan
        from app.services.subscriptions import active_subscription

        sub = active_subscription(db, group.id, at=now)
        if sub is None:
            return Entitlement(plate=plate, owner_name=vehicle.owner_name, vehicle_id=vehicle.id, **_group_fields(group))
        bought = db.get(SubscriptionPlan, sub.plan_id)
        if bought is not None and bought.access_plan_id:
            plan = db.get(AccessPlan, bought.access_plan_id) or plan
        kind = ((plan.kind if plan else "") or (bought.name.upper() if bought else "") or "SUBSCRIBER")[:40]
        return Entitlement(
            kind=kind,
            auto_open=True if plan is None else bool(plan.auto_open),
            print_receipt=bool(plan.print_receipt) if plan else False,
            plan_id=plan.id if plan else None,
            plan_name=(bought.name if bought else (plan.name if plan else "")),
            vehicle_id=vehicle.id,
            owner_name=vehicle.owner_name,
            plate=vehicle.plate,
            **_group_fields(group),
        )
    kind = (plan.kind if plan else "SUBSCRIBER") or "SUBSCRIBER"
    return Entitlement(
        kind=kind,
        auto_open=True if plan is None else bool(plan.auto_open),
        print_receipt=bool(plan.print_receipt) if plan else False,
        plan_id=plan.id if plan else None,
        plan_name=plan.name if plan else "",
        vehicle_id=vehicle.id,
        owner_name=vehicle.owner_name,
        plate=vehicle.plate,
        **_group_fields(group),
    )


def _group_for(db: Session, vehicle: RegisteredVehicle):
    group_id = getattr(vehicle, "group_id", None)
    if not group_id:
        return None
    from app.models import VehicleGroup

    return db.get(VehicleGroup, int(group_id))


def _group_fields(group) -> dict:
    if group is None:
        return {}
    from app.services.vehicle_groups import group_display

    return {
        "group_id": group.id,
        "group_name": group.name,
        "group_kind": group.kind,
        "company_name": group.company_name or "",
        "belongs_to": group_display(group),
    }


def _visitor_entitlement(db: Session, plate: str, *, at: datetime | None, site_id: int) -> Entitlement | None:
    """A valid temporary visitor pass for this exact plate, if any."""
    from app.services.vehicle_groups import active_visitor_pass, group_display

    row = active_visitor_pass(db, plate, at=at, site_id=site_id)
    if row is None:
        return None
    host = None
    if row.host_group_id:
        from app.models import VehicleGroup

        host = db.get(VehicleGroup, int(row.host_group_id))
    host_name = row.host_name or ((host.company_name or host.name) if host is not None else "")
    return Entitlement(
        kind="VISITOR",
        auto_open=True,
        print_receipt=False,
        plate=row.plate,
        owner_name=row.visitor_name or "",
        visitor_pass_id=row.id,
        visitor_name=row.visitor_name or "",
        host_name=host_name,
        company_name=(host.company_name or host.name) if host is not None and host.kind == "FLEET" else "",
        belongs_to=(f"Visitor of {host_name}" if host_name else "Visitor") + (f" ({group_display(host)})" if host else ""),
    )


def plan_dict(row: AccessPlan) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "auto_open": bool(row.auto_open),
        "print_receipt": bool(row.print_receipt),
        "enabled": bool(row.enabled),
        "notes": row.notes or "",
        "vehicle_count": len(row.vehicles or []),
    }


def vehicle_dict(row: RegisteredVehicle) -> dict:
    return {
        "id": row.id,
        "plate": row.plate,
        "owner_name": row.owner_name or "",
        "plan_id": row.plan_id,
        "group_id": getattr(row, "group_id", None),
        **_vehicle_group_labels(getattr(row, "group", None)),
        "plan_name": row.plan.name if row.plan else "",
        "plan_kind": row.plan.kind if row.plan else "",
        "auto_open": bool(row.plan.auto_open) if row.plan else True,
        "enabled": bool(row.enabled),
        "valid_from": row.valid_from.isoformat() if row.valid_from else None,
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "notes": row.notes or "",
    }


def _vehicle_group_labels(group) -> dict:
    """Who a registered car belongs to, for lists and the gate screen."""
    if group is None:
        return {"group_name": "", "group_kind": "", "company_name": "", "belongs_to": ""}
    from app.services.vehicle_groups import group_display

    return {
        "group_name": group.name,
        "group_kind": group.kind,
        "company_name": group.company_name or "",
        "belongs_to": group_display(group),
    }
