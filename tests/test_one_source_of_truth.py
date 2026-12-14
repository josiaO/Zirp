"""Desktop and browser console read the same lists after a delete.

The desktop used to hide kiosk service accounts ("kiosk-device:...") on its
own, while GET /users returned them. A kiosk that had taken money is kept as
DELETED with a disabled account, so after deleting it in the desktop the
browser console's Users page still listed it. The server now decides what is
listed, for every client.
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_kiosk_delete import KioskDeleteTests  # noqa: E402

from app.models import KioskDevice, User  # noqa: E402


class OneSourceOfTruthTests(KioskDeleteTests):
    # Run only the tests below, not the inherited kiosk-delete suite again.
    test_an_unused_kiosk_is_removed_with_its_account = None
    test_a_kiosk_that_took_cash_leaves_the_list_but_its_money_stays = None
    test_a_kiosk_with_a_payment_in_progress_is_not_deleted = None
    test_only_administrators_delete = None

    def usernames(self):
        r = self.client.get("/users", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        return {u["username"] for u in r.json()}

    def test_users_list_never_contains_kiosk_accounts(self):
        names = self.usernames()
        self.assertIn("boss", names)
        self.assertFalse([n for n in names if n.startswith("kiosk-device:")], names)

    def test_a_deleted_kiosk_with_history_is_gone_from_every_list(self):
        op, _ = self.open_op()
        self.note(op, 1, 1000)
        self.assertEqual(self.client.post(f"/kiosk/v1/cash-operations/{op}/complete",
                                          json={"reason": "driver_cancelled"}, headers=self.headers).status_code, 200)
        r = self.client.delete(f"/kiosk-devices/{self.device.id}", headers=self.admin)
        self.assertEqual(r.json()["outcome"], "hidden")
        with self.Session() as db:
            account = db.get(User, db.get(KioskDevice, self.device.id).user_id)
            self.assertIsNotNone(account)  # kept for the money records
            username = account.username
        self.assertNotIn(username, self.usernames())
        self.assertNotIn(self.device.device_id, self.listed())

    def test_kiosk_accounts_cannot_be_edited_or_deleted_as_people(self):
        with self.Session() as db:
            uid = db.get(KioskDevice, self.device.id).user_id
        r = self.client.delete(f"/users/{uid}", headers=self.admin)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("Kiosk devices", r.json()["detail"])
        r = self.client.patch(f"/users/{uid}", json={"status": "ACTIVE"}, headers=self.admin)
        self.assertEqual(r.status_code, 409, r.text)
        with self.Session() as db:
            self.assertIsNotNone(db.get(User, uid))

    def test_the_kiosk_prefix_is_reserved(self):
        r = self.client.post("/users", headers=self.admin, json={
            "username": "kiosk-device:fake", "full_name": "Fake", "password": "correct-horse-battery",
            "status": "ACTIVE", "roles": ["Admin"]})
        self.assertEqual(r.status_code, 400, r.text)
        with self.Session() as db:
            self.assertIsNone(db.scalar(select(User).where(User.username == "kiosk-device:fake")))


def test_desktop_logout_ends_the_server_session_and_forgets_it():
    from unittest import mock

    from app.desktop.api import ApiClient

    client = ApiClient(base_url="http://site-server.test:8760")
    client.token, client.username, client.permissions = "abc", "admin", {"*"}
    client.navigation, client.modules = [{"page": "users"}], {"profile": "X"}
    with mock.patch("app.desktop.api.httpx.post") as post:
        client.logout()
    assert post.call_args[0][0] == "http://site-server.test:8760/auth/logout"
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer abc"}
    assert (client.token, client.username, client.permissions, client.navigation, client.modules) == ("", "", set(), [], {})
    with mock.patch("app.desktop.api.httpx.post", side_effect=OSError("down")):
        client.token = "again"
        client.logout()  # unreachable server: still signed out here
    assert client.token == ""


def test_setup_wizard_reads_the_saved_driver_language():
    """The wizard showed English whatever was saved: it read a topology row with no language."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.db import Base
    from app.services.modules import onboarding_status
    from app.services.site_policy import save_site_policy

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        save_site_policy(db, {"language": "sw", "timezone": "Africa/Dar_es_Salaam"})
        assert onboarding_status(db)["site_policy"]["language"] == "sw"
        save_site_policy(db, {"language": "en"})
        assert onboarding_status(db)["site_policy"]["language"] == "en"


def test_desktop_offers_only_translated_driver_languages():
    from app.services.public_pay_i18n import PAY_PAGE_STRINGS

    source = (ROOT / "app/desktop/main/00_context.py").read_text(encoding="utf-8")
    assert 'DRIVER_LANGUAGES = (("en", "English"), ("sw", "Kiswahili"))' in source
    assert {"en", "sw"} <= set(PAY_PAGE_STRINGS)
