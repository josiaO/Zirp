"""Deleting a kiosk, not only revoking it.

A kiosk that never took money is removed with its service account. One that
did is kept as DELETED (the money records stay for the accounts) and leaves
the list. A kiosk with a payment still open cannot be deleted.
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_kiosk_cash import KioskCashBase  # noqa: E402

from app.models import AuthSession, KioskDevice, Role, User, UserRole  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.kiosk_devices import create_device  # noqa: E402

from tests.step_up_help import confirmed  # noqa: E402


class KioskDeleteTests(KioskCashBase):
    def setUp(self):
        super().setUp()
        with self.Session() as db:
            role = db.scalar(select(Role).where(Role.name == "Admin"))
            admin = User(username="boss", full_name="Boss", password_hash=hash_password("correct-horse"))
            db.add(admin)
            db.flush()
            db.add(UserRole(user_id=admin.id, role_id=role.id))
            db.commit()
        r = self.client.post("/auth/login", json={"username": "boss", "password": "correct-horse"})
        self.assertEqual(r.status_code, 200, r.text)
        self.admin = confirmed(self.client, {"Authorization": f"Bearer {r.json()['token']}"})

    def listed(self):
        r = self.client.get("/kiosk-devices", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        return {d["device_id"] for d in r.json()}

    def test_an_unused_kiosk_is_removed_with_its_account(self):
        with self.Session() as db:
            spare, _ = create_device(db, name="Spare", created_by=None, kind="ANDROID_CASH")
            spare_pk, spare_user, spare_id = spare.id, spare.user_id, spare.device_id
        self.assertIn(spare_id, self.listed())
        r = self.client.delete(f"/kiosk-devices/{spare_pk}", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["outcome"], "deleted")
        self.assertNotIn(spare_id, self.listed())
        with self.Session() as db:
            self.assertIsNone(db.get(KioskDevice, spare_pk))
            self.assertIsNone(db.get(User, spare_user))
            self.assertEqual(db.scalars(select(UserRole).where(UserRole.user_id == spare_user)).all(), [])
        self.assertEqual(self.client.delete(f"/kiosk-devices/{spare_pk}", headers=self.admin).status_code, 404)

    def test_a_kiosk_that_took_cash_leaves_the_list_but_its_money_stays(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        done = self.client.post(f"/kiosk/v1/cash-operations/{op}/complete", json={"reason": "driver_cancelled"},
                                headers=self.headers)
        self.assertEqual(done.status_code, 200, done.text)
        r = self.client.delete(f"/kiosk-devices/{self.device.id}", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["outcome"], "hidden")
        self.assertNotIn(self.device.device_id, self.listed())
        with self.Session() as db:
            row = db.get(KioskDevice, self.device.id)
            self.assertEqual(row.status, "DELETED")
            self.assertEqual(row.credential_hash, "")
            self.assertIsNotNone(row.revoked_at)
            self.assertEqual(db.scalars(select(AuthSession).where(AuthSession.user_id == row.user_id)).all(), [])
        # Signed out, and it cannot sign in again.
        self.assertIn(self.client.get("/kiosk/v1/visits/lookup", params={"q": "T000TEST"}, headers=self.headers).status_code,
                      (401, 403))
        r = self.client.post("/kiosk/auth", json={"device_id": self.device.device_id, "credential": self.credential})
        self.assertIn(r.status_code, (401, 403))

    def test_a_kiosk_with_a_payment_in_progress_is_not_deleted(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        r = self.client.delete(f"/kiosk-devices/{self.device.id}", headers=self.admin)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("unfinished cash payment", r.json()["detail"])
        self.assertIn(self.device.device_id, self.listed())
        with self.Session() as db:
            self.assertEqual(db.get(KioskDevice, self.device.id).status, "ACTIVE")

    def test_only_administrators_delete(self):
        self.assertIn(self.client.delete(f"/kiosk-devices/{self.desk_device.id}").status_code, (401, 403))
        self.assertIn(self.client.delete(f"/kiosk-devices/{self.desk_device.id}", headers=self.sup_headers).status_code,
                      (401, 403))
        self.assertIn(self.client.delete(f"/kiosk-devices/{self.desk_device.id}", headers=self.headers).status_code,
                      (401, 403))
