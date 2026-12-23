"""Settings -> Integrations / Advanced: every setting has one home and can be changed on screen."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.config import Settings, settings
from app.desktop.control_center import decimals_for, provider_test_text
from app.models import AuditLog, SiteSetting
from app.services import alerts, control_center as cc, email_sender, integration_secrets
from tests.test_runtime_settings import site  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def clean_process(monkeypatch, tmp_path):
    """Settings and zirp.env as they were, whatever a test saves."""
    before = {name: getattr(settings, name) for name in cc.FIELDS}
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    monkeypatch.setattr(cc, "_install", {})
    yield tmp_path / "zirp.env"
    for name, value in before.items():
        setattr(settings, name, value)


def field(view, name):
    return next(row for row in view["fields"] if row["name"] == name)


def test_every_setting_has_exactly_one_home():
    homes = [set(cc.FIELDS), set(cc.ELSEWHERE), set(cc.LOCKED), set(cc.RETIRED)]
    names = set(Settings.model_fields)
    assert set().union(*homes) == names, "give a new setting a home in app/services/control_center.py"
    assert sum(len(home) for home in homes) == len(names), "a setting has two homes"
    assert {f.group for f in cc.FIELDS.values()} == {g.id for g in cc.GROUPS}


def test_every_default_is_accepted_by_its_own_rules():
    for name in cc.FIELDS:
        default = cc.default_of(name)
        if default is not None:
            assert cc.clean(name, default) == default, name


def test_only_people_who_manage_settings_may_look(site):  # noqa: F811
    client, _headers = site
    client.cookies.clear()
    assert client.get("/settings/control").status_code in (401, 403)
    assert client.patch("/settings/control", json={"changes": {}}).status_code in (401, 403)


def test_a_live_value_applies_at_once_and_goes_back_to_default(site):  # noqa: F811
    client, headers = site
    saved = client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_host": "mail.example.com"}})
    assert saved.status_code == 200 and saved.json()["saved"] == ["alerts_smtp_host"]
    assert settings.alerts_smtp_host == "mail.example.com"
    assert field(saved.json(), "alerts_smtp_host")["source"] == "screen"
    back = client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_host": None}}).json()
    assert settings.alerts_smtp_host == "" and not field(back, "alerts_smtp_host")["changed"]


def test_a_restart_value_waits_and_is_used_at_the_next_start(site):  # noqa: F811
    client, headers = site
    now = settings.detect_fps
    view = client.patch("/settings/control", headers=headers, json={"changes": {"detect_fps": 9}}).json()
    assert settings.detect_fps == now and field(view, "detect_fps")["waiting"]
    import app.db
    with app.db.SessionLocal() as db:
        cc.apply(db, starting=True)
    assert settings.detect_fps == 9


def test_secrets_are_never_shown_or_written_to_the_audit(site, clean_process):  # noqa: F811
    client, headers = site
    reply = client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_password": "hush-hush"}})
    row = field(reply.json(), "alerts_smtp_password")
    assert "hush-hush" not in reply.text and row["value"] is None and row["set"] is True
    assert settings.alerts_smtp_password == "hush-hush" and integration_secrets.read("alerts_smtp_password") == "hush-hush"
    assert not clean_process.exists() or "hush-hush" not in clean_process.read_text()
    import app.db
    with app.db.SessionLocal() as db:
        details = " ".join(entry.detail for entry in db.query(AuditLog))
        assert "alerts_smtp_password" in details and "hush-hush" not in details
        assert db.get(SiteSetting, cc.KEY) is None                      # not in the database either
    client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_password": ""}})
    assert settings.alerts_smtp_password == "hush-hush"                  # empty keeps it
    client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_password": None}})
    assert settings.alerts_smtp_password == "" and "hush-hush" not in clean_process.read_text()


def test_barriers_and_photo_deletion_ask_first(site):  # noqa: F811
    client, headers = site
    changes = {"gate_physical_control_enabled": not settings.gate_physical_control_enabled, "media_retention_days": 2}
    refused = client.patch("/settings/control", headers=headers, json={"changes": changes})
    assert refused.status_code == 409 and "barriers" in refused.json()["detail"]
    import app.db
    with app.db.SessionLocal() as db:
        assert db.get(SiteSetting, cc.KEY) is None
    assert client.patch("/settings/control", headers=headers, json={"changes": changes, "confirmed": True}).status_code == 200


@pytest.mark.parametrize("changes", [
    {"alerts_smtp_port": 70000}, {"detect_fps": "many"}, {"alerts_smtp_port": 2.5}, {"db_sslmode": "maybe"},
    {"gemini_base_url": "file:///etc"}, {"alerts_sms_custom_body": "not json"}, {"alerts_smtp_host": "a\nb"},
    {"database_url": "sqlite://"}, {"clickpesa_api_key": "x"}, {"flutterwave_secret_key": "x"}, {"nonsense": 1},
    {"recognition_medium_confidence": 0.99, "recognition_high_confidence": 0.5},
    {"alerts_smtp_host": "ok.example.com", "alerts_smtp_port": 0},
])
def test_bad_changes_are_refused_whole(site, changes):  # noqa: F811
    client, headers = site
    host = settings.alerts_smtp_host
    reply = client.patch("/settings/control", headers=headers, json={"changes": changes})
    assert reply.status_code == 422, reply.text
    assert settings.alerts_smtp_host == host


def test_a_broken_saved_value_never_stops_a_service(site, monkeypatch):  # noqa: F811
    import app.db

    now = settings.detect_fps
    with app.db.SessionLocal() as db:
        db.add(SiteSetting(key=cc.KEY, value={"detect_fps": "rubbish", "gone_setting": 1, "log_max_bytes": 5, "live_mjpeg_fps": 7}))
        db.commit()
        cc.apply(db, starting=True)
        assert settings.detect_fps == now and settings.live_mjpeg_fps == 7
        settings.live_mjpeg_fps = 3
        monkeypatch.setenv(cc.IGNORE_ENV, "1")
        assert cc.apply(db, starting=True) == [] and settings.live_mjpeg_fps == 3


def test_custom_sms_fills_the_message_without_changing_its_shape():
    text = 'Gate "1"\nopened {to} \\'
    body = alerts.custom_sms_body('{"r": [{"to": "{to}"}], "text": "{message}", "from": "{sender}"}', "+255700000000", text, "Zirp")
    assert body == {"r": [{"to": "+255700000000"}], "text": text, "from": "Zirp"}


def test_custom_sms_is_sent_and_a_refusal_is_reported(monkeypatch):
    from app.services import outbound

    sent = {}
    monkeypatch.setattr(settings, "alerts_sms_provider", "custom")
    monkeypatch.setattr(settings, "alerts_sms_custom_url", "https://sms.example.com/send")
    monkeypatch.setattr(settings, "alerts_sms_custom_token", "Bearer abc")
    monkeypatch.setattr(outbound, "post", lambda url, **kw: sent.update(url=url, **kw) or SimpleNamespace(status_code=sent["code"], text="no credit"))
    sent["code"] = 202
    assert alerts.send_test("sms", "+255700000000")["ok"]
    assert sent["headers"]["Authorization"] == "Bearer abc" and json.dumps(sent["json"])
    sent["code"] = 402
    result = alerts.send_test("sms", "+255700000000")
    assert not result["ok"] and provider_test_text(result).startswith("✗") and "402" in provider_test_text(result)


def test_numbers_keep_their_decimals_on_screen():
    assert decimals_for({"value": 0.125, "default": 0.5}) == 3


def test_every_cyber_highlight_stays_readable():
    from app.desktop.cyber import ACCENTS
    from app.desktop.theme import PALETTES
    from tests.test_desktop_presentation import luminance

    def contrast(a, b):
        light, dark = sorted((luminance(a), luminance(b)), reverse=True)
        return (light + 0.05) / (dark + 0.05)

    colors = PALETTES["Cyber"]
    for name, value in ACCENTS.items():
        accent = value if isinstance(value, str) else value[0]
        assert contrast(colors.selected_text, accent) >= 4.5, name
        assert contrast(accent, colors.surface) >= 3, name


def test_browser_console_scripts_do_not_name_later_functions_while_loading():
    """One such line stopped the sidebar button and the setup wizard buttons."""
    import re
    from pathlib import Path

    assets = Path(__file__).resolve().parent.parent / "app" / "web" / "assets"
    page = (assets.parent / "index.html").read_text(encoding="utf-8")
    scripts = [(assets / name).read_text(encoding="utf-8") for name in re.findall(r'<script src="/assets/([^"]+)"', page)]
    defined = [set(re.findall(r"^(?:async )?function (\w+)", text, re.M)) for text in scripts]
    for index, text in enumerate(scripts):
        later = set().union(*defined[index + 1:]) - set().union(*defined[:index + 1])
        handlers = set(re.findall(r'^(?:if .*?\) )?[\w.()"\'-]+\.addEventListener\("\w+", (\w+)\)', text, re.M))
        assert not handlers & later


# ---- e-mail: ready-made mail servers and the security choice

def _smtp(**values):
    return {"alerts_email_provider": "smtp", "alerts_smtp_host": "mail.example.com", **values}


def test_every_mail_preset_saves_as_it_is(site):  # noqa: F811
    client, headers = site
    group = next(g for g in client.get("/settings/control", headers=headers).json()["groups"] if g["id"] == "email")
    assert [p["values"]["alerts_smtp_host"] for p in group["presets"]] == [
        "smtp.gmail.com", "smtp.office365.com", "smtp.zoho.com", "smtppro.zoho.com"]
    for preset in group["presets"]:
        assert preset["note"]
        reply = client.patch("/settings/control", headers=headers, json={"changes": preset["values"]})
        assert reply.status_code == 200, reply.text
        assert (settings.alerts_smtp_port, email_sender.security()) in {(587, "starttls"), (465, "ssl")}


def test_a_new_port_keeps_the_security_that_was_shown(site, monkeypatch):  # noqa: F811
    client, headers = site
    monkeypatch.setattr(settings, "alerts_smtp_port", 465)
    assert client.patch("/settings/control", headers=headers, json={"changes": {"alerts_smtp_port": 2465}}).status_code == 200
    assert email_sender.security() == "ssl"


@pytest.mark.parametrize("port, switch, shown", [(465, True, "ssl"), (587, True, "starttls"), (25, False, "none")])
def test_a_mail_server_set_up_before_the_choice_keeps_its_security(site, monkeypatch, port, switch, shown):  # noqa: F811
    client, headers = site
    monkeypatch.setattr(settings, "alerts_smtp_port", port)
    monkeypatch.setattr(settings, "alerts_smtp_starttls", switch)
    view = client.get("/settings/control", headers=headers).json()
    row = field(view, "alerts_smtp_security")
    assert row["value"] == shown and not row["changed"]
    assert "alerts_smtp_starttls" not in [f["name"] for f in view["fields"]]


@pytest.mark.parametrize("port, security, words", [(465, "starttls", "Port 465 is for SSL"), (587, "ssl", "Port 587 is for STARTTLS")])
def test_a_port_and_security_that_never_work_together_are_refused(site, port, security, words):  # noqa: F811
    client, headers = site
    reply = client.patch("/settings/control", headers=headers,
                         json={"changes": _smtp(alerts_smtp_port=port, alerts_smtp_security=security)})
    assert reply.status_code == 422 and words in reply.json()["detail"]


def test_no_encryption_has_to_be_confirmed(site):  # noqa: F811
    client, headers = site
    changes = _smtp(alerts_smtp_port=25, alerts_smtp_security="none")
    asked = client.patch("/settings/control", headers=headers, json={"changes": changes})
    assert asked.status_code == 409 and "read the mail password" in asked.json()["detail"]
    assert client.patch("/settings/control", headers=headers, json={"changes": changes, "confirmed": True}).status_code == 200
