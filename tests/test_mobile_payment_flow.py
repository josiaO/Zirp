"""The public pay flow with ClickPesa: nothing is credited before the provider confirms it.

Only ClickPesa's answers are replaced. Whole scenarios against the mock ClickPesa
server are in test_payments_mock_clickpesa.py.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api_main import app, ensure_roles
from app.config import settings
from app.db import Base, get_db
from app.infrastructure.payments import PROVIDERS, is_external_provider, list_payment_providers
from app.infrastructure.payments.clickpesa import payload_checksum
from app.infrastructure.payments.common import ProviderError, normalize_msisdn, redact, to_minor_units
from app.models import ParkingSession, PaymentIntent, PaymentTransaction, Role, User, UserRole
from app.security import hash_password
from app.services import mobile_payments

API_KEY = "demo-api-key-0001"
CHECKSUM_KEY = "demo-checksum-key-0001"
BASE_URL = "http://clickpesa.test/third-parties"


class FakeHTTP:
    """ClickPesa's answers. ``record`` is what it says about the payment when asked."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.fail_with: ProviderError | None = None
        self.record: dict | None = None

        class _Breaker:
            def snapshot(self):
                return {"state": "CLOSED"}

        self.breaker = _Breaker()

    async def request(self, method, url, *, headers=None, json=None):
        self.calls.append((method, url, json))
        if self.fail_with is not None:
            raise self.fail_with
        if url.endswith("/generate-token"):
            return 200, {"success": True, "token": "Bearer demo.token"}
        assert headers and headers["Authorization"] == "Bearer demo.token"
        if "preview-ussd-push-request" in url:
            return 200, {"activeFees": [], "availableMethods": []}
        if "initiate-ussd-push-request" in url:
            return 200, {"id": "ORD4321", "status": "PROCESSING", "orderReference": json["orderReference"], "paymentReference": "PR1"}
        if method == "GET" and self.record is not None:
            return 200, [self.record]
        return 404, {"message": "not found"}

    def pushes(self) -> int:
        return sum("initiate-ussd-push-request" in url for _, url, _ in self.calls)


def payment(tx_ref: str, *, amount="1500", currency="TZS", status="SUCCESS") -> dict:
    return {"id": "ORD4321", "orderReference": tx_ref, "paymentReference": "PR1", "status": status,
            "collectedAmount": amount, "collectedCurrency": currency}


class CommonHelpersTests(unittest.TestCase):
    def test_e164_normalisation(self):
        self.assertEqual(normalize_msisdn("0712 345 678"), "+255712345678")
        self.assertEqual(normalize_msisdn("+255712345678"), "+255712345678")
        self.assertEqual(normalize_msisdn("255712345678"), "+255712345678")
        self.assertEqual(normalize_msisdn("712345678"), "+255712345678")
        self.assertEqual(normalize_msisdn("+254700111222"), "+254700111222")
        with self.assertRaises(ValueError):
            normalize_msisdn("12")

    def test_minor_units_use_decimal(self):
        self.assertEqual(to_minor_units("1500", "TZS"), 1500)
        self.assertEqual(to_minor_units("15.50", "USD"), 1550)
        self.assertEqual(to_minor_units(Decimal("0.1") + Decimal("0.2"), "USD"), 30)

    def test_redaction_masks_secrets_and_phones(self):
        out = redact({"secret_key": "demo-abc", "phone_number": "255712345678",
                      "nested": {"Authorization": "Bearer x", "amount": 10}})
        self.assertEqual(out["secret_key"], "***")
        self.assertTrue(out["phone_number"].endswith("678"))
        self.assertNotIn("255712345", out["phone_number"])
        self.assertEqual(out["nested"]["Authorization"], "***")
        self.assertEqual(out["nested"]["amount"], 10)


class MobilePaymentFlowTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        Base.metadata.create_all(self.engine)

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        with self.Session() as db:
            ensure_roles(db)
            from app.services.modules import apply_profile
            apply_profile(db, "PARKING_PRO")
            admin_role = db.scalar(select(Role).where(Role.name == "Admin"))
            user = User(username="admin", full_name="Test Admin", password_hash=hash_password("correct-horse"))
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role_id=admin_role.id))
            row = ParkingSession(plate="T123ABC", status="CLOSED", currency="TZS", amount_due=1500, amount_paid=0,
                                 public_token="tok-flow-1", entry_time=datetime.now(timezone.utc) - timedelta(hours=2))
            db.add(row)
            db.commit()
            self.session_id = row.id
        self.http = FakeHTTP()
        self.provider = PROVIDERS["clickpesa"]
        self._saved = (self.provider._http, self.provider._token, self.provider._token_at)
        self.provider._http, self.provider._token = self.http, ""
        self._patches = [
            patch.object(settings, "clickpesa_base_url", BASE_URL),
            patch.object(settings, "clickpesa_client_id", "demo-client"),
            patch.object(settings, "clickpesa_api_key", API_KEY),
            patch.object(settings, "clickpesa_checksum_key", CHECKSUM_KEY),
            patch.object(settings, "payments_mobile_provider", "clickpesa"),
        ]
        for p in self._patches:
            p.start()
        mobile_payments.reset_stats()
        self.client = TestClient(app)
        token = self.client.post("/auth/login", json={"username": "admin", "password": "correct-horse"}).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.client.close()
        for p in self._patches:
            p.stop()
        self.provider._http, self.provider._token, self.provider._token_at = self._saved
        app.dependency_overrides.clear()
        self.engine.dispose()

    # -- helpers ---------------------------------------------------------
    def _start(self, phone="0712345678", **extra):
        res = self.client.post("/api/public/payment-intents", json={"token": "tok-flow-1", "phone": phone, **extra})
        return res

    def _tx_ref(self) -> str:
        with self.Session() as db:
            intent = db.scalar(select(PaymentIntent).where(PaymentIntent.provider_id == "clickpesa"))
            return intent.idempotency_key

    def _webhook(self, tx_ref: str, *, key: str = CHECKSUM_KEY):
        body = {"event": "PAYMENT RECEIVED", "data": payment(tx_ref)}
        body["checksum"] = payload_checksum(key, body)
        return self.client.post("/api/webhooks/clickpesa", content=json.dumps(body).encode())

    def _ledger(self):
        with self.Session() as db:
            txns = db.scalars(select(PaymentTransaction)).all()
            row = db.get(ParkingSession, self.session_id)
            return txns, float(row.amount_paid or 0), row.status

    # -- tests -----------------------------------------------------------
    def test_intent_is_pending_and_nothing_is_paid_until_verified(self):
        res = self._start()
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["intent"]["status"], "PENDING")
        self.assertEqual(body["intent"]["amount"], 1500.0)
        self.assertTrue(body["intent"]["phone"].endswith("678"))
        self.assertNotIn("255712345678", res.text)
        txns, paid, status = self._ledger()
        self.assertEqual(txns, [])
        self.assertEqual(paid, 0.0)
        self.assertNotEqual(status, "PAID")
        # The instant simulated path is closed while a real provider is active.
        sim = self.client.post("/p/tok-flow-1/pay", json={"method": "MOBILE_SIMULATED"})
        self.assertEqual(sim.status_code, 409)
        # Status endpoint exposes the pending intent, still unpaid.
        st = self.client.get("/api/public/payment-status/tok-flow-1")
        self.assertEqual(st.status_code, 200)
        self.assertFalse(st.json()["paid"])
        self.assertEqual(st.json()["intent"]["status"], "PENDING")
        self.assertEqual(st.json()["mobile_provider"], "clickpesa")

    def test_repeat_prompt_to_same_phone_is_refused_with_retry_after(self):
        self.assertEqual(self._start().status_code, 200)
        with self.Session() as db:  # the first push failed, so no pending intent is reused
            for intent in db.scalars(select(PaymentIntent)).all():
                intent.status = "FAILED"
            db.commit()
        again = self._start(phone="+255 712 345 678")
        self.assertEqual(again.status_code, 429, again.text)
        self.assertGreaterEqual(int(again.headers["retry-after"]), 1)
        self.assertNotIn("255712345678", again.text)
        with self.Session() as db:
            self.assertEqual(len(db.scalars(select(PaymentIntent)).all()), 1)

    def test_webhook_with_invalid_signature_is_rejected(self):
        self._start()
        tx_ref = self._tx_ref()
        res = self._webhook(tx_ref, key="somebody-elses-key")
        self.assertEqual(res.status_code, 401)
        txns, paid, _ = self._ledger()
        self.assertEqual(txns, [])
        self.assertEqual(paid, 0.0)
        self.assertEqual(mobile_payments.stats()["webhooks_rejected"], 1)

    def test_signed_webhook_still_requires_server_side_verification(self):
        self._start()
        tx_ref = self._tx_ref()
        # Provider verify says still pending -> genuine webhook must NOT credit.
        self.http.record = payment(tx_ref, status="PROCESSING")
        res = self._webhook(tx_ref)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()["credited"])
        txns, paid, _ = self._ledger()
        self.assertEqual(txns, [])
        self.assertEqual(paid, 0.0)
        self.assertTrue(any(method == "GET" and url.endswith(f"/payments/{tx_ref}") for method, url, _ in self.http.calls))

    def test_verified_webhook_credits_once_and_duplicates_are_idempotent(self):
        self._start()
        tx_ref = self._tx_ref()
        self.http.record = payment(tx_ref)
        first = self._webhook(tx_ref)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["credited"])
        for _ in range(3):
            again = self._webhook(tx_ref)
            self.assertEqual(again.status_code, 200)
            self.assertFalse(again.json()["credited"])
            self.assertTrue(again.json()["duplicate"])
        txns, paid, status = self._ledger()
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].status, "SUCCEEDED")
        self.assertEqual(txns[0].provider_id, "clickpesa")
        self.assertEqual(txns[0].provider_transaction_id, "clickpesa:ORD4321")
        self.assertEqual(paid, 1500.0)
        self.assertEqual(status, "PAID")
        with self.Session() as db:
            intent = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == tx_ref))
            self.assertEqual(intent.status, "SUCCEEDED")
            self.assertEqual(txns[0].intent_id, intent.id)
        st = self.client.get("/api/public/payment-status/tok-flow-1").json()
        self.assertTrue(st["paid"])

    def test_wrong_amount_currency_or_reference_never_credits(self):
        self._start()
        tx_ref = self._tx_ref()
        cases = [
            payment(tx_ref, amount="1000"),                # short payment
            payment(tx_ref, currency="USD"),             # wrong currency
            payment("SOMEONE-ELSE"),        # foreign reference
        ]
        for record in cases:
            with self.subTest(case=record):
                with self.Session() as db:
                    intent = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == tx_ref))
                    intent.status = "PENDING"
                    db.commit()
                self.http.record = record
                res = self._webhook(tx_ref)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertFalse(res.json()["credited"])
                self.assertEqual(res.json()["status"], "MISMATCH")
                txns, paid, _ = self._ledger()
                self.assertEqual(txns, [])
                self.assertEqual(paid, 0.0)
        self.assertEqual(mobile_payments.stats()["mismatches"], 3)

    def test_unknown_reference_webhook_is_acknowledged_but_ignored(self):
        res = self._webhook("NOPE")
        self.assertEqual(res.status_code, 202)
        self.assertTrue(res.json()["ignored"])
        self.assertEqual(self._ledger()[0], [])

    def test_reconciliation_converts_pending_to_succeeded_exactly_once(self):
        self._start()
        tx_ref = self._tx_ref()
        with self.Session() as db:  # old enough for the reconciler to pick up
            intent = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == tx_ref))
            intent.created_at = datetime.now(timezone.utc) - timedelta(minutes=2)
            db.commit()
        self.http.record = payment(tx_ref)
        first = asyncio.run(mobile_payments.reconcile_pending(self.Session))
        self.assertEqual(first["checked"], 1)
        self.assertEqual(first["credited"], 1)
        second = asyncio.run(mobile_payments.reconcile_pending(self.Session))
        self.assertEqual(second["checked"], 0)
        txns, paid, status = self._ledger()
        self.assertEqual(len(txns), 1)
        self.assertEqual(paid, 1500.0)
        self.assertEqual(status, "PAID")
        # Operator endpoint shares the same code path and is idempotent too.
        res = self.client.post("/payments/reconcile", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["credited"], 0)

    def test_reconciliation_expires_stale_pending_without_crediting(self):
        self._start()
        tx_ref = self._tx_ref()
        with self.Session() as db:
            intent = db.scalar(select(PaymentIntent).where(PaymentIntent.idempotency_key == tx_ref))
            intent.created_at = datetime.now(timezone.utc) - timedelta(hours=3)
            db.commit()
        self.http.record = payment(tx_ref, status="PROCESSING")
        out = asyncio.run(mobile_payments.reconcile_pending(self.Session))
        self.assertEqual(out["expired"], 1)
        self.assertEqual(self._ledger()[0], [])

    def test_provider_unavailable_leaves_cash_and_local_parking_working(self):
        self.http.fail_with = ProviderError("clickpesa unreachable: ConnectTimeout", code="connect_failed", retryable=True)
        res = self._start()
        self.assertEqual(res.status_code, 503, res.text)
        self.assertFalse(res.json()["ok"])
        self.assertEqual(res.json()["intent"]["status"], "FAILED")
        self.assertNotIn(API_KEY, res.text)
        # Cash at the kiosk is a local ledger write and keeps working.
        cash = self.client.post("/p/tok-flow-1/kiosk-pay", headers=self.headers, json={"method": "KIOSK_CASH"})
        self.assertEqual(cash.status_code, 200, cash.text)
        self.assertTrue(cash.json()["paid"])
        txns, paid, status = self._ledger()
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].provider_id, "kiosk_manual")
        self.assertEqual(status, "PAID")
        # Health still answers and reports the provider truthfully.
        health = self.client.get("/payments/health", headers=self.headers)
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["providers"]["clickpesa"]["mode"], "MOCK")
        self.assertNotIn(API_KEY, health.text)
        self.assertNotIn(CHECKSUM_KEY, health.text)

    def test_repeat_start_reuses_fresh_pending_intent(self):
        first = self._start().json()
        second = self._start().json()
        self.assertTrue(second.get("reused"))
        self.assertEqual(first["intent"]["reference"], second["intent"]["reference"])
        self.assertEqual(self.http.pushes(), 1)

    def test_receipt_page_uses_intent_flow_when_provider_is_external(self):
        page = self.client.get("/p/tok-flow-1")
        self.assertEqual(page.status_code, 200)
        self.assertIn("/api/public/payment-intents", page.text)
        self.assertIn('id="phone"', page.text)
        self.assertIn("const externalPay = true", page.text)
        status = self.client.get("/p/tok-flow-1/status").json()
        self.assertEqual(status["pay_endpoint"], "/api/public/payment-intents")
        self.assertEqual(status["pay_methods"], ["MOBILE_MONEY", "KIOSK_CASH"])

    def test_a_provider_that_no_longer_exists_takes_no_money_and_credits_none(self):
        """An old settings file may still name one, and an old payment may still be waiting for it."""
        self.assertEqual(list_payment_providers(), ["clickpesa", "kiosk_manual", "mobile_money", "simulated", "test"])
        with patch.object(settings, "payments_mobile_provider", "retired"):
            self.assertEqual(mobile_payments.active_mobile_provider_id(), "simulated")
        self.assertFalse(is_external_provider("retired"))
        self.assertEqual(self.client.post("/api/webhooks/retired", content=b"{}").status_code, 404)
        with self.Session() as db:
            db.add(PaymentIntent(session_id=self.session_id, provider_id="retired", method="MOBILE_MONEY", amount=1500, currency="TZS",
                                 status="PENDING", idempotency_key="OLD1", created_at=datetime.now(timezone.utc) - timedelta(hours=3)))
            db.commit()
        self.assertEqual(asyncio.run(mobile_payments.reconcile_pending(self.Session))["checked"], 0)
        with self.Session() as db:
            asyncio.run(mobile_payments.settle_intent(db, db.scalar(select(PaymentIntent))))
        self.assertEqual(self._ledger()[:2], ([], 0.0))

    def test_bad_phone_is_a_400_and_creates_nothing(self):
        res = self._start(phone="12")
        self.assertEqual(res.status_code, 400)
        with self.Session() as db:
            self.assertEqual(db.scalars(select(PaymentIntent)).all(), [])

    def test_public_routes_are_module_gated(self):
        with self.Session() as db:
            from app.services.modules import apply_profile, is_enabled
            apply_profile(db, "LPR_ONLY")
            db.commit()
            self.assertFalse(is_enabled("payments.core", db))
        res = self._start()
        self.assertEqual(res.status_code, 404)
        hook = self.client.post("/api/webhooks/clickpesa", content=b"{}")
        self.assertEqual(hook.status_code, 404)


if __name__ == "__main__":
    unittest.main()
