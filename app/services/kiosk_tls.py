"""TLS for Android kiosks on the LAN (on by default, port 8761).

Unless ``SMARTPARK_KIOSK_TLS_PORT`` is 0, the Site Service also listens on that
port with TLS, alongside its usual plain port (which the desktop app and gate
runtime keep using). Without a configured certificate it creates a self-signed
one under ``<data dir>/kiosk-tls`` on first start.

Kiosks do not trust a certificate authority: they are enrolled with the
certificate's public-key pin (``sha256/<base64>``, shown in the enrolment QR)
and refuse any other server key. The pin is stable as long as the key file is
kept, so renewing the certificate with the same key keeps kiosks working.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

CERT_NAME = "kiosk-tls-cert.pem"
KEY_NAME = "kiosk-tls-key.pem"

# Why the secure listener is not running in this Site Service ("" = no problem known).
listener_problem = ""


def ensure_certificate(directory: Path, cert_path: str = "", key_path: str = "") -> tuple[Path, Path]:
    """Return (cert, key): the configured pair, or a self-signed pair in ``directory`` (created once)."""
    if cert_path or key_path:
        cert, key = Path(cert_path), Path(key_path)
        if not cert.is_file() or not key.is_file():
            raise FileNotFoundError(f"kiosk TLS certificate or key not found: {cert} / {key}")
        return cert, key
    directory.mkdir(parents=True, exist_ok=True)
    cert, key = directory / CERT_NAME, directory / KEY_NAME
    if not (cert.is_file() and key.is_file()):
        # A key that is still there is kept: kiosks know the server by it.
        cert_pem, key_pem = self_signed_certificate(key_pem=key.read_bytes() if key.is_file() else None)
        key.write_bytes(key_pem)
        try:
            key.chmod(0o600)
        except OSError:
            pass
        cert.write_bytes(cert_pem)
    return cert, key


def self_signed_certificate(hostnames: list[str] | None = None, days: int = 3650, key_pem: bytes | None = None) -> tuple[bytes, bytes]:
    """A P-256 key and a self-signed certificate (PEM). Names are informational: kiosks check the pin."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = serialization.load_pem_private_key(key_pem, None) if key_pem else ec.generate_private_key(ec.SECP256R1())
    host = socket.gethostname() or "zirp-site-service"
    names: list[x509.GeneralName] = [x509.DNSName(n) for n in {host, "localhost", *(hostnames or [])}]
    names.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Zirp Site Service (kiosk TLS)")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    )


def certificate_pin(cert_path: Path) -> str:
    """``sha256/<base64>`` of the certificate's SubjectPublicKeyInfo, the form OkHttp and the kiosk use."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    certificate = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    spki = certificate.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return "sha256/" + base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def kiosk_tls_info() -> dict | None:
    """{"port": ..., "pin": ...} when the kiosk TLS listener is switched on, else None. For the enrolment QR.

    Raises when it is on but not working: a kiosk must then be told so, not sent to the plain port.
    """
    from app.config import settings

    port = int(getattr(settings, "kiosk_tls_port", 0) or 0)
    if port <= 0:
        return None
    if listener_problem:
        raise RuntimeError(listener_problem)
    cert, _key = ensure_certificate(settings.data_dir / "kiosk-tls", settings.kiosk_tls_cert, settings.kiosk_tls_key)
    return {"port": port, "pin": certificate_pin(cert)}


KIOSK_PATHS = ("/kiosk/auth", "/kiosk/v1/")


def kiosk_routes_only(app):
    """ASGI wrapper for the TLS listener: only the kiosk sign-in and ``/kiosk/v1/*`` routes exist there.

    The desktop app, gates and admin routes stay on the plain LAN port; a
    kiosk credential leaked from a device cannot reach them over this socket.
    """

    async def guarded(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            if not (path == KIOSK_PATHS[0] or path.startswith(KIOSK_PATHS[1])):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                body = b'{"detail":{"code":"not_found","message":"Only kiosk routes are served on this port."}}'
                await send({"type": "http.response.start", "status": 404,
                            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await app(scope, receive, send)

    return guarded
