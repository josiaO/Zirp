"""Settings that used to change nothing, and settings that used to change something else."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace

import pytest

from app.config import settings
from app.domain.modules import ALL_MODULE_IDS
from app.models import SiteSetting, VehicleCapture
from app.services import ai_review, control_center as cc, runtime_settings
from app.services.settings_help import HELP
from app.services.site_policy import format_when
from app.services.simulation import parking_settings
from tests.test_control_center import clean_process, field  # noqa: F401  (fixture)
from tests.test_runtime_settings import site  # noqa: F401  (fixture)


def db_session():
    import app.db

    return app.db.SessionLocal()


# ------------------------------------------------------------ the registry --
def test_every_setting_has_help_that_says_more_than_its_name():
    assert set(HELP) == set(cc.FIELDS)
    for name, text in HELP.items():
        assert len(text) >= 25 and text.strip().casefold() != cc.FIELDS[name].label.casefold(), name


def test_a_setting_that_belongs_to_a_choice_names_a_real_choice(site):  # noqa: F811
    client, headers = site
    fields = client.get("/settings/control", headers=headers).json()["fields"]
    for row in fields:
        assert row["more"], row["name"]
        if row["when"]:
            name, value = row["when"]
            assert value in [choice["value"] for choice in field({"fields": fields}, name)["choices"]], row["name"]


def test_the_screen_shows_which_way_e_mail_is_really_sent(site, monkeypatch):  # noqa: F811
    client, headers = site
    monkeypatch.setattr(settings, "alerts_email_provider", "")
    assert field(client.get("/settings/control", headers=headers).json(), "alerts_email_provider")["value"] == "resend"
    monkeypatch.setattr(settings, "alerts_smtp_host", "mail.example.com")
    assert field(client.get("/settings/control", headers=headers).json(), "alerts_email_provider")["value"] == "smtp"


def test_switching_the_certificate_check_off_must_be_confirmed(site):  # noqa: F811
    client, headers = site
    change = {"changes": {"alerts_smtp_verify_certificate": False}}
    assert client.patch("/settings/control", headers=headers, json=change).status_code == 409
    assert client.patch("/settings/control", headers=headers, json={**change, "confirmed": True}).status_code == 200
    assert settings.alerts_smtp_verify_certificate is False


def test_zero_is_a_value(monkeypatch):
    from app.services import preview

    monkeypatch.setattr(settings, "snapshot_cache_seconds", 0)
    source = __import__("inspect").getsource(preview)
    assert "snapshot_cache_seconds or" not in source and "snapshot_cache_seconds\", 1.0) or" not in source


# -------------------------------------------------------------------- site --
def test_dates_times_contact_and_decimals_reach_the_driver(site, monkeypatch):  # noqa: F811
    client, headers = site
    saved = client.patch("/settings/site", headers=headers, json={
        "timezone": "Africa/Dar_es_Salaam", "currency": "USD", "currency_precision": 2, "date_format": "DD/MM/YYYY",
        "time_format": "hh:mm a", "support_contacts": "+255 700 000 000"})
    assert saved.status_code == 200, saved.text
    from app.models import ParkingSession
    from app.services.session_presentation import session_presentation

    with db_session() as db:
        row = ParkingSession(plate="T123ABC", status="ACTIVE", lane_direction="ENTRY", public_token="tok123",
                             entry_time=datetime(2026, 10, 31, 18, 5, tzinfo=timezone.utc))
        db.add(row); db.commit()
        body = session_presentation(db, row)
        assert body["entry_time_label"] == "31/10/2026 09:05 PM" and body["support_contact"] == "+255 700 000 000"
    monkeypatch.setattr("app.services.modules.enabled_set", lambda *_a, **_k: set(ALL_MODULE_IDS))
    page = client.get("/p/tok123").text
    assert "31/10/2026 09:05 PM" in page and "+255 700 000 000" in page


def test_an_unknown_format_is_refused_and_an_old_one_that_never_worked_is_ignored(site):  # noqa: F811
    client, headers = site
    assert client.patch("/settings/site", headers=headers, json={"date_format": "QQQ"}).status_code == 422
    when = datetime(2026, 10, 31, 18, 5, tzinfo=timezone.utc)
    assert format_when(when, {"timezone": "UTC"}) == "31 Oct 2026 18:05"
    with db_session() as db:
        db.merge(SiteSetting(key="site", value={"timezone": "UTC", "date_format": "MM/DD/YYYY"})); db.commit()
        from app.services.site_policy import site_policy

        assert format_when(when, site_policy(db)) == "31 Oct 2026 18:05"


def test_the_site_currency_is_the_tariff_currency_too(site):  # noqa: F811
    client, headers = site
    client.patch("/settings/site", headers=headers, json={"currency": "KES"})
    body = client.get("/fees/tariff", headers=headers).json()
    assert (body.get("editor") or {}).get("currency") == "KES"
    assert client.get("/settings/site", headers=headers).json()["tariff_currency"] == "KES"
    client.patch("/settings/site", headers=headers, json={"currency": "TZS"})
    assert client.get("/fees/tariff", headers=headers).json()["editor"]["currency"] == "TZS"
    client.patch("/settings/site", headers=headers, json={"currency": "KES"})
    # Saving prices leaves the currency alone.
    assert client.patch("/fees/tariff", headers=headers, json={"day_block_fee": 50}).status_code == 200
    assert client.get("/fees/tariff", headers=headers).json()["editor"]["currency"] == "KES"


# ----------------------------------------------------------- parking rules --
def test_an_installed_site_says_which_rules_are_fixed(site, monkeypatch):  # noqa: F811
    client, headers = site
    assert client.get("/settings/parking", headers=headers).json()["fixed"] == []
    monkeypatch.setattr(settings, "deployment_profile", "PRODUCTION")
    body = client.get("/settings/parking", headers=headers).json()
    assert sorted(body["fixed"]) == ["exit_requires_payment", "receipt_policy"]
    assert body["exit_requires_payment"] is True and body["receipt_policy"] == "REQUIRE_TAKEN_BEFORE_OPEN"


def test_a_network_printer_stays_chosen_and_a_test_saves_nothing(site):  # noqa: F811
    client, headers = site
    client.patch("/settings/parking", headers=headers, json={"printer_adapter": "escpos", "printer_name": ""})
    client.patch("/settings/parking", headers=headers, json={"kiosk_cash_enabled": False})
    body = client.get("/settings/parking", headers=headers).json()
    assert body["printer_adapter"] == "escpos" and body["kiosk_cash_enabled"] is False
    tried = client.post("/printers/test", headers=headers, json={"printer_adapter": "simulated", "printer_name": ""})
    assert tried.status_code == 200
    assert client.get("/settings/parking", headers=headers).json()["printer_adapter"] == "escpos"


def test_display_text_with_an_unknown_word_is_refused(site):  # noqa: F811
    client, headers = site
    assert client.patch("/settings/parking", headers=headers, json={"pay_prompt": "PAY {price}"}).status_code == 422
    assert client.patch("/settings/parking", headers=headers, json={"pay_prompt": "PAY {amount} {currency}"}).status_code == 200


def test_the_exit_display_shows_what_is_left_to_pay_but_never_in_shadow_mode(site, monkeypatch):  # noqa: F811
    from app.application.exit_lane import ExitLaneController
    from app.services import led_udp

    shown = []

    async def send(ip, text, **_):
        shown.append((ip, text))

    monkeypatch.setattr(led_udp, "send_led_text", send)
    car, cameras = SimpleNamespace(currency="TZS"), [SimpleNamespace(display_ip="192.0.2.7"), SimpleNamespace(display_ip="")]

    async def show():
        with db_session() as db:
            db.merge(SiteSetting(key="parking", value={**parking_settings(db), "pay_prompt": "PAY {amount} {currency}"})); db.commit()
            db.info.clear()
            ExitLaneController._show_amount(db, car, cameras, {"due": 3000, "paid": 1000})
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    monkeypatch.setattr(settings, "gate_physical_control_enabled", False)
    asyncio.run(show())
    assert shown == []
    monkeypatch.setattr(settings, "gate_physical_control_enabled", True)
    asyncio.run(show())
    assert shown == [("192.0.2.7", "PAY 2000 TZS")]


# --------------------------------------------------------------- developer --
def test_detailed_logging_is_applied_by_every_service_on_its_own(site):  # noqa: F811
    client, headers = site
    log = logging.getLogger("smartpark")
    before = log.level
    try:
        client.patch("/developer/settings", headers=headers, json={"developer_mode": True, "logging_enabled": True})
        assert log.level == logging.DEBUG
        log.setLevel(logging.INFO)                       # as after a restart, or in another service
        runtime_settings._read_stored_from_db()
        assert log.level == logging.DEBUG
        client.patch("/developer/settings", headers=headers, json={"logging_enabled": False})
        assert log.level != logging.DEBUG
    finally:
        log.setLevel(before)


# ---------------------------------------------------------------------- AI --
def test_the_ai_test_says_what_is_missing(site, monkeypatch):  # noqa: F811
    client, headers = site
    monkeypatch.setattr(settings, "gemini_api_key", "")
    answer = client.post("/settings/control/test", headers=headers, json={"group": "ai", "to": ""}).json()
    assert answer["ok"] is False and "no Gemini API key" in answer["error"]


def _review(plate="T123ABC", verdict="supporting", error=""):
    from app.domain.ai_review import VehicleReview

    return VehicleReview(readable=not error, plate_candidate=plate, verdict=verdict, error=error, latency_ms=900, model="m")


def _provider(monkeypatch, review):
    asked = []

    class Provider:
        provider_id = "fake"

        def health(self):
            return {"configured": True}

        async def review_vehicle_event(self, request):
            asked.append(request)
            return review

    monkeypatch.setattr("app.infrastructure.ai.provider_for", lambda *_: Provider())
    monkeypatch.setattr(settings, "gemini_api_key", "example")
    ai_review.reset()
    return asked


def test_the_ai_test_sends_a_drawn_plate_and_says_what_is_still_off(site, monkeypatch):  # noqa: F811
    client, headers = site
    asked = _provider(monkeypatch, _review())
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "ai_data_treatment_accepted", False)
    answer = client.post("/settings/control/test", headers=headers, json={"group": "ai", "to": ""}).json()
    assert answer["ok"] and "0.9 s" in answer["message"] and "real photos" in answer["message"]
    assert asked[0].synthetic and asked[0].crop_jpeg.startswith(b"\xff\xd8")
    _provider(monkeypatch, _review(error="model not offered"))
    assert client.post("/settings/control/test", headers=headers, json={"group": "ai", "to": ""}).json()["error"] == "model not offered"


def test_the_site_server_asks_about_cars_another_pc_read(site, monkeypatch, tmp_path):  # noqa: F811
    asked = _provider(monkeypatch, _review("T999XYZ", "conflicting"))
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "ai_data_treatment_accepted", True)
    monkeypatch.setattr(ai_review, "_read_media", lambda rel: b"jpeg" if rel == "here.jpg" else b"")
    moment = datetime.now(timezone.utc) - timedelta(minutes=2)
    with db_session() as db:
        for number, (confidence, crop) in enumerate(((0.4, "here.jpg"), (0.99, "here.jpg"), (0.4, "not-yet.jpg")), 1):
            db.add(VehicleCapture(id=number, camera_id=1, plate=f"T{number}23ABC", confidence=confidence, crop_path=crop,
                                  source="fastalpr", lane_direction="ENTRY", created_at=moment))
        db.commit()
    assert asyncio.run(ai_review.review_missed_once()) == 1
    assert [request.capture_id for request in asked] == [1]
    with db_session() as db:
        assert db.get(VehicleCapture, 1).ai_review["plate_candidate"] == "T999XYZ"
        assert db.get(VehicleCapture, 1).plate == "T123ABC"          # the plate itself never changes
    assert asyncio.run(ai_review.review_missed_once()) == 0


def test_at_the_same_time_applies_without_a_restart(monkeypatch):
    async def sizes():
        monkeypatch.setattr(settings, "ai_max_concurrency", 1)
        first = ai_review._sem()
        monkeypatch.setattr(settings, "ai_max_concurrency", 3)
        return first._value, ai_review._sem()._value

    assert asyncio.run(sizes()) == (1, 3)
