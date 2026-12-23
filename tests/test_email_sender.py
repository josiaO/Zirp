"""E-mail through Resend or a mail server: what is sent, and what people are told when it fails."""

from __future__ import annotations

import base64
import smtplib
import ssl

import httpx
import pytest

from app.config import settings
from app.services import alerts, email_sender
from app.services.email_sender import EmailError


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name, value in {
        "alerts_email_provider": "", "alerts_resend_api_key": "", "alerts_smtp_from": "", "alerts_email_from_name": "",
        "alerts_smtp_host": "", "alerts_smtp_port": 587, "alerts_smtp_starttls": True, "alerts_smtp_security": "", "alerts_smtp_username": "",
        "alerts_smtp_password": "", "alerts_smtp_verify_certificate": True,
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
def resend(monkeypatch):
    monkeypatch.setattr(settings, "alerts_resend_api_key", "re_example")
    monkeypatch.setattr(settings, "alerts_smtp_from", "alerts@example.com")
    monkeypatch.setattr(settings, "alerts_email_from_name", "Main car park")
    sent, answer = [], {"status": 200, "json": {"id": "abc"}}

    def post(url, *, json, headers, timeout):
        sent.append((url, json, headers))
        return httpx.Response(answer["status"], json=answer["json"])

    monkeypatch.setattr(httpx, "post", post)
    return sent, answer


def test_an_old_mail_server_setup_keeps_working_and_a_new_site_starts_with_resend(monkeypatch):
    assert email_sender.provider() == "resend"
    monkeypatch.setattr(settings, "alerts_smtp_host", "mail.example.com")
    assert email_sender.provider() == "smtp"
    monkeypatch.setattr(settings, "alerts_email_provider", "resend")
    assert email_sender.provider() == "resend"


def test_resend_needs_only_a_key_and_an_address(resend):
    sent, _ = resend
    assert email_sender.send("a@example.com", "Gate\nopened", "Body", b"jpeg") == "abc"
    url, body, headers = sent[0]
    assert url == "https://api.resend.com/emails" and headers["Authorization"] == "Bearer re_example"
    assert body["from"] == "Main car park <alerts@example.com>" and body["to"] == ["a@example.com"]
    assert body["subject"] == "Gate opened"
    assert base64.b64decode(body["attachments"][0]["content"]) == b"jpeg"
    assert "Idempotency-Key" not in headers


def test_a_retried_alert_carries_the_same_key_and_another_alert_does_not(resend):
    sent, _ = resend
    for reference in ("alert-1", "alert-1", "alert-2"):
        email_sender.send("a@example.com", "S", "B", reference=reference)
    keys = [headers["Idempotency-Key"] for _, _, headers in sent]
    assert keys[0] == keys[1] != keys[2] and len(keys[0]) <= 256


@pytest.mark.parametrize("status,body,words", [
    (401, {"name": "validation_error", "message": "API key is invalid"}, "refused the API key"),
    (403, {"name": "validation_error", "message": "The example.com domain is not verified."}, "Verify its domain"),
    (403, {"name": "validation_error", "message": "You can only send testing emails to your own email address"}, "Verify its domain"),
    (429, {"name": "daily_quota_exceeded", "message": "Daily quota reached"}, "sending limit"),
    (429, {"name": "rate_limit_exceeded", "message": "Too many requests"}, "slow down"),
    (500, {"message": "oops"}, "did not accept"),
])
def test_resend_errors_say_what_to_correct_and_never_show_the_key(resend, status, body, words):
    _, answer = resend
    answer.update(status=status, json=body)
    with pytest.raises(EmailError, match=words) as error:
        email_sender.send("a@example.com", "S", "B")
    assert "re_example" not in str(error.value)


def test_no_internet_is_said_in_plain_words(resend, monkeypatch):
    def down(*_a, **_k):
        raise httpx.ConnectError("getaddrinfo failed")

    monkeypatch.setattr(httpx, "post", down)
    with pytest.raises(alerts.AlertSendError, match="internet connection"):
        alerts.send_email("a@example.com", "S", "B")


def test_what_is_missing_is_named():
    assert email_sender.missing() == "Resend API key"
    with pytest.raises(EmailError, match="Resend API key"):
        email_sender.send("a@example.com", "S", "B")
    settings.alerts_resend_api_key = "re_example"
    assert email_sender.missing() == "From address"


class FakeSMTP:
    log: list = []
    fail: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):
        self.log.append(("connect", host, port, context))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def starttls(self, context=None):
        self.log.append(("starttls", context))
        if self.fail:
            raise self.fail

    def login(self, user, password):
        self.log.append(("login", user))

    def send_message(self, message):
        self.log.append(("send", message["From"], message["To"]))


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.log, FakeSMTP.fail = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(settings, "alerts_email_provider", "smtp")
    monkeypatch.setattr(settings, "alerts_smtp_host", "mail.example.com")
    monkeypatch.setattr(settings, "alerts_smtp_username", "me@example.com")
    return FakeSMTP


def test_the_mail_server_certificate_is_checked_before_the_password_is_sent(smtp):
    assert email_sender.send("a@example.com", "S", "B") == "sent"
    steps = [entry[0] for entry in smtp.log]
    assert steps == ["connect", "starttls", "login", "send"]
    context = smtp.log[1][1]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert smtp.log[-1] == ("send", "me@example.com", "a@example.com")


def test_port_465_is_encrypted_from_the_start(smtp, monkeypatch):
    monkeypatch.setattr(settings, "alerts_smtp_port", 465)
    email_sender.send("a@example.com", "S", "B")
    assert smtp.log[0][3].verify_mode == ssl.CERT_REQUIRED and "starttls" not in [entry[0] for entry in smtp.log]


def test_a_server_without_a_real_certificate_can_be_allowed(smtp, monkeypatch):
    monkeypatch.setattr(settings, "alerts_smtp_verify_certificate", False)
    email_sender.send("a@example.com", "S", "B")
    assert smtp.log[1][1].verify_mode == ssl.CERT_NONE


def test_a_bad_certificate_stops_before_the_login(smtp):
    smtp.fail = ssl.SSLCertVerificationError("bad")
    with pytest.raises(EmailError, match="could not be trusted"):
        email_sender.send("a@example.com", "S", "B")
    assert "login" not in [entry[0] for entry in smtp.log]


def test_other_mail_server_errors_are_explained(smtp):
    for error, words in ((smtplib.SMTPAuthenticationError(535, b"no"), "app password"),
                         (smtplib.SMTPNotSupportedError("STARTTLS"), "does not support"),
                         (ConnectionRefusedError(), "No working connection"), (OSError("unreachable"), "Can't reach")):
        smtp.fail = error
        with pytest.raises(EmailError, match=words):
            email_sender.send("a@example.com", "S", "B")


@pytest.mark.parametrize("port, chosen, expected", [
    (2465, "ssl", ["ssl", "login"]), (2525, "starttls", ["plain", "starttls", "login"]), (25, "none", ["plain", "login"])])
def test_the_chosen_security_is_used_on_any_port(monkeypatch, port, chosen, expected):
    log = []

    class Server:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def starttls(self, context=None): log.append("starttls")
        def login(self, *_): log.append("login")
        def send_message(self, _message): pass

    monkeypatch.setattr(smtplib, "SMTP", lambda *_a, **_k: (log.append("plain"), Server())[1])
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *_a, **_k: (log.append("ssl"), Server())[1])
    for name, value in {"alerts_email_provider": "smtp", "alerts_smtp_host": "mail.example.com", "alerts_smtp_from": "a@example.com",
                        "alerts_smtp_username": "a@example.com", "alerts_smtp_port": port, "alerts_smtp_security": chosen}.items():
        monkeypatch.setattr(settings, name, value)
    email_sender.send("b@example.com", "Hello", "Text")
    assert log == expected
