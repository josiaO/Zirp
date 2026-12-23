"""Shared helpers for external payment providers.

Money is handled as Decimal (or integer minor units); phone numbers are
normalised to E.164; secrets are never echoed back in responses or logs.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import secrets
import time
from typing import Any

ZERO_DECIMAL_CURRENCIES = {"TZS", "UGX", "RWF", "XAF", "XOF", "JPY", "KRW"}

def to_decimal(value: Any, default: Decimal | None = None) -> Decimal:
    """Parse provider/user input into Decimal without going through float."""
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError("amount is required")
    if isinstance(value, bool):
        raise ValueError("amount must be numeric")
    if isinstance(value, float):
        value = repr(value)
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid amount: {value!r}") from exc


def quantize_amount(amount: Decimal, currency: str) -> Decimal:
    places = Decimal("1") if (currency or "").upper() in ZERO_DECIMAL_CURRENCIES else Decimal("0.01")
    return amount.quantize(places, rounding=ROUND_HALF_UP)


def to_minor_units(amount: Any, currency: str) -> int:
    amt = quantize_amount(to_decimal(amount), currency)
    scale = 1 if (currency or "").upper() in ZERO_DECIMAL_CURRENCIES else 100
    return int(amt * scale)


def amount_string(amount: Any, currency: str) -> str:
    """Provider-facing amount string: '1500' for TZS, '15.50' for cent currencies."""
    amt = quantize_amount(to_decimal(amount), currency)
    return format(amt, "f")


def normalize_msisdn(raw: str, *, default_country: str = "255") -> str:
    """Return E.164 ('+2557XXXXXXXX') or raise ValueError.

    Accepts 07XXXXXXXX, 7XXXXXXXX, 2557XXXXXXXX, +2557XXXXXXXX and common
    separators. Country-neutral: the default country only applies to local
    numbers (leading 0 or bare subscriber digits).
    """
    digits = re.sub(r"[^\d+]", "", raw or "")
    if not digits:
        raise ValueError("phone number is required")
    if digits.startswith("+"):
        digits = digits[1:]
        if not digits.isdigit():
            raise ValueError("invalid phone number")
    elif digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = default_country + digits[1:]
    elif len(digits) == 9:
        digits = default_country + digits
    if not digits.isdigit() or not (10 <= len(digits) <= 15):
        raise ValueError("invalid phone number")
    return "+" + digits


def msisdn_digits(e164: str) -> str:
    """'+255712345678' -> '255712345678' (ClickPesa wire format)."""
    return e164.lstrip("+")


def mask_msisdn(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) <= 4:
        return "***"
    return f"{'*' * (len(digits) - 3)}{digits[-3:]}"


def new_reference(prefix: str = "SP") -> str:
    """Provider-facing unique reference (tx_ref / orderReference). <= 40 chars."""
    return f"{prefix}-{int(time.time())}-{secrets.token_hex(6).upper()}"


def redact(value: Any) -> Any:
    """Deep-copy *value* masking secrets and phone numbers. Safe for API/logs."""
    from app.services.redaction import redact_obj

    return redact_obj(value)


def scrub_text(text: str, *secrets_: str) -> str:
    """Remove known secret material from free text (exceptions, error bodies)."""
    from app.services.redaction import redact_text

    return redact_text(text or "", extra=tuple(s for s in secrets_ if s))[:600]


class ProviderError(RuntimeError):
    """Raised by provider adapters; message is already redacted."""

    def __init__(self, message: str, *, code: str = "provider_error", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def outcome_unknown(exc: ProviderError) -> bool:
    """True when a request may have reached the provider but no answer came back.

    For a payment request this is not a failure: the provider may still
    charge the customer, so the intent must stay open and be verified.
    """
    return exc.code == "unreachable"


def initiate_outcome_unknown(provider_id: str, tx_ref: str, error: str) -> dict:
    """Initiate result for a push request whose fate is unknown.

    PENDING keeps the intent in reconciliation, which asks the provider for
    the truth and expires it if the provider never heard of it.
    """
    return {
        "status": "PENDING",
        "provider_id": provider_id,
        "tx_ref": tx_ref,
        "outcome_unknown": True,
        "error": error,
        "message": "No answer from the payment provider. Waiting for confirmation before trying again.",
    }


class ProviderHTTP:
    """Small async JSON client with timeout + circuit breaker.

    Kept deliberately thin so tests can replace ``request`` with a fake.
    """

    def __init__(self, name: str, *, timeout: float = 8.0, secrets_: tuple[str, ...] = ()):
        self.name = name
        self.timeout = float(timeout)
        self._secrets = tuple(s for s in secrets_ if s)
        from app.services.circuit import breaker

        self.breaker = breaker(f"payments-{name}")

    async def request(self, method: str, url: str, *, headers: dict | None = None, json: Any = None) -> tuple[int, Any]:
        if not self.breaker.allow():
            raise ProviderError(f"{self.name} circuit open", code="circuit_open", retryable=True)
        import httpx

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                res = await client.request(method, url, headers=headers, json=json)
        except Exception as exc:  # network / timeout
            self.breaker.failure()
            # A failed connect means the request never left this server. Any
            # other failure (read timeout, dropped connection) may have
            # happened after the provider acted on it: the outcome is unknown.
            not_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            raise ProviderError(
                scrub_text(f"{self.name} unreachable: {type(exc).__name__}", *self._secrets),
                code="connect_failed" if not_sent else "unreachable",
                retryable=True,
            ) from exc
        try:
            body = res.json()
        except Exception:
            body = {"raw": scrub_text(res.text, *self._secrets)}
        if res.status_code >= 500:
            self.breaker.failure()
        else:
            self.breaker.success()
        return res.status_code, body
