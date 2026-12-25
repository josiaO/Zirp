"""The public address of the payment pages: the check from outside, the lock, and the status cards."""

from __future__ import annotations

import json

import pytest

from app.config import settings
from app.services import control_center as cc, integrations_overview, outbound, owner_alerts, public_access as pa, public_ingress
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

BASE = "https://pay.example.com"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    before = {name: getattr(settings, name) for name in cc.FIELDS}
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    monkeypatch.setattr(cc, "_install", {})
    for name, value in {"public_ingress_hosts": "", "public_base_url": "", "payments_mobile_provider": "simulated"}.items():
        monkeypatch.setattr(settings, name, value)
    pa._waiting.clear()
    yield
    for name, value in before.items():
        setattr(settings, name, value)


@pytest.fixture
def internet(monkeypatch):
    """The public address as it should be. A test changes one answer."""
    monkeypatch.setattr(outbound.socket, "getaddrinfo", lambda *_a, **_k: [(0, 0, 0, "", ("93.184.216.34", 443))])
    asked, answers = [], {}

    def request(method, url, **_options):
        path = url.removeprefix(BASE)
        asked.append(f"{method} {path.split('/reach/')[0]}")
        for start, reply in answers.items():
            if path.startswith(start):
                if isinstance(reply, Exception):
                    raise reply
                return reply
        if path.startswith(pa.REACH):
            return outbound.Reply(200, json.dumps({"answer": pa.answer_to(path.removeprefix(pa.REACH))}))
        if path == pa.CALLBACK:
            return outbound.Reply(401, '{"ok": false}')
        return outbound.Reply(404, '{"detail":"Not Found"}')

    monkeypatch.setattr(outbound, "request", request)
    return asked, answers


def test_a_good_address_passes_every_part(internet):
    asked, _ = internet
    result = pa.run_check(BASE)
    assert result["ok"] is True and [row["ok"] for row in result["rows"]] == [True, True, True]
    assert asked[0] == "GET /api/public" and f"POST {pa.CALLBACK}" in asked


@pytest.mark.parametrize("path, reply, words", [
    (pa.REACH, outbound.Reply(200, "<html>Welcome</html>"), "not with this Zirp server"),
    (pa.REACH, outbound.Reply(200, '{"answer": "made up"}'), "not with this Zirp server"),
    (pa.REACH, outbound.Reply(200, '["x"]'), "not with this Zirp server"),
    (pa.REACH, outbound.Reply(502, ""), "can't reach Zirp"),
    (pa.REACH, outbound.Reply(302, ""), "redirects"),
    (pa.REACH, outbound.Reply(403, ""), "bot protection"),
    (pa.REACH, outbound.OutboundFailed("No connection."), "tunnel or proxy is running"),
    (pa.CALLBACK, outbound.Reply(403, "blocked"), "Allow POST"),
    (pa.CALLBACK, outbound.OutboundFailed("No answer."), "callback address did not answer"),
    ("/admin/login", outbound.Reply(200, "sign in"), "staff page answers"),
    ("/openapi.json", outbound.Reply(200, "{}"), "staff page answers"),
])
def test_each_fault_is_named(internet, path, reply, words):
    internet[1][path] = reply
    result = pa.run_check(BASE)
    assert result["ok"] is False and words in result["message"]


def test_a_staff_page_that_does_not_answer_is_not_called_safe(internet):
    internet[1]["/admin/login"] = outbound.OutboundFailed("No answer.")
    assert pa.run_check(BASE)["ok"] is None


@pytest.mark.parametrize("base, words", [
    ("", "No public address"), ("http://pay.example.com", "https://"), ("https://203.0.113.9", "a name"),
    ("https://server01", "your own network"), ("https://zirp.local", "your own network"), ("https://pay.example.com/zirp", "only the name"),
])
def test_an_address_that_can_never_work_is_refused_without_asking(internet, base, words):
    result = pa.run_check(base)
    assert result["ok"] is False and words in result["message"] and internet[0] == []


def test_a_name_that_stays_inside_the_building_proves_nothing(internet, monkeypatch):
    for allowed in ("", "pay.example.com"):
        monkeypatch.setattr(settings, "alerts_lan_addresses", allowed)
        monkeypatch.setattr(outbound.socket, "getaddrinfo", lambda *_a, **_k: [(0, 0, 0, "", ("10.0.0.5", 443))])
        result = pa.run_check(BASE)
        assert result["ok"] is None and "Wi-Fi off" in result["message"] and internet[0] == []


def test_a_question_is_answered_once_and_only_if_this_server_asked(site):  # noqa: F811
    client, _headers = site
    question, answer = pa._new_question()
    assert client.get(f"{pa.REACH}{question}").json() == {"answer": answer}
    assert client.get(f"{pa.REACH}{question}").status_code == 404
    assert client.get(f"{pa.REACH}anything").status_code == 404
    assert public_ingress.is_public_path(f"{pa.REACH}{question}", "GET") and not public_ingress.is_public_path(pa.REACH + "x", "POST")


def test_an_unsigned_callback_is_refused_the_way_the_check_expects(site):  # noqa: F811
    reply = site[0].post(pa.CALLBACK, content=b"{}")
    assert reply.status_code == 401 and reply.json()["ok"] is False


def _set(client, headers, address):
    confirmed(client, headers)
    assert client.patch("/settings/site", headers=headers, json={"public_base_url": address}).status_code == 200


def test_the_result_is_kept_until_the_address_changes(site, internet):  # noqa: F811
    client, headers = site
    _set(client, headers, BASE)
    reply = client.post("/settings/public-access/check", headers=headers).json()
    assert reply["result"]["ok"] is True and reply["callback_url"] == BASE + pa.CALLBACK
    done = {step["step"]: step["done"] for step in client.get("/settings/payments", headers=headers).json()["checklist"]}
    assert done["reachable"] is True and done["public_address"] is True
    _set(client, headers, "https://other.example.com")
    assert client.get("/settings/public-access", headers=headers).json()["last_check"] is None


def test_the_lock_leaves_only_the_payment_pages_and_works_at_once(site, monkeypatch):  # noqa: F811
    client, headers = site
    told = []
    monkeypatch.setattr(owner_alerts, "tell", lambda _db, _user, what, fields=(), **_k: told.append((what, list(fields))))
    _set(client, headers, BASE)
    through = {"host": "pay.example.com", **headers}
    assert client.get("/settings/public-access", headers=through).status_code == 200              # not locked yet
    assert client.post("/settings/public-access/lock", headers=headers).json()["locked"] is True
    assert client.get("/settings/public-access", headers=through).status_code == 404
    assert client.get("/kiosk/v1/bootstrap", headers=through).status_code == 404
    assert client.post(pa.CALLBACK, headers=through, content=b"{}").status_code == 401                # reached, not signed
    assert ("protected settings changed", ["public_ingress_hosts"]) in told


def test_the_lock_never_shuts_out_the_screen_that_asks(site):  # noqa: F811
    client, headers = site
    _set(client, headers, BASE)
    reply = client.post("/settings/public-access/lock", headers={**headers, "host": "pay.example.com"})
    assert reply.status_code == 422 and "lock itself out" in reply.json()["detail"]


def test_only_people_who_manage_settings_may_look(site):  # noqa: F811
    client, _headers = site
    client.cookies.clear()
    for method, path in (("get", "/settings/integrations"), ("get", "/settings/public-access"),
                         ("post", "/settings/public-access/check"), ("post", "/settings/public-access/lock")):
        assert getattr(client, method)(path).status_code == 401, path


@pytest.mark.parametrize("provider, mode, badge", [
    ("simulated", "LIVE", "off"), ("test", "LIVE", "test"), ("clickpesa", "LIVE", "live"), ("clickpesa", "MOCK", "test"),
    ("clickpesa", "LIVE_DISABLED", "off"), ("clickpesa", "UNCONFIGURED", "off"), ("clickpesa", "", "off"),
])
def test_the_money_badge_says_live_only_when_money_can_move(monkeypatch, provider, mode, badge):
    monkeypatch.setattr(settings, "payments_mobile_provider", provider)
    assert integrations_overview.money_badge(mode)["id"] == badge


def test_the_cards_say_what_is_missing(site, monkeypatch):  # noqa: F811
    client, headers = site
    monkeypatch.setattr(settings, "alerts_resend_api_key", "")
    monkeypatch.setattr(settings, "alerts_smtp_host", "")
    cards = {card["id"]: card for card in client.get("/settings/integrations", headers=headers).json()["cards"]}
    assert list(cards) == ["payments", "access", "email", "sms", "alerts"]
    assert cards["payments"]["badge"]["id"] == "off" and cards["email"]["state"] == "off" and cards["alerts"]["state"] == "attention"
    confirmed(client, headers)
    client.put("/settings/alerts", headers=headers, json={"recipients": [{"channel": "email", "to": "a@example.com"}]})
    cards = {card["id"]: card for card in client.get("/settings/integrations", headers=headers).json()["cards"]}
    assert cards["email"]["state"] == "attention" and "email is not set up" in cards["alerts"]["text"]
