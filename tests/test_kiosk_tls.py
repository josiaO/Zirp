"""Kiosk TLS certificate, pin and enrolment QR payload."""

from __future__ import annotations

import base64
import json
import ssl

import pytest

pytest.importorskip("cryptography")

from app.services.kiosk_enrolment import enrolment_payload, kiosk_server_url, needs_lan_host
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


def test_enrolment_payload_matches_what_the_kiosk_parses():
    created = {"device_id": "kiosk-0123456789ab", "credential": "secret", "kiosk_tls": {"port": 8761, "pin": "sha256/x"}}
    payload = json.loads(enrolment_payload(created, "https://192.0.2.10:8761"))
    assert payload == {
        "zirp_kiosk": 1, "server": "https://192.0.2.10:8761", "device_id": "kiosk-0123456789ab",
        "credential": "secret", "server_pin": "sha256/x",
    }
    plain = json.loads(enrolment_payload({"device_id": "d", "credential": "c", "kiosk_tls": None}, "http://192.0.2.10:8760"))
    assert "server_pin" not in plain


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
