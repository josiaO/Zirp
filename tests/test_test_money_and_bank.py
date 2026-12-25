"""Test money never leaves this server; a bank payment is one control number for exactly what is owed."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api_main import app, ensure_roles
from app.config import settings
from app.db import Base, get_db
from app.infrastructure.payments import PROVIDERS
from app.infrastructure.payments import test_money
from app.mock_services.clickpesa import MockClickPesa, create_app
from app.models import ParkingSession, PaymentIntent, PaymentTransaction
from app.services import mobile_payments, payment_prompt_guard
from tests.test_payments_mock_clickpesa import API_KEY, BASE_URL, CHECKSUM_KEY, CLIENT_ID, ASGIProviderHTTP

TOKEN = "tok-bank-1"


class NoNetwork:
    async def request(self, *_a, **_kw):
        raise AssertionError("ClickPesa was asked while test money is on")


@pytest.fixture
def site():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)

    def override():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with Session() as db:
        ensure_roles(db)
        from app.services.modules import apply_profile

        apply_profile(db, "PARKING_PRO")
        db.add(ParkingSession(plate="T417BNK", status="CLOSED", currency="TZS", amount_due=1500, amount_paid=0, public_token=TOKEN,
                              entry_time=datetime.now(timezone.utc) - timedelta(hours=2)))
        db.commit()
    payment_prompt_guard.reset()
    client = TestClient(app)

    async def webhook(payload):
        res = await asyncio.to_thread(client.post, "/api/webhooks/clickpesa", json=payload)
        return f"HTTP {res.status_code}"

    mock = MockClickPesa(webhook_url="", client_id=CLIENT_ID, api_key=API_KEY, checksum_key=CHECKSUM_KEY,
                         webhook_poster=webhook, sync_webhooks=True)
    provider = PROVIDERS["clickpesa"]
    old = provider._http, provider._token
    provider._http, provider._token = ASGIProviderHTTP(create_app(mock)), ""
    values = {"payments_mobile_provider": "clickpesa", "clickpesa_client_id": CLIENT_ID, "clickpesa_api_key": API_KEY,
              "clickpesa_checksum_key": CHECKSUM_KEY, "clickpesa_base_url": BASE_URL, "clickpesa_bank_enabled": True}
    with patch.multiple(settings, **values):
        yield type("Site", (), {"client": client, "Session": Session, "mock": mock, "provider": provider})
    provider._http, provider._token = old
    app.dependency_overrides.pop(get_db, None)


def _pay(site, **body):
    return site.client.post("/api/public/payment-intents", json={"token": TOKEN, **body})


def _status(site):
    return site.client.get(f"/api/public/payment-status/{TOKEN}").json()


def _ledger(site):
    with site.Session() as db:
        return db.scalars(select(PaymentTransaction)).all()


def _owe(site, amount):
    with site.Session() as db:
        db.scalar(select(ParkingSession)).amount_due = amount
        db.commit()


def _reconcile(site):
    with site.Session() as db:
        for intent in db.scalars(select(PaymentIntent)):
            intent.created_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        db.commit()
    return asyncio.run(mobile_payments.reconcile_pending(site.Session))


# ---- test money --------------------------------------------------------------------------

@pytest.mark.parametrize("body, method", [({"phone": "0712345678"}, "MOBILE_MONEY"), ({"method": "BANK"}, "BANK")])
def test_test_money_pays_without_asking_clickpesa(site, monkeypatch, body, method):
    monkeypatch.setattr(settings, "payments_mobile_provider", "test")
    site.provider._http = NoNetwork()
    before = _status(site)
    assert before["payment_mode"] == "MOCK" and before["online_payment_available"] and "BANK" in before["pay_methods"]
    started = _pay(site, **body).json()
    assert started["ok"] and started["intent"]["status"] == "PENDING" and started["intent"]["provider_id"] == "test"
    assert bool(started["intent"]["control_number"]) is (method == "BANK")
    _reconcile(site)
    assert not _ledger(site)                                    # not before its time
    monkeypatch.setattr(test_money, "PHONE_SECONDS", -1)
    monkeypatch.setattr(test_money, "BANK_SECONDS", -1)
    _reconcile(site)
    [row] = _ledger(site)
    assert (row.method, float(row.amount), row.provider_id, row.is_test) == (method, 1500.0, "test", True)
    assert _status(site)["paid"]


def test_switching_test_money_off_stops_what_was_open(site, monkeypatch):
    monkeypatch.setattr(settings, "payments_mobile_provider", "test")
    monkeypatch.setattr(test_money, "PHONE_SECONDS", -1)
    _pay(site, phone="0712345678")
    monkeypatch.setattr(settings, "payments_mobile_provider", "clickpesa")
    _reconcile(site)
    assert not _ledger(site) and _status(site)["intent"]["status"] == "FAILED"


@pytest.mark.parametrize("active, asked", [("clickpesa", "test"), ("test", "clickpesa"), ("simulated", "test")])
def test_a_driver_cannot_choose_the_provider(site, monkeypatch, active, asked):
    monkeypatch.setattr(settings, "payments_mobile_provider", active)
    assert _pay(site, phone="0712345678", provider=asked).status_code == 409
    with site.Session() as db:
        assert db.scalar(select(PaymentIntent)) is None


def test_nobody_can_confirm_test_money_from_outside(site, monkeypatch):
    monkeypatch.setattr(settings, "payments_mobile_provider", "test")
    reference = _pay(site, phone="0712345678").json()["intent"]["reference"]
    answer = site.client.post("/api/webhooks/test", content=json.dumps({"event": "PAYMENT RECEIVED", "data": {"orderReference": reference}}))
    assert answer.status_code == 401 and not _ledger(site)


# ---- bank --------------------------------------------------------------------------------

def _bank(site):
    return _pay(site, method="BANK").json()["intent"]


def test_a_bank_payment_is_credited_once(site):
    intent = _bank(site)
    number = intent["control_number"]
    assert number.isdigit() and len(number) == 12 and intent["method"] == "BANK"
    assert _bank(site)["control_number"] == number and len(site.mock.payments) == 1         # asked twice, one number
    assert _status(site)["intent"]["control_number"] == number
    asyncio.run(site.mock.resolve(number, "approve"))
    _reconcile(site)
    [row] = _ledger(site)
    assert (row.method, float(row.amount), row.provider_id) == ("BANK", 1500.0, "clickpesa") and _status(site)["paid"]


def test_a_payment_reported_under_another_number_is_found(site):
    site.mock.sync_webhooks = True
    intent = _bank(site)
    with site.Session() as db:                                  # ClickPesa gave a number that is not our reference
        row = db.scalar(select(PaymentIntent))
        row.idempotency_key, row.extra = "111122223333", {**row.extra, "tx_ref": intent["control_number"]}
        db.commit()
    asyncio.run(site.mock.resolve(intent["control_number"], "approve"))
    assert len(_ledger(site)) == 1


def test_a_new_amount_closes_the_old_number(site):
    first = _bank(site)["control_number"]
    _owe(site, 2500)
    second = _bank(site)
    assert second["control_number"] != first and second["amount"] == 2500 and site.mock.closed_bills == {first}


def test_paying_by_phone_closes_the_number(site):
    number = _bank(site)["control_number"]
    assert _pay(site, phone="0712345678").json()["intent"]["method"] == "MOBILE_MONEY"
    assert site.mock.closed_bills == {number}


def test_no_number_while_a_phone_is_being_asked(site):
    assert _pay(site, phone="0712345678").json()["ok"]
    assert _pay(site, method="BANK").status_code == 429


def test_an_unpaid_number_is_closed(site):
    number = _bank(site)["control_number"]
    with site.Session() as db:
        db.scalar(select(PaymentIntent)).created_at = datetime.now(timezone.utc) - timedelta(minutes=45)
        db.commit()
    asyncio.run(mobile_payments.reconcile_pending(site.Session))
    assert _status(site)["intent"]["status"] == "EXPIRED" and site.mock.closed_bills == {number}


def test_cash_at_the_kiosk_closes_the_number(site):
    number = _bank(site)["control_number"]
    with site.Session() as db:
        db.scalar(select(ParkingSession)).amount_paid = 1500
        db.commit()
    _reconcile(site)
    assert site.mock.closed_bills == {number} and not _ledger(site)


def test_too_little_money_is_not_credited(site):
    site.mock.faults.underpay_by = 500
    asyncio.run(site.mock.resolve(_bank(site)["control_number"], "approve"))
    assert not _ledger(site) and _status(site)["intent"]["status"] == "MISMATCH"


def test_bank_is_offered_only_when_switched_on(site, monkeypatch):
    monkeypatch.setattr(settings, "clickpesa_bank_enabled", False)
    assert "BANK" not in _status(site)["pay_methods"] and _pay(site, method="BANK").status_code == 400


def test_a_refused_number_says_so(site):
    site.mock.faults.provider_down = True
    answer = _pay(site, method="BANK")
    assert answer.status_code == 503 and not answer.json()["ok"] and API_KEY not in answer.text


# ---- what the driver sees ------------------------------------------------------------------

@pytest.mark.parametrize("lang, words", [("en", "Never give anyone your PIN or password"), ("sw", "Usimpe mtu yeyote PIN au nenosiri lako")])
def test_the_page_warns_about_pin_and_offers_the_bank(site, monkeypatch, lang, words):
    page = site.client.get(f"/p/{TOKEN}?lang={lang}").text
    assert f'class="pin-warning" role="note">{words}' in page.replace(' data-i18n="pin_warning"', "")
    assert 'value="BANK"><span' in page and 'class="pin-warning test-banner"' in page            # the test server is not real money either
    monkeypatch.setattr(settings, "clickpesa_bank_enabled", False)
    assert 'value="BANK"><span' not in site.client.get(f"/p/{TOKEN}").text


def test_no_test_banner_with_real_money(site, monkeypatch):
    monkeypatch.setattr(settings, "clickpesa_base_url", "https://api.clickpesa.com/third-parties")
    assert 'class="pin-warning test-banner"' not in site.client.get(f"/p/{TOKEN}").text


def test_test_money_confirms_itself(site, monkeypatch):
    """Without waiting for the reconciliation round."""
    import app.db as database

    monkeypatch.setattr(settings, "payments_mobile_provider", "test")
    monkeypatch.setattr(test_money, "PHONE_SECONDS", -1)
    monkeypatch.setattr(database, "_session_factory", site.Session)

    async def go():
        with site.Session() as db:
            await mobile_payments.start_mobile_payment(db, db.scalar(select(ParkingSession)), phone="0712345678")
        await asyncio.gather(*mobile_payments._test_tasks)

    asyncio.run(go())
    assert [row.is_test for row in _ledger(site)] == [True]
