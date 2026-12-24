"""Help calls from an Android kiosk reach the desk, with photo and voice."""

from __future__ import annotations

import base64
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api_main import app, ensure_roles
from app.db import Base, get_db
from app.models import Role, User, UserRole
from app.security import hash_password
from tests.step_up_help import confirmed  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
M4A = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class KioskHelpTests(unittest.TestCase):
    def setUp(self):
        from app.api.kiosk_cash import reset_lookup_limiter

        reset_lookup_limiter()
        self.media = tempfile.TemporaryDirectory()
        patcher = mock.patch("app.services.kiosk_help.media_dir", return_value=Path(self.media.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.media.cleanup)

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
            for username, role_name in (("boss", "Admin"), ("desk", "Operator"), ("viewer", "Kiosk Operator")):
                role = db.scalar(select(Role).where(Role.name == role_name))
                user = User(username=username, full_name=username.title(), password_hash=hash_password("correct-horse"))
                db.add(user)
                db.flush()
                db.add(UserRole(user_id=user.id, role_id=role.id))
            db.commit()
        self.client = TestClient(app)
        self.admin = confirmed(self.client, self.login("boss"))
        self.desk = self.login("desk")
        self.kiosk = self.pair_kiosk("Exit kiosk")

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def login(self, username):
        r = self.client.post("/auth/login", json={"username": username, "password": "correct-horse"})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['token']}"}

    def pair_kiosk(self, name):
        secret = secrets.token_urlsafe(32)
        req = self.client.post("/kiosk/v1/pairing", json={"name": name, "secret": secret}).json()
        self.client.post(f"/kiosk-cash/pairing/{req['request_id']}/approve", headers=self.admin, json={})
        answer = self.client.get(f"/kiosk/v1/pairing/{req['request_id']}", headers={"X-Pairing-Secret": secret}).json()
        login = self.client.post("/kiosk/auth", json={"device_id": answer["device_id"], "credential": answer["credential"]})
        self.assertEqual(login.status_code, 200, login.text)
        return {"Authorization": f"Bearer {login.json()['token']}"}

    def call(self, **extra):
        body = {"reason": "note_stuck", "message": "My note is stuck", "plate": "T000TEST", "screen": "paying",
                "language": "sw", **extra}
        return self.client.post("/kiosk/v1/help", headers=self.kiosk, json=body)

    def test_the_desk_sees_the_call_with_photo_and_voice_and_answers(self):
        r = self.call(photo_jpeg=base64.b64encode(JPEG).decode(), audio=base64.b64encode(M4A).decode())
        self.assertEqual(r.status_code, 200, r.text)
        call = r.json()
        self.assertEqual(call["status"], "open")

        calls = self.client.get("/kiosk-cash/help", headers=self.desk)
        self.assertEqual(calls.status_code, 200, calls.text)
        [seen] = calls.json()
        self.assertEqual((seen["device_name"], seen["reason"], seen["plate"]), ("Exit kiosk", "note_stuck", "T000TEST"))
        self.assertEqual(self.client.get(seen["photo_url"], headers=self.desk).content, JPEG)
        voice = self.client.get(seen["audio_url"], headers=self.desk)
        self.assertEqual((voice.content, voice.headers["content-type"]), (M4A, "audio/mp4"))

        r = self.client.post(f"/kiosk-cash/help/{call['id']}/answer", headers=self.desk,
                             json={"status": "coming", "reply": "On my way, 1 minute"})
        self.assertEqual(r.status_code, 200, r.text)
        status = self.client.get(f"/kiosk/v1/help/{call['id']}", headers=self.kiosk).json()
        self.assertEqual((status["status"], status["reply"], status["answered_by"]), ("coming", "On my way, 1 minute", "Desk"))

        self.client.post(f"/kiosk-cash/help/{call['id']}/answer", headers=self.desk, json={"status": "resolved"})
        self.assertEqual(self.client.get("/kiosk-cash/help", headers=self.desk).json(), [])
        self.assertEqual(len(self.client.get("/kiosk-cash/help?include_closed=true", headers=self.desk).json()), 1)

    def test_a_call_without_media_and_the_driver_cancelling(self):
        call = self.call().json()
        [seen] = self.client.get("/kiosk-cash/help", headers=self.desk).json()
        self.assertIsNone(seen["photo_url"])
        self.assertEqual(self.client.get(f"/kiosk-cash/help/{call['id']}/photo.jpg", headers=self.desk).status_code, 404)
        self.assertEqual(self.client.post(f"/kiosk/v1/help/{call['id']}/cancel", headers=self.kiosk).json()["status"], "cancelled")
        self.assertEqual(self.client.get("/kiosk-cash/help", headers=self.desk).json(), [])
        r = self.client.post(f"/kiosk-cash/help/{call['id']}/answer", headers=self.desk, json={"status": "coming"})
        self.assertEqual(r.status_code, 409)

    def test_pressing_help_again_rings_the_same_call(self):
        ids = {self.call().json()["id"] for _ in range(5)}
        self.assertEqual(len(ids), 3)
        calls = self.client.get("/kiosk-cash/help", headers=self.desk).json()
        self.assertEqual(len(calls), 3)
        self.assertEqual(max(c["rings"] for c in calls), 3)

    def test_bad_media_and_other_kiosks_and_people_are_refused(self):
        self.assertEqual(self.call(photo_jpeg=base64.b64encode(b"GIF89a").decode()).status_code, 422)
        self.assertEqual(self.call(audio=base64.b64encode(b"not audio").decode()).status_code, 422)
        self.assertEqual(self.call(photo_jpeg="***").status_code, 422)

        call = self.call().json()
        other = self.pair_kiosk("Entry kiosk")
        self.assertEqual(self.client.get(f"/kiosk/v1/help/{call['id']}", headers=other).status_code, 404)
        self.assertEqual(self.client.post(f"/kiosk/v1/help/{call['id']}/cancel", headers=other).status_code, 404)
        # A kiosk cannot read the desk's list; a person without a desk role cannot either.
        self.assertEqual(self.client.get("/kiosk-cash/help", headers=self.kiosk).status_code, 403)
        self.assertEqual(self.client.get("/kiosk-cash/help", headers=self.login("viewer")).status_code, 403)
        self.assertEqual(self.client.post("/kiosk/v1/help", json={}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
