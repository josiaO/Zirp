"""Pairing an Android cash kiosk by approval: no enrolment code to copy."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
import sys
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api_main import app, ensure_roles
from app.db import Base, get_db
from app.models import KioskDevice, Role, SiteSetting, User, UserRole
from app.security import hash_password
from tests.step_up_help import confirmed  # noqa: E402


class KioskPairingTests(unittest.TestCase):
    def setUp(self):
        from app.api.kiosk_cash import reset_lookup_limiter

        reset_lookup_limiter()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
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
            role = db.scalar(select(Role).where(Role.name == "Admin"))
            admin = User(username="boss", full_name="Boss", password_hash=hash_password("correct-horse"))
            db.add(admin)
            db.flush()
            db.add(UserRole(user_id=admin.id, role_id=role.id))
            db.commit()
        self.client = TestClient(app)
        r = self.client.post("/auth/login", json={"username": "boss", "password": "correct-horse"})
        self.assertEqual(r.status_code, 200, r.text)
        self.admin = confirmed(self.client, {"Authorization": f"Bearer {r.json()['token']}"})

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def ask(self, name="Exit kiosk"):
        secret = secrets.token_urlsafe(32)
        r = self.client.post("/kiosk/v1/pairing", json={"name": name, "secret": secret, "app_version": "1.0"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), secret

    def poll(self, request_id, secret):
        return self.client.get(f"/kiosk/v1/pairing/{request_id}", headers={"X-Pairing-Secret": secret})

    def test_the_setup_code_never_offers_less_than_the_site_uses(self):
        from unittest.mock import patch

        def code():
            return self.client.get("/kiosk-cash/pairing", headers=self.admin).json()["setup_code"]

        with patch("app.services.kiosk_pairing.server_addresses", return_value=["192.0.2.10"]):
            with patch("app.services.kiosk_tls.kiosk_tls_info", return_value=None):        # switched off
                self.assertIn("http://192.0.2.10:", code())
            with patch("app.services.kiosk_tls.kiosk_tls_info", return_value={"port": 8761, "pin": "sha256/x"}):
                self.assertIn('"https://192.0.2.10:8761"],"server_pin":"sha256/x"', code())
            # A certificate that cannot be read: no code, never a plain one.
            with patch("app.services.kiosk_tls.kiosk_tls_info", side_effect=FileNotFoundError("made up")):
                self.assertEqual(code(), "")

    def test_approve_then_the_kiosk_collects_a_working_credential_once(self):
        req, secret = self.ask()
        self.assertRegex(req["code"], r"^\d{4}$")
        self.assertEqual(self.poll(req["request_id"], secret).json(), {"status": "pending", "code": req["code"]})

        waiting = self.client.get("/kiosk-cash/pairing", headers=self.admin).json()
        self.assertEqual([(w["name"], w["code"]) for w in waiting["requests"]], [("Exit kiosk", req["code"])])
        self.assertNotIn("secret_hash", waiting["requests"][0])
        self.assertIn("server_addresses", waiting)

        r = self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", headers=self.admin, json={})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["kind"], "ANDROID_CASH")

        answer = self.poll(req["request_id"], secret).json()
        self.assertEqual(answer["status"], "approved")
        self.assertEqual(answer["name"], "Exit kiosk")
        login = self.client.post("/kiosk/auth", json={"device_id": answer["device_id"], "credential": answer["credential"]})
        self.assertEqual(login.status_code, 200, login.text)
        device = self.client.get("/kiosk/v1/device", headers={"Authorization": f"Bearer {login.json()['token']}"})
        self.assertEqual(device.status_code, 200, device.text)

        # Only once, and the credential is not stored anywhere in clear.
        self.assertEqual(self.poll(req["request_id"], secret).json(), {"status": "collected"})
        with self.Session() as db:
            self.assertNotIn(answer["credential"], str(db.get(SiteSetting, "kiosk_pairing").value))
        self.assertEqual(self.client.get("/kiosk-cash/pairing", headers=self.admin).json()["requests"], [])

    def test_wrong_secret_reveals_nothing(self):
        req, _secret = self.ask()
        self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", headers=self.admin, json={})
        r = self.poll(req["request_id"], secrets.token_urlsafe(32))
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("credential", r.text)

    def test_reject_and_expiry(self):
        req, secret = self.ask()
        self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/reject", headers=self.admin)
        self.assertEqual(self.poll(req["request_id"], secret).json(), {"status": "rejected"})
        with self.Session() as db:
            self.assertEqual(db.scalars(select(KioskDevice)).all(), [])

        req, secret = self.ask()
        with self.Session() as db:
            row = db.get(SiteSetting, "kiosk_pairing")
            value = {"requests": dict(row.value["requests"])}
            entry = dict(value["requests"][req["request_id"]])
            entry["created_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
            value["requests"][req["request_id"]] = entry
            row.value = value
            db.commit()
        self.assertEqual(self.poll(req["request_id"], secret).json(), {"status": "expired"})
        r = self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", headers=self.admin, json={})
        self.assertEqual(r.status_code, 404)

    def test_a_revoked_device_collects_nothing(self):
        req, secret = self.ask()
        device = self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", headers=self.admin, json={}).json()
        self.client.post(f"/kiosk-devices/{device['id']}/revoke", headers=self.admin)
        self.assertEqual(self.poll(req["request_id"], secret).json(), {"status": "rejected"})

    def test_only_admins_see_and_approve_and_waiting_is_bounded(self):
        req, _ = self.ask()
        self.assertIn(self.client.get("/kiosk-cash/pairing").status_code, (401, 403))
        self.assertIn(self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", json={}).status_code, (401, 403))
        for _ in range(4):
            self.ask()
        r = self.client.post("/kiosk/v1/pairing", json={"name": "x", "secret": secrets.token_urlsafe(32)})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.client.post("/kiosk/v1/pairing", json={"name": "x", "secret": "short"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
