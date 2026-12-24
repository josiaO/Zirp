"""Persist parking sessions through the domain lifecycle.

Parking authority is the database: transactions and constraints, not
process-global maps. Callers drive events. Camera and barrier adapters
stay out of this module.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session

from app.domain.parking import OPEN_STORED, STORED_CLOSED
from app.domain.parking_engine import (
    ACTIVE,
    AUTHORIZATION_DECISION,
    AUTHORIZED,
    CLOSED,
    DENIED_PAYMENT_REQUIRED,
    ENTRY_AUTHORIZED,
    ENTRY_CANCELLED,
    EXIT_GATE_OPEN_REQUESTED,
    EXIT_VEHICLE_DETECTED,
    EXIT_VEHICLE_PASSED,
    GATE_OPEN_REQUESTED,
    IDENTITY_RESOLVED,
    InvalidTransition,
    LanePolicy,
    RECEIPT_PRESENTED,
    RECEIPT_PRINTING,
    RECEIPT_TAKEN,
    SESSION_CREATED,
    SESSION_RESOLVED,
    TARIFF_CALCULATED,
    VEHICLE_DETECTED,
    VEHICLE_PASSED,
    apply_transition,
    infer_lifecycle,
    stored_status_for,
)
from app.domain.receipt_engine import new_human_reference, new_public_token
from app.domain.recognition import NormalizedRecognitionEvent
from app.domain.site import DEFAULT_SITE_ID
from app.core.plate import plate_similarity
from app.config import settings
from app.models import ParkingEntryClaim, ParkingSession, as_utc, utcnow


def _policy(**over) -> LanePolicy:
    if isinstance(over.get("policy"), LanePolicy):
        return over["policy"]
    production = str(getattr(settings, "deployment_profile", "DEVELOPMENT") or "DEVELOPMENT").upper() != "DEVELOPMENT"
    return LanePolicy(
        receipt_required_before_open=bool(over.get("receipt_required_before_open", False)),
        passage_sensing=str(over.get("passage_sensing") or ("WAIT_FOR_PASSAGE" if production else "OPEN_COMMAND_COUNTS_AS_PASSED")),
        subscriber_skip_receipt=over.get("subscriber_skip_receipt", True),
    )


def _current(row: ParkingSession) -> str:
    return row.lifecycle or infer_lifecycle(row.status, side=row.lane_direction)


def _commit_transition(db: Session, row: ParkingSession, target: str, policy: LanePolicy, *, evidence: str = "") -> ParkingSession:
    current = _current(row)
    nxt = apply_transition(current, target, policy, parker_kind=row.parker_kind)
    if nxt == current and row.lifecycle == target:
        return row
    row.lifecycle = nxt
    receipt_required = bool(policy.receipt_required_before_open) and (row.parker_kind or "CASUAL").upper() == "CASUAL"
    row.status = stored_status_for(nxt, previous=row.status, receipt_required=receipt_required)
    row.updated_at = utcnow()
    if nxt == RECEIPT_PRINTING and not row.receipt_printed_at:
        row.receipt_status = row.receipt_status or "PRINTING"
    if nxt == RECEIPT_PRESENTED:
        row.receipt_status = "PRINTED"
        row.receipt_printed_at = row.receipt_printed_at or utcnow()
    if nxt == RECEIPT_TAKEN:
        row.receipt_status = "TAKEN"
        row.receipt_taken_at = row.receipt_taken_at or utcnow()
    if nxt == CLOSED:
        row.status = "CLOSED"
        row.exit_time = row.exit_time or utcnow()
        row.closed_at = row.closed_at or utcnow()
    if nxt == ENTRY_CANCELLED:
        row.status = "CLOSED"
        row.closed_at = row.closed_at or utcnow()
    if nxt in (CLOSED, ENTRY_CANCELLED) and getattr(row, "authorization_group_id", None):
        # Linked vehicles: the group slot is released (or kept locked) in the
        # same transaction that closes the visit, according to the evidence.
        from app.domain import vehicle_groups as vg
        from app.services.vehicle_groups import on_session_closed

        if nxt == ENTRY_CANCELLED:
            evidence = vg.EV_ENTRY_NOT_OPENED if not (row.open_command_uuid or "") else vg.EV_UNCONFIRMED
        on_session_closed(db, row, evidence=evidence or vg.EV_UNCONFIRMED)
    db.commit()
    db.refresh(row)
    return row


def _allocate_identity(db: Session) -> tuple[str, str]:
    for _ in range(8):
        token = new_public_token()
        ref = new_human_reference()
        taken_token = db.scalar(select(ParkingSession.id).where(ParkingSession.public_token == token))
        taken_ref = db.scalar(select(ParkingSession.id).where(ParkingSession.human_reference == ref))
        if taken_token is None and taken_ref is None:
            return token, ref
    raise RuntimeError("Could not allocate a unique receipt token")


def session_by_entry_event(db: Session, site_id: int, event_id: str) -> ParkingSession | None:
    if not event_id:
        return None
    site_id = int(site_id or DEFAULT_SITE_ID)
    return db.scalar(
        select(ParkingSession).where(
            ParkingSession.site_id == site_id, ParkingSession.entry_event_id == event_id
        )
    )


def session_by_visit(
    db: Session,
    *,
    site_id: int,
    camera_id: int | None,
    visit_id: str,
) -> ParkingSession | None:
    if not visit_id or camera_id is None:
        return None
    site_id = int(site_id or DEFAULT_SITE_ID)
    return db.scalar(
        select(ParkingSession).where(
            ParkingSession.site_id == int(site_id),
            ParkingSession.camera_id == int(camera_id),
            ParkingSession.visit_id == str(visit_id),
        )
    )


def _claim_for_visit(
    db: Session,
    *,
    site_id: int,
    camera_id: int | None,
    visit_id: str,
) -> ParkingEntryClaim | None:
    if not visit_id or camera_id is None:
        return None
    site_id = int(site_id or DEFAULT_SITE_ID)
    return db.scalar(
        select(ParkingEntryClaim).where(
            ParkingEntryClaim.site_id == int(site_id),
            ParkingEntryClaim.camera_id == int(camera_id),
            ParkingEntryClaim.visit_id == str(visit_id),
        )
    )


def _session_from_claim(db: Session, claim: ParkingEntryClaim | None) -> ParkingSession | None:
    if claim is None or not claim.session_id:
        return None
    return db.get(ParkingSession, int(claim.session_id))


def _existing_entry(
    db: Session,
    *,
    site_id: int,
    event_id: str,
    plate: str,
    camera_id: int | None,
    lane_id: int | None,
    visit_id: str = "",
) -> ParkingSession | None:
    found = session_by_visit(db, site_id=site_id, camera_id=camera_id, visit_id=visit_id)
    if found is not None:
        return found
    found = _session_from_claim(db, _claim_for_visit(db, site_id=site_id, camera_id=camera_id, visit_id=visit_id))
    if found is not None:
        return found
    found = session_by_entry_event(db, site_id, event_id)
    if found is not None:
        return found
    found = active_for_plate(db, plate, site_id=site_id)
    if found is not None:
        return found
    return recent_similar_entry(
        db,
        plate,
        site_id=site_id,
        camera_id=camera_id,
        lane_id=lane_id,
        visit_id=visit_id,
    )


def active_for_plate(
    db: Session,
    plate: str,
    *,
    site_id: int = DEFAULT_SITE_ID,
    for_update: bool = False,
) -> ParkingSession | None:
    plate = (plate or "").strip().upper()
    if not plate:
        return None
    site_id = int(site_id or DEFAULT_SITE_ID)
    stmt = (
        select(ParkingSession)
        .where(
            ParkingSession.site_id == site_id,
            ParkingSession.plate == plate,
            ParkingSession.status.in_(tuple(OPEN_STORED)),
        )
        .order_by(ParkingSession.id.desc())
    )
    if for_update:
        # PostgreSQL production: serialize competing exit-lane claims for the
        # same active session. SQLite ignores FOR UPDATE and remains suitable
        # for local development/tests, not multi-lane production authority.
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def recent_similar_entry(
    db: Session,
    plate: str,
    *,
    site_id: int,
    camera_id: int | None,
    lane_id: int | None,
    visit_id: str = "",
) -> ParkingSession | None:
    """Collapse near-identical OCR reads from the same physical approach.

    Exact duplicate protection is enforced by database indexes. This extra
    guard handles the practical OCR case where one vehicle is read as
    T385DQP and, a moment later, T385DOP before it has left the entry lane.
    It is deliberately lane/camera and visit scoped so two legitimate
    similar registrations elsewhere are never merged.
    """
    if camera_id is None and lane_id is None:
        return None
    site_id = int(site_id or DEFAULT_SITE_ID)
    now = utcnow()
    window = float(getattr(settings, "entry_dedupe_seconds", 3.0) or 3.0)
    threshold = float(getattr(settings, "entry_dedupe_similarity", 0.85) or 0.85)
    stmt = (
        select(ParkingSession)
        .where(
            ParkingSession.site_id == int(site_id),
            ParkingSession.status.in_(tuple(OPEN_STORED)),
        )
        .order_by(ParkingSession.id.desc())
        .limit(20)
    )
    # PostgreSQL serializes competing entry claims; SQLite development still
    # relies on the unique exact-plate/event/visit indexes.
    try:
        if db.get_bind().dialect.name != "sqlite":
            stmt = stmt.with_for_update()
    except Exception:
        pass
    visit_id = str(visit_id or "")
    for row in db.scalars(stmt).all():
        same_approach = (
            (camera_id is not None and row.camera_id == camera_id)
            or (lane_id is not None and row.entry_lane_id == lane_id)
        )
        if not same_approach:
            continue
        if visit_id and str(getattr(row, "visit_id", "") or "") == visit_id:
            if plate_similarity(row.plate, plate) >= threshold or not plate:
                return row
            return row
        created = as_utc(row.created_at)
        if created is None:
            continue
        age = (now - created).total_seconds()
        if age < 0 or age > window:
            continue
        if plate_similarity(row.plate, plate) >= threshold:
            return row
    return None


def start_entry(
    db: Session,
    *,
    plate: str,
    event_id: str,
    site_id: int = DEFAULT_SITE_ID,
    plate_raw: str = "",
    gate_id: int | None = None,
    lane_id: int | None = None,
    camera_id: int | None = None,
    image_ref: str = "",
    parker_kind: str = "CASUAL",
    policy: LanePolicy | None = None,
    visit_id: str = "",
    entitlement: Any = None,
) -> tuple[ParkingSession, bool]:
    """Create or reuse a site session for one recognition/presence event.

    Returns ``(session, created)``. Same ``event_id``, ``visit_id``, or an
    already-open plate at this site is reused (no second session). The
    ``parking_entry_claims`` unique constraint is the concurrent authority.

    With an ``entitlement`` for a linked vehicle, the authorization-group slot
    is claimed in the same transaction as the session insert; when the group
    is full ``GroupOccupied`` is raised and no session is created. A visitor
    pass entry is counted in the same transaction (``VisitorPassExhausted``).
    """
    policy = policy or LanePolicy()
    site_id = int(site_id or DEFAULT_SITE_ID)
    plate = (plate or "").strip().upper()
    visit_id = str(visit_id or "")
    if not plate:
        raise ValueError("No number plate")
    # Freeze the commercial terms at entry.  Exit must not re-price an
    # existing visit because an operator edited the tariff or timezone later.
    from app.services.fee_engine import load_active_rules
    from app.services.site_policy import site_policy
    tariff_rules = dict(load_active_rules(db, getattr(settings, "fee_car_type", "Car1") or "Car1", site_id=site_id))
    tariff_rules.setdefault(
        "timezone",
        str(site_policy(db).get("timezone") or getattr(settings, "site_timezone", "UTC") or "UTC"),
    )
    existing = _existing_entry(
        db,
        site_id=site_id,
        event_id=event_id,
        plate=plate,
        camera_id=camera_id,
        lane_id=lane_id,
        visit_id=visit_id,
    )
    if existing is not None:
        return existing, False
    registered = entitlement is not None and bool(getattr(entitlement, "registered", False))
    group_id = getattr(entitlement, "group_id", None) if registered else None
    vehicle_id = getattr(entitlement, "vehicle_id", None) if registered else None
    visitor_pass_id = getattr(entitlement, "visitor_pass_id", None) if registered else None
    row = None
    for attempt in range(3):
        row, outcome = _insert_entry(
            db, site_id=site_id, plate=plate, plate_raw=plate_raw, gate_id=gate_id, camera_id=camera_id,
            lane_id=lane_id, tariff_rules=tariff_rules, policy=policy, parker_kind=parker_kind,
            event_id=event_id, visit_id=visit_id, image_ref=image_ref, entitlement=entitlement if registered else None,
            group_id=group_id, vehicle_id=vehicle_id, visitor_pass_id=visitor_pass_id,
            last_attempt=attempt == 2,
        )
        if outcome == "retry":
            continue
        if outcome == "duplicate":
            return row, False
        break
    _commit_transition(db, row, IDENTITY_RESOLVED, policy)
    _commit_transition(db, row, SESSION_CREATED, policy)
    from app.services.lane_timing import mark
    mark("session_created", session_id=row.id)
    return row, True


def _insert_entry(
    db: Session,
    *,
    site_id: int,
    plate: str,
    plate_raw: str,
    gate_id: int | None,
    camera_id: int | None,
    lane_id: int | None,
    tariff_rules: dict,
    policy: LanePolicy,
    parker_kind: str,
    event_id: str,
    visit_id: str,
    image_ref: str,
    entitlement: Any,
    group_id: int | None,
    vehicle_id: int | None,
    visitor_pass_id: int | None,
    last_attempt: bool,
) -> tuple[ParkingSession | None, str]:
    """One insert attempt. Returns (row, "created" | "duplicate" | "retry")."""
    from app.domain.vehicle_groups import GroupOccupied, VisitorPassExhausted

    token, human = _allocate_identity(db)
    row = ParkingSession(
        site_id=site_id,
        plate=plate,
        plate_raw=(plate_raw or plate)[:32],
        plate_status="RESOLVED",
        gate_id=gate_id,
        entry_gate_id=gate_id,
        camera_id=camera_id,
        entry_lane_id=lane_id,
        lane_direction="ENTRY",
        car_type=str(tariff_rules.get("car_type") or getattr(settings, "fee_car_type", "Car1") or "Car1"),
        currency=str(tariff_rules.get("currency") or getattr(settings, "fee_currency", "TZS") or "TZS"),
        tariff_rules=tariff_rules,
        status="WAITING_RECEIPT" if policy.receipt_required_before_open and parker_kind.upper() == "CASUAL" else "ACTIVE",
        lifecycle=VEHICLE_DETECTED,
        public_token=token,
        human_reference=human,
        entry_event_id=event_id or "",
        visit_id=visit_id,
        entry_image_ref=image_ref or "",
        parker_kind=parker_kind or "CASUAL",
        receipt_status="",
    )
    if entitlement is not None:
        row.access_plan_id = getattr(entitlement, "plan_id", None)
        row.vehicle_id = vehicle_id
        row.authorization_group_id = group_id
        row.visitor_pass_id = visitor_pass_id
    db.add(row)
    try:
        if visit_id and camera_id is not None:
            db.add(ParkingEntryClaim(
                site_id=int(site_id),
                camera_id=int(camera_id),
                visit_id=visit_id,
                plate=plate,
                event_id=event_id or "",
            ))
        db.flush()
        if visit_id and camera_id is not None:
            claim = _claim_for_visit(db, site_id=site_id, camera_id=camera_id, visit_id=visit_id)
            if claim is not None and not claim.session_id:
                claim.session_id = row.id
        if group_id:
            from app.services.vehicle_groups import claim_for_session

            claim_for_session(db, session=row, group_id=int(group_id), vehicle_id=vehicle_id, plate=plate)
        if visitor_pass_id:
            from app.services.vehicle_groups import consume_visitor_entry

            consume_visitor_entry(db, int(visitor_pass_id))
        db.commit()
        db.refresh(row)
    except (GroupOccupied, VisitorPassExhausted):
        db.rollback()
        raise
    except (IntegrityError, InvalidRequestError):
        db.rollback()
        dup = _existing_entry(
            db,
            site_id=site_id,
            event_id=event_id,
            plate=plate,
            camera_id=camera_id,
            lane_id=lane_id,
            visit_id=visit_id,
        )
        if dup is None:
            if group_id and not last_attempt:
                # Lost a concurrent race for the group's slot: re-read the
                # group; the next attempt raises GroupOccupied if it is full.
                return None, "retry"
            raise
        return dup, "duplicate"
    except Exception:
        db.rollback()
        dup = _existing_entry(
            db,
            site_id=site_id,
            event_id=event_id,
            plate=plate,
            camera_id=camera_id,
            lane_id=lane_id,
            visit_id=visit_id,
        )
        if dup is None:
            raise
        return dup, "duplicate"
    return row, "created"


def start_entry_from_recognition(
    db: Session,
    event: NormalizedRecognitionEvent | dict[str, Any],
    *,
    gate_id: int | None = None,
    policy: LanePolicy | None = None,
    parker_kind: str = "CASUAL",
    entitlement: Any = None,
) -> tuple[ParkingSession | None, bool]:
    """Create a session only from a normalized recognition event.

    LOW-confidence, held, or incomplete events return ``(None, False)``.
    """
    rec = event if isinstance(event, NormalizedRecognitionEvent) else NormalizedRecognitionEvent.from_mapping(event)
    candidate = rec.as_entry_candidate()
    if candidate is None:
        return None, False
    site_id = int(candidate["site_id"] or DEFAULT_SITE_ID)
    rec_dict = rec.as_dict() if hasattr(rec, "as_dict") else {}
    visit_id = str(candidate.get("visit_id") or rec_dict.get("visit_id") or getattr(rec, "visit_id", "") or "")
    return start_entry(
        db,
        plate=str(candidate["plate_normalized"]),
        event_id=str(candidate["event_id"]),
        site_id=site_id,
        plate_raw=str(candidate.get("plate_raw") or ""),
        gate_id=gate_id,
        lane_id=candidate.get("lane_id"),
        camera_id=candidate.get("camera_id"),
        image_ref=str(candidate.get("image_ref") or ""),
        parker_kind=parker_kind,
        policy=policy,
        visit_id=visit_id,
        entitlement=entitlement,
    )


def advance(db: Session, row: ParkingSession, target: str, *, policy: LanePolicy | None = None,
            evidence: str = "") -> ParkingSession:
    return _commit_transition(db, row, target, policy or LanePolicy(), evidence=evidence)


def complete_casual_entry(db: Session, row: ParkingSession, *, policy: LanePolicy | None = None) -> ParkingSession:
    """Drive SESSION_CREATED through ACTIVE using lane policy (no hardware)."""
    policy = policy or LanePolicy()
    subscriber = (row.parker_kind or "CASUAL").upper() not in {"CASUAL", ""}
    if policy.receipt_required_before_open and not subscriber:
        for step in (RECEIPT_PRINTING, RECEIPT_PRESENTED, RECEIPT_TAKEN, ENTRY_AUTHORIZED, GATE_OPEN_REQUESTED):
            row = advance(db, row, step, policy=policy)
    else:
        row = advance(db, row, ENTRY_AUTHORIZED, policy=policy)
        row = advance(db, row, GATE_OPEN_REQUESTED, policy=policy)
    if policy.passage_fallback():
        row = advance(db, row, ACTIVE, policy=policy)
    else:
        row = advance(db, row, VEHICLE_PASSED, policy=policy)
        row = advance(db, row, ACTIVE, policy=policy)
    return row


def mark_receipt_taken(db: Session, row: ParkingSession, *, policy: LanePolicy | None = None) -> ParkingSession:
    policy = policy or LanePolicy(receipt_required_before_open=True)
    current = _current(row)
    if current in {RECEIPT_TAKEN, ENTRY_AUTHORIZED, GATE_OPEN_REQUESTED, VEHICLE_PASSED, ACTIVE}:
        return row
    if current == SESSION_CREATED:
        row = advance(db, row, RECEIPT_PRINTING, policy=policy)
        row = advance(db, row, RECEIPT_PRESENTED, policy=policy)
    elif current == RECEIPT_PRINTING:
        row = advance(db, row, RECEIPT_PRESENTED, policy=policy)
    return advance(db, row, RECEIPT_TAKEN, policy=policy)


# Entry states in which Zirp never sent the entry barrier command: the receipt
# was not confirmed taken, the printer was unavailable, a developer switch held
# the gate, or the barrier command failed. The car may still have been let in
# (operator, another system, the barrier's own button).
UNCONFIRMED_ENTRY_STATES = frozenset({
    SESSION_CREATED, RECEIPT_PRINTING, RECEIPT_PRESENTED, RECEIPT_TAKEN, ENTRY_AUTHORIZED,
})

# A plain policy for completing an entry that physically happened without
# Zirp's barrier command: no receipt gate, explicit passage steps.
_ADMITTED_ELSEWHERE = LanePolicy(receipt_required_before_open=False)


def complete_entry_seen_at_exit(db: Session, row: ParkingSession) -> ParkingSession:
    """The car is at an exit, so it is inside: finish its unconfirmed entry.

    Its stay is billed from the original entry time. Refusing it ("visit
    incomplete") or having cancelled it earlier by a timer left the car at a
    closed exit barrier with nothing to pay against. Recorded as
    ``ENTRY_COMPLETED_AT_EXIT`` so the gap in the entry is visible.
    """
    from app.services.decisions import record_access_decision

    before = _current(row)
    if before not in UNCONFIRMED_ENTRY_STATES:
        return row
    for step in (ENTRY_AUTHORIZED, GATE_OPEN_REQUESTED, VEHICLE_PASSED, ACTIVE):
        if _current(row) != step:
            row = advance(db, row, step, policy=_ADMITTED_ELSEWHERE)
    record_access_decision(
        db, session=row, plate=row.plate, gate=None, lane_direction="ENTRY",
        outcome="ENTRY_COMPLETED_AT_EXIT",
        reason=f"seen at an exit while its entry was {before}; Zirp did not open the entry barrier",
        parker_kind=row.parker_kind or "CASUAL", automatic=True, barrier_opened=False,
        extra={"entry_state": before},
    )
    return row


def cancel_entry_attempt(db: Session, row: ParkingSession, *, policy: LanePolicy | None = None) -> ParkingSession:
    """Vehicle left before the receipt was taken. Releases the open-plate lock."""
    policy = policy or LanePolicy(receipt_required_before_open=True)
    current = _current(row)
    if current == ENTRY_CANCELLED or row.status == "CLOSED":
        return row
    return advance(db, row, ENTRY_CANCELLED, policy=policy)


def request_entry_open(db: Session, row: ParkingSession, *, command_uuid: str, policy: LanePolicy | None = None) -> ParkingSession:
    policy = policy or LanePolicy()
    current = _current(row)
    if (
        command_uuid
        and row.open_command_uuid == command_uuid
        and current in {GATE_OPEN_REQUESTED, VEHICLE_PASSED, ACTIVE}
    ):
        return row
    if current in {GATE_OPEN_REQUESTED, VEHICLE_PASSED, ACTIVE}:
        return row
    if current == SESSION_CREATED and policy.receipt_required_before_open and (row.parker_kind or "CASUAL").upper() == "CASUAL":
        raise InvalidTransition("SESSION_CREATED -> GATE_OPEN_REQUESTED is not allowed")
    if current == RECEIPT_TAKEN:
        row = advance(db, row, ENTRY_AUTHORIZED, policy=policy)
        current = _current(row)
    subscriber = (row.parker_kind or "CASUAL").upper() not in {"CASUAL", ""}
    skip_receipt = (not policy.receipt_required_before_open) or (subscriber and policy.subscriber_skip_receipt)
    if skip_receipt and current in {SESSION_CREATED, RECEIPT_PRINTING, RECEIPT_PRESENTED}:
        row = advance(db, row, ENTRY_AUTHORIZED, policy=policy)
        current = _current(row)
    if current != ENTRY_AUTHORIZED:
        raise InvalidTransition(f"{current} -> GATE_OPEN_REQUESTED is not allowed")
    row = advance(db, row, GATE_OPEN_REQUESTED, policy=policy)
    row.open_command_uuid = command_uuid
    db.commit()
    db.refresh(row)
    return row


def mark_vehicle_passed(db: Session, row: ParkingSession, *, policy: LanePolicy | None = None, side: str = "ENTRY",
                        evidence: str = "PASSAGE_SENSOR") -> ParkingSession:
    """A passage signal for this visit. ``evidence`` says how sure the exit is
    (PASSAGE_SENSOR from a loop/beam; EXIT_LANE when it is assumed after the
    exit lane opened for this car) and decides a linked group's release."""
    policy = policy or LanePolicy()
    current = _current(row)
    if (side or "ENTRY").upper() == "EXIT":
        if current in {CLOSED, EXIT_VEHICLE_PASSED}:
            return row
        if current == EXIT_GATE_OPEN_REQUESTED:
            row = advance(db, row, EXIT_VEHICLE_PASSED, policy=policy)
        if _current(row) == EXIT_VEHICLE_PASSED:
            return advance(db, row, CLOSED, policy=policy, evidence=evidence)
        raise InvalidTransition(f"{current} -> EXIT_VEHICLE_PASSED is not allowed")
    if current in {VEHICLE_PASSED, ACTIVE}:
        if current == VEHICLE_PASSED:
            return advance(db, row, ACTIVE, policy=policy)
        return row
    if current == GATE_OPEN_REQUESTED:
        row = advance(db, row, VEHICLE_PASSED, policy=policy)
        return advance(db, row, ACTIVE, policy=policy)
    raise InvalidTransition(f"{current} -> VEHICLE_PASSED is not allowed")


# An exit read that stopped half way (the database went away, a restart) leaves the visit in one of these.
EXIT_UNDER_WAY = frozenset({ACTIVE, EXIT_VEHICLE_DETECTED, SESSION_RESOLVED, TARIFF_CALCULATED, AUTHORIZATION_DECISION})
EXIT_ABANDONED_AFTER_SECONDS = 5.0


def _abandoned_exit(row: ParkingSession) -> bool:
    """Did an earlier exit attempt stop before it reached a decision?

    A decision takes milliseconds. One that has not moved for seconds and never
    got as far as a barrier command is over; without this, a paid car would be
    told "another exit event is in progress" for ever.
    """
    if _current(row) not in EXIT_UNDER_WAY or row.exit_open_command_uuid:
        return False
    moved = as_utc(row.updated_at)
    return moved is None or (utcnow() - moved).total_seconds() >= EXIT_ABANDONED_AFTER_SECONDS


def start_exit(
    db: Session,
    *,
    plate: str,
    event_id: str,
    site_id: int = DEFAULT_SITE_ID,
    lane_id: int | None = None,
    camera_id: int | None = None,
    gate_id: int | None = None,
    policy: LanePolicy | None = None,
    paid: bool | None = None,
) -> tuple[ParkingSession | None, str]:
    """Resolve the site-wide open session and run the exit machine to a decision.

    Returns ``(session, outcome)`` where outcome is AUTHORIZED, DENIED_PAYMENT_REQUIRED,
    or empty if no session. Duplicate ``event_id`` does not close twice.
    """
    policy = policy or LanePolicy()
    site_id = int(site_id or DEFAULT_SITE_ID)
    plate = (plate or "").strip().upper()
    if event_id:
        by_exit = db.scalar(
            select(ParkingSession).where(
                ParkingSession.site_id == site_id, ParkingSession.exit_event_id == event_id
            )
        )
        if by_exit is not None and not _abandoned_exit(by_exit):
            return by_exit, _current(by_exit)
    row = active_for_plate(db, plate, site_id=site_id, for_update=True)
    if row is None:
        return None, ""
    abandoned = bool(row.exit_event_id) and _abandoned_exit(row)
    if row.exit_event_id and event_id and row.exit_event_id == event_id and not abandoned:
        return row, _current(row)
    if _current(row) in {GATE_OPEN_REQUESTED, VEHICLE_PASSED}:
        # The car is at an exit, so it went through the entry barrier: complete
        # the entry that was waiting for a passage sensor instead of failing.
        row = mark_vehicle_passed(db, row, policy=policy, side="ENTRY")
    elif _current(row) in UNCONFIRMED_ENTRY_STATES:
        row = complete_entry_seen_at_exit(db, row)
    current = _current(row)
    # An authorized exit whose barrier command failed (the claim was released)
    # is not in flight: the next camera read or the QR fallback must be able
    # to retry it. The conditional exit_open_command_uuid claim still stops a
    # second pulse if two attempts race.
    stalled_after_gate_failure = current == AUTHORIZED and not (row.exit_open_command_uuid or "")
    if (
        row.exit_event_id
        and event_id
        and row.exit_event_id != event_id
        and current != DENIED_PAYMENT_REQUIRED
        and not stalled_after_gate_failure
        and not abandoned
    ):
        # One event owns an in-flight exit attempt. A different event may only
        # take over after a payment denial, when a new approach is expected,
        # after the barrier failed to open for the authorized attempt, or
        # when the earlier attempt stopped before its decision.
        return row, current
    if current == CLOSED:
        return row, CLOSED

    # Claim the session for this physical exit attempt before lifecycle commits
    # release the row lock. This is the durable duplicate-suppression boundary.
    row.exit_event_id = event_id or row.exit_event_id
    row.exit_lane_id = lane_id if lane_id is not None else row.exit_lane_id
    row.exit_camera_id = camera_id if camera_id is not None else row.exit_camera_id
    if gate_id is not None:
        row.exit_gate_id = gate_id
    row.lane_direction = "EXIT"
    row.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        # The partial unique exit-event index closes the final concurrent race
        # between two lanes/outbox deliveries claiming the same event.
        db.rollback()
        if event_id:
            winner = db.scalar(
                select(ParkingSession).where(
                    ParkingSession.site_id == site_id,
                    ParkingSession.exit_event_id == event_id,
                )
            )
            if winner is not None:
                return winner, _current(winner)
        raise
    db.refresh(row)

    if _current(row) == ACTIVE:
        row = advance(db, row, EXIT_VEHICLE_DETECTED, policy=policy)
    elif _current(row) not in {
        EXIT_VEHICLE_DETECTED, SESSION_RESOLVED, TARIFF_CALCULATED, AUTHORIZATION_DECISION,
        AUTHORIZED, DENIED_PAYMENT_REQUIRED, EXIT_GATE_OPEN_REQUESTED, EXIT_VEHICLE_PASSED,
    }:
        raise InvalidTransition(f"cannot exit from {_current(row)}")
    if _current(row) == DENIED_PAYMENT_REQUIRED:
        row = advance(db, row, TARIFF_CALCULATED, policy=policy)
    if _current(row) == EXIT_VEHICLE_DETECTED:
        row = advance(db, row, SESSION_RESOLVED, policy=policy)
    if _current(row) == SESSION_RESOLVED:
        row = advance(db, row, TARIFF_CALCULATED, policy=policy)
    if _current(row) == TARIFF_CALCULATED:
        row = advance(db, row, AUTHORIZATION_DECISION, policy=policy)
    due = float(row.amount_due or 0)
    have = float(row.amount_paid or 0)
    subscriber = (row.parker_kind or "CASUAL").upper() not in {"CASUAL", ""}
    allow = subscriber or (paid if paid is not None else have >= due)
    if _current(row) == AUTHORIZATION_DECISION:
        row = advance(db, row, AUTHORIZED if allow else DENIED_PAYMENT_REQUIRED, policy=policy)
    return row, _current(row)


def complete_authorized_exit(db: Session, row: ParkingSession, *, policy: LanePolicy | None = None, command_uuid: str = "") -> ParkingSession:
    policy = policy or LanePolicy()
    if _current(row) == DENIED_PAYMENT_REQUIRED:
        raise InvalidTransition("DENIED_PAYMENT_REQUIRED -> EXIT_GATE_OPEN_REQUESTED is not allowed")
    if _current(row) == AUTHORIZED:
        row = advance(db, row, EXIT_GATE_OPEN_REQUESTED, policy=policy)
    if command_uuid:
        uuid_match = row.exit_open_command_uuid == command_uuid
        lifecycle_now = _current(row)
        # Same command already finished (closed or vehicle passed). Do not skip
        # EXIT_GATE_OPEN_REQUESTED — passage_fallback still needs to close.
        early = uuid_match and lifecycle_now in {CLOSED, EXIT_VEHICLE_PASSED}
        if early:
            return row
        if not row.exit_open_command_uuid:
            row.exit_open_command_uuid = command_uuid
            db.commit()
    if policy.passage_fallback() and _current(row) == EXIT_GATE_OPEN_REQUESTED:
        # Commissioning fallback only: a successful OPEN command is treated as
        # passage when no physical passage sensor is configured. For a linked
        # group this is EXIT_LANE evidence (the exit lane identified the car
        # and the barrier accepted), never passage-sensor proof.
        row = advance(db, row, CLOSED, policy=policy, evidence="EXIT_LANE")
        return row
    # With WAIT_FOR_PASSAGE, the session deliberately remains open until a
    # loop/beam/sensor calls mark_vehicle_passed(side="EXIT").
    return row


def snapshot(row: ParkingSession) -> dict[str, Any]:
    return {
        "id": row.id,
        "site_id": row.site_id,
        "plate": row.plate,
        "status": row.status,
        "lifecycle": _current(row),
        "entry_lane_id": row.entry_lane_id,
        "exit_lane_id": row.exit_lane_id,
        "gate_id": row.gate_id,
        "entry_gate_id": getattr(row, "entry_gate_id", None),
        "exit_gate_id": getattr(row, "exit_gate_id", None),
        "camera_id": row.camera_id,
        "simulated": bool(row.simulated),
        "entry_event_id": row.entry_event_id,
        "visit_id": getattr(row, "visit_id", "") or "",
        "exit_event_id": row.exit_event_id,
        "public_token": row.public_token,
        "human_reference": row.human_reference,
        "print_job_id": row.print_job_id,
        "print_job_status": row.print_job_status,
        "print_retry_count": int(row.print_retry_count or 0),
        "parker_kind": row.parker_kind,
        "receipt_status": row.receipt_status,
        "open_command_uuid": row.open_command_uuid,
        "exit_open_command_uuid": getattr(row, "exit_open_command_uuid", ""),
        "vehicle_id": getattr(row, "vehicle_id", None),
        "authorization_group_id": getattr(row, "authorization_group_id", None),
        "visitor_pass_id": getattr(row, "visitor_pass_id", None),
    }


def supervised_close(db: Session, row: ParkingSession, *, reason: str, user_id: int | None = None,
                     vehicle_left: bool = False) -> dict[str, Any]:
    """Close a visit whose exit the lane never confirmed, with an audit trail.

    For visits that cannot leave through the normal machine: the car left
    while Zirp was not controlling the lane, a passage sensor never fired, a
    misread plate opened a second visit, and so on. The amount owed at this
    moment is computed and recorded as written off; nothing is paid.
    """
    from app.services.decisions import record_access_decision
    from app.services.manual_open import owed_snapshot

    if (row.status or "").upper() == STORED_CLOSED or _current(row) == CLOSED:
        raise InvalidTransition("This visit is already closed")
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ValueError("A reason (at least 3 characters) is required to close a visit")
    now = utcnow()
    money = owed_snapshot(db, row, at=now)
    previous = _current(row)
    row.status = STORED_CLOSED
    row.lifecycle = CLOSED
    row.exit_time = row.exit_time or now
    row.closed_at = now
    row.closed_by_supervisor = True
    row.amount_due = money["due"]
    row.amount_paid = money["paid"]
    if getattr(row, "authorization_group_id", None):
        # Closing the record is not proof the car left: a linked group stays
        # locked unless the supervisor states the vehicle has left.
        from app.domain import vehicle_groups as vg
        from app.services.vehicle_groups import on_session_closed

        on_session_closed(db, row, evidence=vg.EV_SUPERVISOR if vehicle_left else vg.EV_UNCONFIRMED)
    db.commit()
    record_access_decision(
        db, session=row, plate=row.plate, gate=None, lane_direction="EXIT",
        outcome="SUPERVISED_CLOSE", reason=reason[:200], parker_kind=row.parker_kind or "CASUAL",
        automatic=False, barrier_opened=False,
        extra={"previous_lifecycle": previous, "written_off": money["owed"], "currency": money["currency"],
               "closed_by": user_id, "vehicle_left": bool(vehicle_left)},
    )
    db.refresh(row)
    return {"session": snapshot(row), "previous_lifecycle": previous, "written_off": money["owed"],
            "currency": money["currency"], "due": money["due"], "paid": money["paid"]}


def manual_entry(db: Session, *, plate: str, site_id: int = DEFAULT_SITE_ID, gate_id: int | None = None,
                 camera_id: int | None = None, lane_id: int | None = None) -> ParkingSession:
    """Record a visit the cameras missed, through the normal engine (token, tariff, lifecycle)."""
    from uuid import uuid4

    plate = (plate or "").strip().upper()
    if not plate:
        raise ValueError("Plate is required")
    if active_for_plate(db, plate, site_id=site_id) is not None:
        raise InvalidTransition(f"{plate} already has an open visit")
    # A manual entry is still bound by a linked group's one-at-a-time rule
    # (GroupOccupied propagates to the caller) and by visitor-pass limits.
    from app.services.access import lookup_entitlement

    entitlement = lookup_entitlement(db, plate, site_id=site_id, strict=True)
    row, _created = start_entry(
        db, plate=plate, event_id=f"manual-{uuid4().hex}", site_id=site_id, gate_id=gate_id,
        lane_id=lane_id, camera_id=camera_id, policy=LanePolicy(),
        parker_kind=entitlement.kind if entitlement.registered else "CASUAL",
        entitlement=entitlement if entitlement.registered else None,
    )
    return complete_casual_entry(db, row, policy=LanePolicy())
