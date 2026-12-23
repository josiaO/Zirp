"""Authoritative live ENTRY bridge: persisted recognition -> EntryLaneController.

Simulation endpoints keep their own fixture-oriented flow. Real camera entry events
must pass through the parking application controller so receipt, authorization,
idempotency and gate state transitions are not duplicated in API callbacks.
"""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy.orm import Session

from app.application.entry_lane import EntryLaneController, policy_from_parking_settings
from app.config import settings
from app.domain.site import DEFAULT_SITE_ID
from app.domain.recognition import (
    CONF_HIGH,
    CONF_LOW,
    CONF_MEDIUM,
    NormalizedRecognitionEvent,
)
from app.infrastructure.hardware.receipt_printers import receipt_printer_for
from app.models import Camera, Gate, VehicleCapture
from app.services.simulation import parking_settings
from app.services.lane_timing import timed_capture
from app.services.decision_loop import runs_on_decision_loop


def _confidence_class(value: float) -> str:
    score = float(value or 0)
    if score >= float(settings.recognition_high_confidence):
        return CONF_HIGH
    if score >= float(settings.recognition_medium_confidence):
        return CONF_MEDIUM
    return CONF_LOW


def event_from_capture(camera: Camera, row: VehicleCapture, *, source: str = "camera") -> NormalizedRecognitionEvent:
    box = row.bbox if isinstance(row.bbox, dict) else {}
    confidence = float(row.confidence or 0)
    needs_review = bool(box.get("needs_review") or box.get("pending_confirmation"))
    klass = _confidence_class(confidence)
    event_id = str(row.event_id or f"capture-{row.id}")
    snapshot = (row.snapshot_path or "").replace("\\", "/")
    crop = (row.crop_path or "").replace("\\", "/")
    return NormalizedRecognitionEvent(
        event_id=event_id,
        site_id=int(camera.site_id or DEFAULT_SITE_ID),
        camera_id=int(camera.id),
        lane_id=camera.lane_id,
        occurred_at=row.created_at.isoformat() if row.created_at else "",
        provider=str(row.source or source or "CAMERA").upper(),
        plate_raw=str(row.plate_raw or row.plate or ""),
        plate_normalized=str(row.plate or ""),
        confidence=confidence,
        bbox=box or None,
        vehicle_detected=True,
        image_ref=f"/media/{snapshot}" if snapshot else None,
        plate_crop_ref=f"/media/{crop}" if crop else None,
        confidence_class=klass,
        needs_review=needs_review,
        accepted=bool(row.plate) and not needs_review and klass != CONF_LOW,
        mode=str(camera.recognition_mode or settings.alpr_mode or "FASTALPR_ONLY"),
        presence=True,
        visit_id=str(getattr(row, "visit_id", "") or box.get("visit_id") or ""),
    )


@runs_on_decision_loop
@timed_capture
async def handle_live_entry(
    db: Session,
    *,
    camera: Camera,
    capture: VehicleCapture,
    gate: Gate | None,
    source: str = "camera",
    event_id: str = "",
) -> dict:
    """``event_id``: a repeat read of the same capture is a new lane event."""
    cfg = parking_settings(db)
    adapter_name = str(cfg.get("printer_adapter") or settings.printer_adapter or "simulated").strip().lower()
    policy = policy_from_parking_settings(cfg)
    printer = receipt_printer_for(
        adapter_name,
        str(cfg.get("printer_name") or settings.printer_name or ""),
    )
    controller = EntryLaneController(printer=printer)
    event = event_from_capture(camera, capture, source=source)
    if event_id:
        event = replace(event, event_id=event_id)
    return await controller.submit(
        db,
        event,
        gate=gate,
        camera=camera,
        policy=policy,
        occupied=True,
        simulated=False,
        source=source,
    )


@runs_on_decision_loop
@timed_capture
async def handle_live_exit(
    db: Session,
    *,
    camera: Camera,
    capture: VehicleCapture,
    gate: Gate | None,
    source: str = "camera",
    event_id: str = "",
) -> dict:
    """Route a persisted real-camera exit capture into ExitLaneController.

    ``event_id``: a repeat read of the same capture is a new exit attempt. The
    exit answers one event once, so a car denied for payment and then paid
    would stay denied if its next read reused the first event.
    """
    from app.application.exit_lane import ExitLaneController

    cfg = parking_settings(db)
    policy = policy_from_parking_settings(cfg)
    controller = ExitLaneController()
    return await controller.submit_plate(
        db,
        plate=str(capture.plate or ""),
        event_id=event_id or str(capture.event_id or f"capture-{capture.id}"),
        site_id=int(camera.site_id or DEFAULT_SITE_ID),
        gate=gate,
        camera=camera,
        lane_id=camera.lane_id,
        policy=policy,
        occupied=True,
        source=source,
        confidence=float(getattr(capture, "confidence", 0) or 0),
    )


# Placeholder plate for a car whose plate could not be read or typed. The
# printed ticket (its QR) is then the car's only identity at the exit.
UNREAD_PLATE_PREFIX = "UNREAD"


@runs_on_decision_loop
async def handle_operator_entry(
    db: Session,
    *,
    camera: Camera,
    gate: Gate | None,
    plate: str,
    confidence: float = 1.0,
    image_ref: str = "",
    source: str = "operator-fallback",
) -> dict:
    """Entry fallback pressed by an operator: the camera missed the car.

    Runs the same entry path as a camera read (session, ticket printing,
    barrier policy), so a fallback entry behaves exactly like an automatic
    one. The operator vouches for the car, so the read is not held.
    """
    from datetime import datetime, timezone
    from uuid import uuid4

    cfg = parking_settings(db)
    adapter_name = str(cfg.get("printer_adapter") or settings.printer_adapter or "simulated").strip().lower()
    policy = policy_from_parking_settings(cfg)
    printer = receipt_printer_for(adapter_name, str(cfg.get("printer_name") or settings.printer_name or ""))
    event = NormalizedRecognitionEvent(
        event_id=f"fallback-{uuid4().hex}",
        site_id=int(camera.site_id or DEFAULT_SITE_ID),
        camera_id=int(camera.id),
        lane_id=camera.lane_id,
        occurred_at=datetime.now(timezone.utc).isoformat(),
        provider="OPERATOR",
        plate_raw=plate,
        plate_normalized=plate,
        confidence=float(confidence or 1.0),
        bbox=None,
        vehicle_detected=True,
        image_ref=image_ref or None,
        plate_crop_ref=None,
        confidence_class=CONF_HIGH,
        accepted=True,
        mode="OPERATOR",
        presence=True,
    )
    return await EntryLaneController(printer=printer).submit(
        db, event, gate=gate, camera=camera, policy=policy, occupied=True, simulated=False, source=source,
    )
