"""Kiosk TLS certificate, pin and enrolment QR payload."""

from __future__ import annotations

import base64
import json
import ssl

import pytest

pytest.importorskip("cryptography")

from app.services.kiosk_enrolment import kiosk_server_url, needs_lan_host, setup_code
from app.services.kiosk_tls import certificate_pin, ensure_certificate


def test_self_signed_pair_is_created_once_and_loads_in_ssl(tmp_path):
    cert, key = ensure_certificate(tmp_path)
    first = cert.read_bytes()
    pin = certificate_pin(cert)
    assert pin.startswith("sha256/") and len(base64.b64decode(pin[7:])) == 32

    again_cert, _ = ensure_certificate(tmp_path)
    assert again_cert.read_bytes() == first          # not regenerated: the kiosks' pin stays valid
    assert certificate_pin(again_cert) == pin

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))     # uvicorn does the same


def test_configured_pair_must_exist(tmp_path):
    with pytest.raises(FileNotFoundError):
        ensure_certificate(tmp_path, str(tmp_path / "missing.pem"), str(tmp_path / "missing.key"))


def test_kiosk_url_uses_tls_port_and_lan_host():
    tls = {"port": 8761, "pin": "sha256/" + "A" * 43 + "="}
    assert kiosk_server_url("http://127.0.0.1:8760", "192.0.2.10", tls) == "https://192.0.2.10:8761"
    assert kiosk_server_url("http://192.0.2.10:8760") == "http://192.0.2.10:8760"
    assert needs_lan_host("http://127.0.0.1:8760")
    assert not needs_lan_host("http://192.0.2.10:8760")


def test_setup_code_says_where_the_pc_is_and_nothing_secret():
    plain = json.loads(setup_code(["192.0.2.10", "198.51.100.4"], 8760))
    assert plain == {"zirp_kiosk": 1, "servers": ["http://192.0.2.10:8760", "http://198.51.100.4:8760"]}
    # server_addresses() writes another port behind the address.
    assert json.loads(setup_code(["192.0.2.10:9000"], 9000))["servers"] == ["http://192.0.2.10:9000"]
    # With kiosk TLS on, only https, and the pin with it.
    tls = json.loads(setup_code(["192.0.2.10"], 8760, {"port": 8761, "pin": "sha256/x"}))
    assert tls == {"zirp_kiosk": 1, "servers": ["https://192.0.2.10:8761"], "server_pin": "sha256/x"}
    assert setup_code([], 8760) == "" and setup_code(["127.0.0.1"], 8760) == ""
    many = [f"192.0.2.{n}" for n in range(1, 30)]
    assert len(json.loads(setup_code(many, 8760))["servers"]) == 4


def test_tls_listener_serves_only_kiosk_routes():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.services.kiosk_tls import kiosk_routes_only

    inner = FastAPI()

    @inner.post("/kiosk/auth")
    def auth():
        return {"ok": "auth"}

    @inner.get("/kiosk/v1/device")
    def device():
        return {"ok": "device"}

    @inner.get("/users")
    def users():
        return {"ok": "users"}

    @inner.get("/kiosk/v1evil")
    def evil():
        return {"ok": "evil"}

    client = TestClient(kiosk_routes_only(inner))
    assert client.post("/kiosk/auth").json() == {"ok": "auth"}
    assert client.get("/kiosk/v1/device").json() == {"ok": "device"}
    assert client.get("/users").status_code == 404
    assert client.get("/kiosk/v1evil").status_code == 404
    assert client.get("/").status_code == 404


# ------------------------------------------------------------------ on by default, and never in the way of the gates

def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def tls_site(tmp_path, monkeypatch):
    from app.config import settings
    from app.services import kiosk_tls

    monkeypatch.setattr(type(settings), "data_dir", property(lambda _self: tmp_path))
    for name, value in {"kiosk_tls_port": _free_port(), "kiosk_tls_host": "127.0.0.1",
                        "kiosk_tls_cert": "", "kiosk_tls_key": ""}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(kiosk_tls, "listener_problem", "")
    return settings


def test_kiosk_encryption_is_on_unless_switched_off(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("SMARTPARK_KIOSK_TLS_PORT", raising=False)
    assert Settings.model_fields["kiosk_tls_port"].default == 8761


def test_a_lost_certificate_is_made_again_with_the_same_key(tmp_path):
    cert, key = ensure_certificate(tmp_path)
    pin, private = certificate_pin(cert), key.read_bytes()
    cert.unlink()
    again, _ = ensure_certificate(tmp_path)
    assert certificate_pin(again) == pin and key.read_bytes() == private      # paired kiosks keep working


class _Site:
    """The real two-listener server around a small app, in a thread."""

    def __init__(self, port):
        import threading

        import uvicorn
        from fastapi import FastAPI

        from app import site_service

        app = FastAPI()
        app.get("/health")(lambda: {"ok": True})
        app.get("/kiosk/v1/device")(lambda: {"ok": True})
        self.servers, self.result = [], []
        site = self

        class Recorded(uvicorn.Server):
            def __init__(self, config):
                super().__init__(config)
                site.servers.append(self)

        class Module:
            Config, Server = uvicorn.Config, Recorded

        self.thread = threading.Thread(target=lambda: self.result.append(
            site_service._serve_with_kiosk_tls(Module, app, "127.0.0.1", port, lifespan="off")), daemon=True)
        self.thread.start()

    def stop(self):
        self.servers[0].should_exit = True          # what a service stop does to the plain server
        self.thread.join(15)
        assert not self.thread.is_alive(), "the secure listener kept the service running"


def _get(url, context=None, tries=50):
    import time
    import urllib.request

    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=3, context=context) as answer:
                return answer.status
        except OSError as exc:
            if getattr(exc, "code", None):
                return exc.code
            last = exc
            time.sleep(0.1)
    raise last


def test_both_listeners_run_and_stop_together(tls_site):
    port = _free_port()
    site = _Site(port)
    trust = ssl._create_unverified_context()
    assert _get(f"http://127.0.0.1:{port}/health") == 200
    assert _get(f"https://127.0.0.1:{tls_site.kiosk_tls_port}/kiosk/v1/device", trust) == 200
    assert _get(f"https://127.0.0.1:{tls_site.kiosk_tls_port}/health", trust) == 404
    site.stop()
    assert site.result == [0]


@pytest.mark.parametrize("broken", ["port in use", "damaged certificate", "same port"])
def test_a_broken_secure_port_never_stops_the_site_service(tls_site, tmp_path, broken):
    import socket

    from app.services import kiosk_tls

    port, blocker = _free_port(), None
    if broken == "port in use":
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", tls_site.kiosk_tls_port)); blocker.listen()
    elif broken == "same port":
        port = tls_site.kiosk_tls_port
    else:
        ensure_certificate(tmp_path / "kiosk-tls")
        (tmp_path / "kiosk-tls" / kiosk_tls.CERT_NAME).write_text("damaged", encoding="utf-8")
    site = _Site(port)
    try:
        assert _get(f"http://127.0.0.1:{port}/health") == 200
        assert kiosk_tls.listener_problem
        with pytest.raises(RuntimeError):           # and nobody is told to use it, or quietly sent to the plain port
            kiosk_tls.kiosk_tls_info()
    finally:
        site.stop()
        if blocker:
            blocker.close()


def test_a_kiosk_can_ask_for_the_secure_port_before_it_says_anything_secret(tls_site, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.kiosk_cash import register
    from app.services import kiosk_tls

    app = FastAPI()
    app.include_router(register())
    client = TestClient(app)
    answer = client.get("/kiosk/v1/pairing/server").json()
    assert answer == {"tls": {"port": tls_site.kiosk_tls_port, "pin": kiosk_tls.kiosk_tls_info()["pin"]}}
    monkeypatch.setattr(kiosk_tls, "listener_problem", "port 8761 is in use")
    refused = client.get("/kiosk/v1/pairing/server")
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "kiosk_tls_unusable"
    monkeypatch.setattr(tls_site, "kiosk_tls_port", 0)
    assert client.get("/kiosk/v1/pairing/server").json() == {"tls": None}


def test_the_installer_can_ask_for_the_port_and_make_the_certificate(tls_site, tmp_path, capsys):
    from app import release_tool

    assert release_tool.main(["kiosk-tls"]) == 0
    assert json.loads(capsys.readouterr().out) == {"port": tls_site.kiosk_tls_port}
    assert (tmp_path / "kiosk-tls" / "kiosk-tls-key.pem").is_file()
