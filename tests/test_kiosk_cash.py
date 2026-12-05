"""Android cash kiosk protocol: every stacked note is credited exactly once.

Runs on SQLite through the real HTTP routes. The PostgreSQL class at the end
repeats the race-sensitive cases against a disposable database when
ZIRP_TEST_POSTGRES_URL is set.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api_main import app, ensure_roles
from app.db import Base, get_db
from app.infrastructure.payments.ledger import paid_total, record_succeeded_payment
from app.models import (
    KioskDevice, ParkingSession, PaymentIntent, PaymentTransaction, Role, User, UserRole,
)
from app.security import hash_password
from app.services.kiosk_devices import create_device

# Car1 default tariff: an hour's stay costs something; tests read the quote
# from the server instead of assuming a price.


def _op() -> str:
    return uuid.uuid4().hex


class KioskCashBase(unittest.TestCase):
    engine_url = "sqlite://"

    def make_engine(self):
        return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    def setUp(self):
        from app.api.kiosk_cash import reset_lookup_limiter

        reset_lookup_limiter()
        self.engine = self.make_engine()
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        with self.Session() as db:
            ensure_roles(db)
            from app.models import Site
            if db.get(Site, 1) is None:
                db.add(Site(id=1, name="Test site"))
                db.commit()
            sup_role = db.scalar(select(Role).where(Role.name == "Supervisor"))
            sup = User(username="supervisor", full_name="Sup", password_hash=hash_password("correct-horse"))
            db.add(sup)
            db.flush()
            db.add(UserRole(user_id=sup.id, role_id=sup_role.id))
            db.commit()
            self.device, self.credential = create_device(db, name="Cash kiosk", created_by=None, kind="ANDROID_CASH")
            self.desk_device, self.desk_credential = create_device(db, name="Desk kiosk", created_by=None)
            self.visit_id = self._new_visit(db, "T000TEST")
        self.client = TestClient(app)
        self.headers = self._kiosk_headers(self.device.device_id, self.credential)
        r = self.client.post("/auth/login", json={"username": "supervisor", "password": "correct-horse"})
        self.assertEqual(r.status_code, 200, r.text)
        self.sup_headers = {"Authorization": f"Bearer {r.json()['token']}"}

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _new_visit(self, db, plate, hours=3):
        row = ParkingSession(plate=plate, status="ACTIVE", currency="TZS", amount_due=0, amount_paid=0,
                             public_token=f"tok-{uuid.uuid4().hex[:12]}", car_type="Car1",
                             entry_time=datetime.now(timezone.utc) - timedelta(hours=hours))
        db.add(row)
        db.commit()
        return row.id

    def _kiosk_headers(self, device_id, credential):
        r = self.client.post("/kiosk/auth", json={"device_id": device_id, "credential": credential})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['token']}"}

    def lookup(self, q="T000TEST"):
        r = self.client.get("/kiosk/v1/visits/lookup", params={"q": q}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def open_op(self, op=None, visit_id=None, expect=(200, 201)):
        op = op or _op()
        r = self.client.post("/kiosk/v1/cash-operations", json={"operation_id": op, "visit_id": visit_id or self.visit_id},
                             headers=self.headers)
        self.assertIn(r.status_code, expect if isinstance(expect, tuple) else (expect,), r.text)
        return op, r

    def note(self, op, seq, value, expect=200):
        r = self.client.post(f"/kiosk/v1/cash-operations/{op}/notes", json={"device_seq": seq, "denomination": value},
                             headers=self.headers)
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()


class KioskCashTests(KioskCashBase):
    def test_lookup_shows_the_server_quote(self):
        visit = self.lookup()
        self.assertEqual(visit["plate"], "T000TEST")
        self.assertGreater(visit["remaining"], 0)
        self.assertTrue(visit["cash_allowed"])
        self.assertEqual(visit["remaining"], visit["amount_due"] - visit["amount_paid"])

    def test_unknown_visit_is_404_with_code(self):
        r = self.client.get("/kiosk/v1/visits/lookup", params={"q": "NOPE999"}, headers=self.headers)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"]["code"], "visit_not_found")

    def test_device_info_reports_the_note_counter(self):
        r = self.client.get("/kiosk/v1/device", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["last_note_seq"], 0)
        self.assertTrue(r.json()["attended"])
        self.assertIn(r.json()["language"], ("en", "sw"))
        self.assertIn("site_name", r.json())

    def test_entry_time_is_site_local_and_the_same_instant(self):
        """Drivers read their own clock time (Africa/Dar_es_Salaam by default), never UTC."""
        from app.services.site_policy import site_policy, site_zoneinfo

        visit = self.lookup()
        shown = datetime.fromisoformat(visit["entry_time"])
        with self.Session() as db:
            row = db.get(ParkingSession, self.visit_id)
            entry = row.entry_time if row.entry_time.tzinfo else row.entry_time.replace(tzinfo=timezone.utc)
            zone = site_zoneinfo(site_policy(db))
        self.assertEqual(shown, entry)
        self.assertEqual(shown.utcoffset(), entry.astimezone(zone).utcoffset())

    def test_receipt_shows_site_local_times(self):
        op, _ = self.open_op()
        seq = 0
        while True:
            seq += 1
            if self.note(op, seq, 10000)["remaining"] == 0:
                break
        done = self.client.post(f"/kiosk/v1/cash-operations/{op}/complete", json={"reason": "settled"},
                                headers=self.headers).json()
        lines = done["receipt"]["lines"]
        self.assertFalse(any("UTC" in line for line in lines), lines)
        self.assertTrue(any(line.startswith("Entry: ") for line in lines), lines)
        self.assertTrue(any(line.startswith("Paid:  ") for line in lines), lines)

    def test_full_payment_with_change(self):
        due = self.lookup()["remaining"]
        op, r = self.open_op()
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["remaining"], due)
        # Insert notes until the balance is covered; the last one overpays.
        seq, total = 0, 0
        while True:
            seq += 1
            out = self.note(op, seq, 10000)
            total += 10000
            if out["remaining"] == 0:
                break
        self.assertEqual(out["visit_status"], "PAID")
        self.assertEqual(out["change_due"], total - due)
        done = self.client.post(f"/kiosk/v1/cash-operations/{op}/complete", json={"reason": "settled"},
                                headers=self.headers).json()
        self.assertEqual(done["status"], "SUCCEEDED")
        self.assertEqual(done["total_inserted"], total)
        self.assertEqual(done["credited"], due)
        self.assertEqual(done["change_due"], total - due)
        self.assertEqual(done["receipt"]["kind"], "PAID")
        with self.Session() as db:
            self.assertEqual(int(paid_total(db, self.visit_id)), due)
            notes = db.scalars(select(PaymentTransaction).where(PaymentTransaction.provider_id == "kiosk_cash")).all()
            self.assertEqual(sum(int(n.extra["note_value"]) for n in notes), total)

    def test_retry_after_lost_response_is_credited_once(self):
        op, _ = self.open_op()
        first = self.note(op, 1, 1000)
        again = self.note(op, 1, 1000)
        self.assertFalse(first["duplicate"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["transaction_id"], first["transaction_id"])
        self.assertEqual(again["credited"], first["credited"])
        with self.Session() as db:
            self.assertEqual(int(paid_total(db, self.visit_id)), 1000)

    def test_operation_stays_open_across_notes(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        with self.Session() as db:
            intent = db.scalar(select(PaymentIntent).where(PaymentIntent.provider_id == "kiosk_cash"))
            self.assertEqual(intent.status, "PENDING")

    def test_open_is_idempotent_and_one_operation_per_visit(self):
        op, r1 = self.open_op()
        _, r2 = self.open_op(op)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json()["intent_id"], r2.json()["intent_id"])
        _, r3 = self.open_op(expect=409)
        self.assertEqual(r3.json()["detail"]["code"], "operation_open")

    def test_nothing_due_refuses_to_open(self):
        with self.Session() as db:
            row = db.get(ParkingSession, self.visit_id)
            from app.services.simulation import quote_session
            quote_session(db, row)
            record_succeeded_payment(db, row, amount=float(row.amount_due), idempotency_key="pay-all")
        self.assertFalse(self.lookup()["cash_allowed"])
        _, r = self.open_op(expect=409)
        self.assertEqual(r.json()["detail"]["code"], "nothing_due")

    def test_note_after_mobile_money_settled_becomes_change(self):
        op, _ = self.open_op()
        with self.Session() as db:
            row = db.get(ParkingSession, self.visit_id)
            record_succeeded_payment(db, row, amount=float(row.amount_due), method="MOBILE_MONEY",
                                     provider_id="clickpesa", idempotency_key="mobile:x",
                                     provider_transaction_id="clickpesa:x")
        out = self.note(op, 1, 5000)
        self.assertEqual(out["credited"], 0)
        self.assertEqual(out["change_due"], 5000)

    def test_partial_payment_then_walk_away(self):
        due = self.lookup()["remaining"]
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        done = self.client.post(f"/kiosk/v1/cash-operations/{op}/complete", json={"reason": "timeout"},
                                headers=self.headers).json()
        self.assertEqual(done["receipt"]["kind"], "BALANCE_DUE")
        self.assertEqual(done["remaining"], due - 1000)
        self.assertEqual(self.lookup()["amount_paid"], 1000)

    def test_complete_without_notes_expires(self):
        op, _ = self.open_op()
        done = self.client.post(f"/kiosk/v1/cash-operations/{op}/complete", json={"reason": "driver_cancelled"},
                                headers=self.headers).json()
        self.assertEqual(done["status"], "EXPIRED")
        # A late note for that operation is still credited: the money is in the box.
        out = self.note(op, 1, 1000)
        self.assertEqual(out["credited"], 1000)

    def test_seq_reused_with_another_value_is_a_conflict(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        r = self.client.post(f"/kiosk/v1/cash-operations/{op}/notes", json={"device_seq": 1, "denomination": 2000},
                             headers=self.headers)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "seq_conflict")
        kinds = [e["kind"] for e in self.client.get("/kiosk-cash/exceptions", headers=self.sup_headers).json()]
        self.assertIn("seq_conflict", kinds)

    def test_seq_gap_is_reported_to_supervisors(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        self.note(op, 4, 1000)
        exc = self.client.get("/kiosk-cash/exceptions", headers=self.sup_headers).json()
        gaps = [e for e in exc if e["kind"] == "seq_gap"]
        self.assertEqual(len(gaps), 1)
        self.assertIn("#2..#3", gaps[0]["detail"])
        self.assertEqual(self.client.get("/kiosk/v1/device", headers=self.headers).json()["last_note_seq"], 4)

    def test_bad_denomination_refused(self):
        op, _ = self.open_op()
        r = self.client.post(f"/kiosk/v1/cash-operations/{op}/notes", json={"device_seq": 1, "denomination": 3000},
                             headers=self.headers)
        self.assertEqual(r.status_code, 400)

    def test_uncertain_note_is_never_credited_until_a_supervisor_decides(self):
        due = self.lookup()["remaining"]
        op, _ = self.open_op()
        r = self.client.post("/kiosk/v1/cash-exceptions", headers=self.headers, json={
            "operation_id": op, "device_seq": 1, "last_known": "ESCROW", "denomination": 5000, "detail": "power loss"})
        self.assertEqual(r.status_code, 200, r.text)
        exc_id = r.json()["exception_id"]
        self.assertEqual(self.lookup()["amount_paid"], 0)
        bad = self.client.post(f"/kiosk-cash/exceptions/{exc_id}/resolve", headers=self.sup_headers,
                               json={"action": "credit", "reason": "x"})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(f"/kiosk-cash/exceptions/{exc_id}/resolve", headers=self.sup_headers,
                              json={"action": "credit", "reason": "found in cash box count", "amount": 5000})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(self.lookup()["amount_paid"], min(5000, due))
        again = self.client.post(f"/kiosk-cash/exceptions/{exc_id}/resolve", headers=self.sup_headers,
                                 json={"action": "credit", "reason": "found in cash box count", "amount": 5000})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(self.lookup()["amount_paid"], min(5000, due))

    def test_cash_box_count_compares_with_ledger(self):
        op, _ = self.open_op()
        self.note(op, 1, 10000)
        self.note(op, 2, 1000)
        r = self.client.post("/kiosk-cash/collections", headers=self.sup_headers,
                             json={"kiosk_device_id": self.device.id, "counted_amount": 10000})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["ledger_amount"], 11000)
        self.assertEqual(body["difference"], -1000)
        self.assertEqual(body["notes_count"], 2)
        # The next count starts after this one.
        r2 = self.client.post("/kiosk-cash/collections", headers=self.sup_headers,
                              json={"kiosk_device_id": self.device.id, "counted_amount": 0})
        self.assertEqual(r2.json()["ledger_amount"], 0)

    def test_revoked_device_is_locked_out_and_its_open_operation_is_listed(self):
        from app.services.kiosk_devices import revoke_device

        op, _ = self.open_op()
        self.note(op, 1, 1000)
        with self.Session() as db:
            revoke_device(db, db.get(KioskDevice, self.device.id))
        r = self.client.post(f"/kiosk/v1/cash-operations/{op}/notes", json={"device_seq": 2, "denomination": 1000},
                             headers=self.headers)
        self.assertEqual(r.status_code, 401)
        exc = self.client.get("/kiosk-cash/exceptions", headers=self.sup_headers).json()
        open_ops = [e for e in exc if e["kind"] == "device_revoked_open_operation"]
        self.assertEqual(len(open_ops), 1)
        closed = self.client.post(f"/kiosk-cash/exceptions/{open_ops[0]['id']}/resolve", headers=self.sup_headers,
                                  json={"action": "close", "reason": "kiosk replaced"})
        self.assertEqual(closed.json()["status"], "SUCCEEDED")

    def test_cash_device_cannot_use_the_free_amount_cash_routes(self):
        with self.Session() as db:
            token = db.get(ParkingSession, self.visit_id).public_token
        r = self.client.post(f"/p/{token}/kiosk-pay", json={"method": "KIOSK_CASH", "amount": 99999},
                             headers=self.headers)
        self.assertEqual(r.status_code, 403)
        r = self.client.post(f"/sessions/{self.visit_id}/pay", json={"method": "KIOSK_CASH"}, headers=self.headers)
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/sessions", headers=self.headers)
        self.assertEqual(r.status_code, 403)

    def test_desktop_kiosk_cannot_use_the_cash_device_routes(self):
        headers = self._kiosk_headers(self.desk_device.device_id, self.desk_credential)
        r = self.client.get("/kiosk/v1/visits/lookup", params={"q": "T000TEST"}, headers=headers)
        self.assertEqual(r.status_code, 403)

    def test_heartbeat_records_version_and_health(self):
        r = self.client.post("/kiosk/v1/heartbeat", headers=self.headers,
                             json={"app_version": "1.0.0 (1)", "validator": "READY", "journal_backlog": 0,
                                   "nested": {"ignored": True}})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["disabled"])
        with self.Session() as db:
            dev = db.get(KioskDevice, self.device.id)
            self.assertEqual(dev.app_version, "1.0.0 (1)")
            self.assertEqual(dev.health, {"validator": "READY", "journal_backlog": 0})

    def test_kiosk_routes_are_never_public(self):
        from app.services.public_ingress import public_route_category

        for path in ("/kiosk/v1/visits/lookup", "/kiosk/v1/cash-operations", "/kiosk/auth",
                     "/kiosk-cash/exceptions", "/kiosk-cash/collections"):
            self.assertIsNone(public_route_category(path, "GET"), path)
            self.assertIsNone(public_route_category(path, "POST"), path)

    def test_exit_lane_waits_for_confirmed_cash(self):
        """An opened operation is not payment; credited notes are."""
        from app.application.exit_lane import ExitLaneController

        entitlement = type("E", (), {"registered": False})()

        def exit_allowed():
            with self.Session() as db:
                row = db.get(ParkingSession, self.visit_id)
                return ExitLaneController()._fresh_financial_state(
                    db, row, at=datetime.now(timezone.utc), entitlement=entitlement)["allow"]

        op, _ = self.open_op()
        self.assertFalse(exit_allowed())
        self.note(op, 1, 1000)
        self.assertFalse(exit_allowed())        # partial
        seq = 1
        while self.lookup()["remaining"] > 0:
            seq += 1
            self.note(op, seq, 10000)
        self.assertTrue(exit_allowed())


class KioskVisitPhotoTests(KioskCashBase):
    """The kiosk shows the entry photo and plate crop through its own routes (also on the TLS listener)."""

    def setUp(self):
        super().setUp()
        import tempfile

        from app.config import settings

        self._media = tempfile.TemporaryDirectory()
        self._old_media = settings.shared_media_dir
        settings.shared_media_dir = Path(self._media.name)
        for folder in ("snapshots", "crops"):
            (Path(self._media.name) / folder).mkdir()

    def tearDown(self):
        from app.config import settings

        settings.shared_media_dir = self._old_media
        super().tearDown()
        self._media.cleanup()

    def _capture(self, snapshot=b"\xff\xd8car\xff\xd9", crop=b"\xff\xd8plate\xff\xd9"):
        from app.models import VehicleCapture

        (Path(self._media.name) / "snapshots" / "t1.jpg").write_bytes(snapshot)
        (Path(self._media.name) / "crops" / "t1.jpg").write_bytes(crop)
        with self.Session() as db:
            db.add(VehicleCapture(plate="T000TEST", snapshot_path="snapshots/t1.jpg", crop_path="crops/t1.jpg"))
            db.commit()

    def test_lookup_links_photo_and_plate_and_kiosk_can_fetch_them(self):
        self._capture()
        visit = self.lookup()
        self.assertEqual(visit["image_url"], f"/kiosk/v1/visits/{self.visit_id}/photo.jpg")
        self.assertEqual(visit["plate_image_url"], f"/kiosk/v1/visits/{self.visit_id}/plate.jpg")
        photo = self.client.get(visit["image_url"], headers=self.headers)
        self.assertEqual(photo.status_code, 200, photo.text)
        self.assertEqual(photo.headers["content-type"], "image/jpeg")
        self.assertEqual(photo.content, b"\xff\xd8car\xff\xd9")
        plate = self.client.get(visit["plate_image_url"], headers=self.headers)
        self.assertEqual(plate.content, b"\xff\xd8plate\xff\xd9")

    def test_photo_needs_a_signed_in_kiosk(self):
        self._capture()
        r = self.client.get(f"/kiosk/v1/visits/{self.visit_id}/photo.jpg")
        self.assertIn(r.status_code, (401, 403))

    def test_no_capture_means_no_url_and_404(self):
        visit = self.lookup()
        self.assertIsNone(visit["image_url"])
        self.assertIsNone(visit["plate_image_url"])
        r = self.client.get(f"/kiosk/v1/visits/{self.visit_id}/photo.jpg", headers=self.headers)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"]["code"], "no_photo")


class KioskSimulatorRecoveryTests(KioskCashBase):
    """The simulator's journal survives a power cut and replays exactly once."""

    def _sim(self, tmp):
        import importlib.util

        spec = importlib.util.spec_from_file_location("kiosk_sim", ROOT / "tools" / "kiosk_sim" / "kiosk_sim.py")
        sim = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sim)
        client = self.client

        def send(api, method, path, body=None):
            headers = {"Authorization": f"Bearer {api.token}"} if api.token else {}
            r = client.request(method, path, json=body, headers=headers)
            return r.status_code, (r.json() if r.content else {})

        sim.Api._send = send
        api = sim.Api("http://test", self.device.device_id, self.credential)
        api.sign_in()
        return sim, api, sim.Journal(Path(tmp) / "journal.json")

    def test_power_loss_after_stack_then_replay_credits_once(self):
        import tempfile

        due = self.lookup()["remaining"]
        with tempfile.TemporaryDirectory() as tmp:
            sim, api, journal = self._sim(tmp)
            with self.assertRaises(SystemExit):
                sim.pay(api, journal, "T000TEST", [1000, 1000], crash_after=2, patience=1)
            self.assertEqual(self.lookup()["amount_paid"], 1000)      # 2nd note only in the journal
            sim2, api2, journal2 = self._sim(tmp)                       # "reboot": fresh process state
            self.assertEqual(len(journal2.unconfirmed()), 1)
            sim2.replay(api2, journal2, patience=1)
            sim2.replay(api2, journal2, patience=1)                     # a second replay changes nothing
            self.assertEqual(self.lookup()["amount_paid"], min(2000, due))
            self.assertEqual(journal2.unconfirmed(), [])


class DeskCashFixTests(KioskCashBase):
    """The staffed-desk path: no silent clamp, retries keyed on a request id."""

    def _desk_pay(self, amount, request_id=None):
        from app.services.public_pay import pay_public_session
        import asyncio

        with self.Session() as db:
            row = db.get(ParkingSession, self.visit_id)
            return asyncio.run(pay_public_session(db, row, method="KIOSK_CASH", amount=amount, operator_id=1,
                                                  audience="operator", request_id=request_id))

    def test_overpayment_is_reported_as_change_not_clamped_silently(self):
        due = self.lookup()["remaining"]
        out = self._desk_pay(due + 2000)
        self.assertEqual(out["change_due"], 2000)
        self.assertEqual(out["transaction"]["amount"], due)
        with self.Session() as db:
            txn = db.scalar(select(PaymentTransaction))
            self.assertEqual(txn.extra["tendered"], due + 2000)

    def test_partial_retry_with_request_id_is_credited_once(self):
        first = self._desk_pay(500, request_id="req-abc-12345")
        again = self._desk_pay(500, request_id="req-abc-12345")
        self.assertFalse(first["duplicate"])
        self.assertTrue(again["duplicate"])
        with self.Session() as db:
            self.assertEqual(int(paid_total(db, self.visit_id)), 500)


@unittest.skipUnless(os.environ.get("ZIRP_TEST_POSTGRES_URL"), "set ZIRP_TEST_POSTGRES_URL to a disposable PostgreSQL database")
class KioskCashPostgresTests(KioskCashBase):
    def make_engine(self):
        return create_engine(os.environ["ZIRP_TEST_POSTGRES_URL"], pool_size=12, max_overflow=4)

    def test_8_simultaneous_repeats_of_one_note_credit_once(self):
        op, _ = self.open_op()

        def send(_):
            with TestClient(app) as c:
                return c.post(f"/kiosk/v1/cash-operations/{op}/notes", json={"device_seq": 1, "denomination": 1000},
                              headers=self.headers).status_code

        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(send, range(8)))
        self.assertTrue(all(c == 200 for c in codes), codes)
        with self.Session() as db:
            self.assertEqual(int(paid_total(db, self.visit_id)), 1000)
            self.assertEqual(len(db.scalars(select(PaymentTransaction)).all()), 1)

    def test_simultaneous_notes_never_credit_more_than_owed(self):
        due = self.lookup()["remaining"]
        op, _ = self.open_op()
        count = due // 1000 + 4

        def send(seq):
            with TestClient(app) as c:
                return c.post(f"/kiosk/v1/cash-operations/{op}/notes",
                              json={"device_seq": seq, "denomination": 1000}, headers=self.headers).json()

        with ThreadPoolExecutor(8) as pool:
            outs = list(pool.map(send, range(1, count + 1)))
        with self.Session() as db:
            self.assertEqual(int(paid_total(db, self.visit_id)), due)
        self.assertEqual(sum(o["credited"] for o in outs), due)
        self.assertEqual(sum(o["change_due"] for o in outs), count * 1000 - due)


if __name__ == "__main__":
    unittest.main()
