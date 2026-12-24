"""A throwaway Site Service for trying the kiosk app (emulator, phone or board).

Runs the real Zirp app from this repository against a fresh SQLite database in
a temporary folder, isolated from any installed Zirp (its own ProgramData and
settings file), enrols one Android cash kiosk, parks a test car (T000TEST),
and approves the kiosk when it pairs (setup > Connect), as an administrator would.

    <python with the Zirp runtime deps> android-kiosk/tools/dev_site_service.py [--port 18760] [--tls-port 18761]

The Android emulator reaches this PC as 10.0.2.2. Stop with Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _seed_photo(db, media_dir: Path) -> None:
    """A drawn entry photo and plate crop for T000TEST (synthetic: no real cars or plates)."""
    from PIL import Image, ImageDraw, ImageFont

    from app.models import VehicleCapture

    try:
        font = ImageFont.truetype("arialbd.ttf", 44)
        small = ImageFont.truetype("arialbd.ttf", 120)
    except OSError:
        font = small = ImageFont.load_default()

    photo = Image.new("RGB", (1280, 720), (92, 104, 116))
    d = ImageDraw.Draw(photo)
    d.rectangle([0, 520, 1280, 720], fill=(60, 64, 70))                       # road
    d.rounded_rectangle([250, 250, 1030, 560], radius=60, fill=(30, 90, 160))  # body
    d.polygon([(400, 250), (500, 140), (800, 140), (900, 250)], fill=(30, 90, 160))
    d.polygon([(430, 245), (515, 160), (785, 160), (870, 245)], fill=(170, 200, 220))
    for x in (380, 900):
        d.ellipse([x - 70, 490, x + 70, 630], fill=(20, 20, 20))
    d.rectangle([520, 430, 760, 500], fill=(255, 214, 0), outline=(0, 0, 0), width=4)
    d.text((532, 440), "T000TEST", font=font, fill=(0, 0, 0))
    d.text((20, 20), "SIMULATED ENTRY PHOTO", fill=(255, 255, 255), font=font)

    crop = Image.new("RGB", (640, 180), (255, 214, 0))
    c = ImageDraw.Draw(crop)
    c.rectangle([4, 4, 635, 175], outline=(0, 0, 0), width=8)
    c.text((40, 20), "T000TEST", font=small, fill=(0, 0, 0))

    for folder, image in (("snapshots", photo), ("crops", crop)):
        (media_dir / folder).mkdir(parents=True, exist_ok=True)
        image.save(media_dir / folder / "devkiosk.jpg", "JPEG", quality=85)
    db.add(VehicleCapture(plate="T000TEST", snapshot_path="snapshots/devkiosk.jpg", crop_path="crops/devkiosk.jpg"))
    db.commit()


def _auto_approve(session_factory) -> None:
    """Dev only: approve every kiosk pairing request, as an administrator would in the desktop app."""
    import threading
    import time

    from app.services import kiosk_pairing

    def loop():
        while True:
            time.sleep(1)
            try:
                with session_factory() as db:
                    for request in kiosk_pairing.waiting(db):
                        if request["status"] == "pending":
                            kiosk_pairing.approve(db, request["id"], created_by=None)
                            print(f"Approved kiosk pairing: {request['name']} (number {request['code']})", flush=True)
            except Exception as exc:  # keep the dev server running
                print(f"auto-approve: {exc}", flush=True)

    threading.Thread(target=loop, name="dev-auto-approve", daemon=True).start()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18760)
    parser.add_argument("--tls-port", type=int, default=0, help="also serve TLS for kiosks (self-signed, pinned)")
    parser.add_argument("--kiosk-host", default="10.0.2.2", help="address the kiosk uses for this PC (emulator: 10.0.2.2)")
    parser.add_argument("--hours", type=float, default=3.0, help="how long the test car has been parked")
    parser.add_argument("--no-auto-approve", action="store_true", help="leave kiosk pairing requests waiting")
    args = parser.parse_args()

    # Isolation first: nothing below may read the installed deployment's settings or database.
    work = Path(tempfile.mkdtemp(prefix="zirp-dev-site-"))
    (work / "settings.env").write_text("", encoding="utf-8")
    os.environ["PROGRAMDATA"] = str(work / "ProgramData")
    os.environ["XDG_DATA_HOME"] = str(work / "data")
    os.environ["SMARTPARK_ENV_FILE"] = str(work / "settings.env")
    os.environ["SMARTPARK_DATABASE_URL"] = "sqlite:///" + (work / "dev.db").as_posix()
    os.environ["SMARTPARK_KIOSK_TLS_PORT"] = str(args.tls_port)       # 0: no encryption, never the site's default port

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.config import settings

    assert settings.resolved_database_url.startswith("sqlite"), settings.resolved_database_url
    from sqlalchemy import select

    from app.api_main import app, ensure_roles
    from app.db import Base, SessionLocal, engine
    from app.models import ParkingSession, Site
    from app.services.kiosk_devices import create_device
    from app.services.kiosk_enrolment import kiosk_server_url

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        ensure_roles(db)
        if db.get(Site, 1) is None:
            db.add(Site(id=1, name="Dev site"))
            db.commit()
        device, credential = create_device(db, name="Dev cash kiosk", created_by=None, kind="ANDROID_CASH")
        db.add(ParkingSession(
            plate="T000TEST", status="ACTIVE", currency="TZS", amount_due=0, amount_paid=0,
            public_token="tok-devkiosk0001", car_type="Car1",
            entry_time=datetime.now(timezone.utc) - timedelta(hours=args.hours),
        ))
        db.commit()
        _seed_photo(db, settings.media_dir)
        device_id = device.device_id
        assert db.scalar(select(ParkingSession.id).where(ParkingSession.plate == "T000TEST"))

    tls = None
    if args.tls_port:
        from app.services.kiosk_tls import kiosk_tls_info

        tls = kiosk_tls_info()
    url = kiosk_server_url(f"http://127.0.0.1:{args.port}", args.kiosk_host, tls)
    print(f"Dev Site Service data: {work}")
    print("Test car: plate T000TEST (or ticket code tok-devkiosk0001)")
    print(f"Kiosk setup: type {args.kiosk_host}:{args.port} and press Connect; this dev server approves it by itself.")
    print(f"By hand instead (setup > Advanced): server {url}, device id {device_id}, credential {credential}"
          + (f", pin {tls['pin']}" if tls else ""), flush=True)
    if not args.no_auto_approve:
        _auto_approve(SessionLocal)

    import uvicorn

    if args.tls_port:
        import app.site_service as site_service

        return site_service._serve_with_kiosk_tls(uvicorn, app, args.host, args.port, lifespan="off")
    # No lifespan: the dev server must not start gate, camera or recognition workers.
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", lifespan="off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
