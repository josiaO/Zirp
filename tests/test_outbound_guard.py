"""Addresses typed on a settings screen can't reach this server or its devices."""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.config import settings
from app.services import alerts, control_center as cc, integration_secrets, outbound
from app.api.payment_settings import save_payment_settings


@pytest.fixture(autouse=True)
def restore(monkeypatch):
    names = {*cc.FIELDS, "clickpesa_api_key", "clickpesa_base_url"}
    before = {name: getattr(settings, name) for name in names}
    settings.alerts_lan_addresses = ""
    yield
    for name, value in before.items():
        setattr(settings, name, value)


def names(monkeypatch, **table):
    """A DNS that knows only these names; numbers resolve to themselves."""
    real = socket.getaddrinfo

    def lookup(host, port, *args, **kwargs):
        host = host.decode() if isinstance(host, bytes) else host
        if host in table:
            answer = table[host]
            answer = answer.pop(0) if isinstance(answer, list) and isinstance(answer[0], tuple) else answer
            return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in answer]
        return real(host, port, *args, **{**kwargs, "flags": socket.AI_NUMERICHOST})

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:9/hook", "http://127.9.9.9/", "http://[::1]/", "http://0.0.0.0/", "http://169.254.169.254/latest",
    "http://[fe80::1]/", "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/", "http://224.0.0.1/", "http://255.255.255.255/",
])
def test_this_computer_and_special_addresses_are_refused_even_when_listed(url):
    settings.alerts_lan_addresses = "127.0.0.1,::1,0.0.0.0,169.254.169.254"
    with pytest.raises(outbound.OutboundRefused):
        outbound.check(url)


@pytest.mark.parametrize("host", ["10.1.2.3", "172.16.0.9", "192.0.2.7", "100.64.0.1", "fd00::5"])
def test_a_device_on_the_network_needs_to_be_listed(host):
    url = f"http://{f'[{host}]' if ':' in host else host}:8080/hook"
    with pytest.raises(outbound.OutboundRefused, match="Devices on this network"):
        outbound.check(url)
    settings.alerts_lan_addresses = f"printer.lan, {host}"
    assert outbound.check(url) == [host]


def test_one_bad_address_behind_a_name_is_enough(monkeypatch):
    names(monkeypatch, **{"hooks.example.com": ("93.184.216.34", "127.0.0.1"), "good.example.com": ("93.184.216.34",)})
    assert outbound.check("https://good.example.com/x") == ["93.184.216.34"]
    with pytest.raises(outbound.OutboundRefused):
        outbound.check("https://hooks.example.com/x")


def test_saving_works_without_internet_but_not_with_a_bad_address(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror("no dns")))
    outbound.check_when_saving("https://hooks.example.com/zirp")
    with pytest.raises(outbound.NameNotFound):
        outbound.check("https://hooks.example.com/zirp")


class Server:
    def __init__(self, handle):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                server.seen.append((self.path, self.headers.get("Host")))
                handle(self)

            def log_message(self, *args):
                pass

        self.seen = []
        server = self
        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture()
def serve(monkeypatch):
    """A real local server, with the 'never this computer' rule lifted for the test."""
    started = []

    def start(handle):
        started.append(Server(handle))
        return started[-1]

    monkeypatch.setattr(outbound, "reach", lambda address: "public")
    yield start
    for server in started:
        server.http.shutdown()
        server.http.server_close()


def answer(code, body=b"ok", **headers):
    def handle(request):
        request.send_response(code)
        for name, value in headers.items():
            request.send_header(name, value)
        request.end_headers()
        try:
            request.wfile.write(body)
        except OSError:
            pass
    return handle


def test_the_connection_goes_to_the_checked_address(serve, monkeypatch):
    """The second DNS answer (rebinding) is never asked for."""
    server = serve(answer(200))
    names(monkeypatch, **{"hooks.example.com": [("127.0.0.1",), ("203.0.113.1",)]})
    assert outbound.post(f"http://hooks.example.com:{server.port}/a?b=1", json={"x": 1}).status_code == 200
    assert server.seen == [("/a?b=1", f"hooks.example.com:{server.port}")]


def test_redirects_are_reported_not_followed(serve):
    inner = serve(answer(200))
    outer = serve(answer(302, Location=f"http://127.0.0.1:{inner.port}/inner"))
    with pytest.raises(alerts.AlertSendError, match="redirects"):
        alerts.send_webhook(f"http://127.0.0.1:{outer.port}/", {"type": "zirp.test"})
    assert inner.seen == []


def test_a_huge_answer_is_cut_off(serve):
    server = serve(answer(200, b"x" * (outbound.MAX_REPLY_BYTES * 4)))
    assert len(outbound.post(f"http://127.0.0.1:{server.port}/", content=b"").text) == outbound.MAX_REPLY_BYTES


def test_a_drip_feeding_server_cannot_hold_up_other_alerts(serve):
    def drip(request):
        request.send_response(200)
        request.end_headers()
        for _ in range(20):
            try:
                request.wfile.write(b".")
                request.wfile.flush()
            except OSError:
                return
            time.sleep(0.1)

    server = serve(drip)
    started = time.monotonic()
    with pytest.raises(outbound.OutboundFailed):
        outbound.post(f"http://127.0.0.1:{server.port}/", content=b"", timeout=0.3)
    assert time.monotonic() - started < 1.5


def test_a_webhook_to_this_server_is_refused_when_testing():
    result = alerts.send_test("webhook", "http://127.0.0.1:9/hook")
    assert result["ok"] is False and "never sends there" in result["error"]


# ------------------------------------------------ keys follow their address --
def test_clickpesa_address_is_https_on_clickpesa_or_a_test_server(tmp_path):
    env = tmp_path / "zirp.env"
    settings.clickpesa_api_key = ""
    for bad in ("https://clickpesa.com.evil.example/x", "https://evilclickpesa.com", "http://api.clickpesa.com", "https://93.184.216.34"):
        with pytest.raises(ValueError):
            save_payment_settings({"clickpesa_base_url": bad}, env_path=env)
    save_payment_settings({"clickpesa_base_url": "https://api.clickpesa.com/third-parties"}, env_path=env)
    save_payment_settings({"clickpesa_base_url": "http://127.0.0.1:9100/third-parties"}, env_path=env)


def test_a_bad_clickpesa_address_in_the_file_never_gets_the_key(monkeypatch):
    import asyncio

    from app.infrastructure.payments.clickpesa import ClickPesaPaymentProvider

    class Http:
        async def request(self, *args, **kwargs):
            raise AssertionError("the key was sent")

    settings.clickpesa_base_url = "https://collector.example.com"
    settings.clickpesa_api_key = "live"
    with pytest.raises(Exception, match="clickpesa.com"):
        asyncio.run(ClickPesaPaymentProvider(Http())._bearer())


def test_a_new_clickpesa_address_needs_the_key_again(tmp_path):
    env = tmp_path / "zirp.env"
    settings.clickpesa_base_url = "https://api.clickpesa.com/third-parties"
    settings.clickpesa_api_key = "live-key"
    with pytest.raises(ValueError, match="API key again"):
        save_payment_settings({"clickpesa_base_url": "http://10.0.0.5/x"}, env_path=env)
    save_payment_settings({"clickpesa_base_url": "http://10.0.0.5/x", "clickpesa_api_key": "mock-key"}, env_path=env)
    save_payment_settings({"clickpesa_base_url": "https://api.clickpesa.com/third-parties"}, env_path=env)


from tests.test_runtime_settings import site  # noqa: E402,F401  (fixture)


def test_control_center_addresses(site, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(tmp_path / "zirp.env"))
    monkeypatch.setattr(cc, "_install", {})
    names(monkeypatch, **{"smtp.example.com": ("93.184.216.34",), "sms.example.com": ("93.184.216.34",), "localhost": ("127.0.0.1",)})
    import app.db

    with app.db.SessionLocal() as db:
        cc.save(db, {"alerts_smtp_host": "smtp.example.com", "alerts_smtp_password": "mail-pass"})
        with pytest.raises(ValueError, match="Password again"):
            cc.save(db, {"alerts_smtp_host": "collector.example.com"})
        assert settings.alerts_smtp_host == "smtp.example.com"
        cc.save(db, {"alerts_smtp_host": "smtp2.example.com", "alerts_smtp_password": "mail-pass"})
        with pytest.raises(ValueError, match="never sends there"):
            cc.save(db, {"alerts_sms_custom_url": "http://127.0.0.1:9/hook"})
        with pytest.raises(ValueError, match="local network"):
            cc.save(db, {"alerts_sms_custom_url": "http://10.0.0.5/sms"})
        cc.save(db, {"alerts_sms_custom_url": "http://10.0.0.5/sms", "alerts_lan_addresses": "10.0.0.5"}, confirmed=True)
        with pytest.raises(ValueError, match="https"):
            cc.save(db, {"gemini_base_url": "http://ai.example.com"})
        with pytest.raises(ValueError, match="never sends there"):
            alerts.save_alert_settings(db, {"recipients": [{"channel": "webhook", "to": "http://localhost:9/hook"}]})
    assert integration_secrets.read("alerts_smtp_password") == "mail-pass"


def test_tests_cannot_reach_a_live_zirp_service():
    """tests/conftest.py: this PC may also run the site."""
    import asyncio

    import httpx

    for port in (8760, 8765):
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)
        with pytest.raises(httpx.ConnectError):
            httpx.get(f"http://127.0.0.1:{port}/health", trust_env=False)

        async def ask():
            async with httpx.AsyncClient(trust_env=False) as client:
                await client.get(f"http://127.0.0.1:{port}/health")

        with pytest.raises(httpx.ConnectError):
            asyncio.run(ask())
