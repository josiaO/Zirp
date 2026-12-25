"""Mobile-money (ClickPesa) configuration over HTTP, for the desktop Settings page.

The desktop reads and changes the ClickPesa settings here:

- secrets (API key, checksum key) are kept in the secret store and are
  write-only: GET reports whether they are set and a short fingerprint; an
  empty value in PATCH keeps the stored secret;
- the other changes are written to ``zirp.env`` (so they survive a restart) and applied to
  the running Site Service at once;
- real-money collection still needs both explicit switches (ClickPesa has no
  sandbox), exactly as before.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import User
from app.security import require
from app.services.step_up import require_confirmed

MOBILE_PROVIDERS = ("simulated", "test", "clickpesa")
DEFAULT_CLICKPESA_URL = "https://api.clickpesa.com/third-parties"


class PaymentSettingsUpdate(BaseModel):
    payments_mobile_provider: str | None = None
    clickpesa_client_id: str | None = Field(default=None, max_length=200)
    clickpesa_api_key: str | None = Field(default=None, max_length=400)
    clickpesa_checksum_key: str | None = Field(default=None, max_length=400)
    clickpesa_base_url: str | None = Field(default=None, max_length=300)
    clickpesa_live_enabled: bool | None = None
    clickpesa_bank_enabled: bool | None = None
    payments_live_provider_confirmed: bool | None = None
    # {"provider": ..., "webhook_url": ...} as named in the 409 answer: see turns_on_real_money
    confirm_live: dict[str, str] | None = None


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean(key: str, value: Any) -> str:
    """One line of text: a newline would start a second setting in ``.env``."""
    text = str(value).strip()
    if _CONTROL.search(text):
        raise ValueError(f"{LABELS.get(key, key)} must be a single line of text.")
    return text


LABELS = {
    "clickpesa_client_id": "Client ID",
    "clickpesa_api_key": "API key",
    "clickpesa_checksum_key": "Checksum key",
    "clickpesa_base_url": "ClickPesa address",
}


def _mask(value: str) -> str:
    value = str(value or "")
    if len(value) <= 6:
        return "•" * len(value)
    return value[:3] + "•" * (len(value) - 6) + value[-3:]


def payment_settings_view(db: Session | None = None) -> dict[str, Any]:
    from app.services.integration_secrets import fingerprint
    from app.infrastructure.payments import payment_provider_for
    from app.services.integrations_overview import money_badge
    from app.services.public_access import last_check

    provider = payment_provider_for("clickpesa")
    health = provider.health() if hasattr(provider, "health") else {}
    webhook = _webhook_url(db)
    return {
        "payments_mobile_provider": str(settings.payments_mobile_provider or "simulated"),
        "mobile_providers": list(MOBILE_PROVIDERS),
        "clickpesa_client_id": str(settings.clickpesa_client_id or ""),
        "clickpesa_client_id_masked": _mask(settings.clickpesa_client_id),
        "clickpesa_api_key_set": bool((settings.clickpesa_api_key or "").strip()),
        "clickpesa_checksum_key_set": bool((settings.clickpesa_checksum_key or "").strip()),
        "clickpesa_api_key_fingerprint": fingerprint((settings.clickpesa_api_key or "").strip()),
        "clickpesa_checksum_key_fingerprint": fingerprint((settings.clickpesa_checksum_key or "").strip()),
        "clickpesa_base_url": str(settings.clickpesa_base_url or ""),
        "clickpesa_live_enabled": bool(settings.clickpesa_live_enabled),
        "clickpesa_bank_enabled": bool(settings.clickpesa_bank_enabled),
        "payments_live_provider_confirmed": bool(settings.payments_live_provider_confirmed),
        "mode": health.get("mode"),
        "badge": money_badge(str(health.get("mode") or "")),
        "available": health.get("available"),
        "reason": health.get("reason") or "",
        # A value set in the Site Server's own process environment wins over
        # .env after a restart; the desktop warns about these.
        "overridden_by_environment": _environment_overrides(),
        "webhook_url": webhook,
        "checklist": setup_checklist(health, webhook, last_check(db)),
    }


def _webhook_url(db: Session | None = None) -> str:
    """The address to paste into the ClickPesa dashboard as the payment callback."""
    from app.services.receipts import resolve_public_base_url

    try:
        base = resolve_public_base_url(db)
    except Exception:
        base = (settings.public_base_url or "").strip().rstrip("/")
    return f"{base}/api/webhooks/clickpesa" if base else ""


def setup_checklist(health: dict[str, Any] | None = None, webhook: str = "",
                    reached: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Plain-language steps for whoever sets up mobile money, each ``done`` or not.

    Written for a site manager, not a developer: no setting names, one action each.
    """
    from app.services.public_access import problem

    health = health or {}
    mode = str(health.get("mode") or "")
    steps = [
        {
            "step": "keys",
            "done": bool((settings.clickpesa_client_id or "").strip() and (settings.clickpesa_api_key or "").strip()),
            "text": "Copy the Client ID and API key from your ClickPesa dashboard (Settings → API keys) into the fields above.",
        },
        {
            "step": "checksum",
            "done": bool((settings.clickpesa_checksum_key or "").strip()),
            "text": "Turn on 'Checksum' in the ClickPesa dashboard and copy its key into 'Checksum key'. "
                    "Without it the site cannot trust ClickPesa's payment messages.",
        },
        {
            "step": "public_address",
            "done": bool(webhook) and not problem(webhook.removesuffix("/api/webhooks/clickpesa")),
            "text": "Set the public address under Internet access, so drivers' phones and ClickPesa can reach this site. "
                    "The guide there shows how.",
        },
        {
            "step": "reachable",
            "done": bool(reached and reached.get("ok")),
            "text": "Press 'Check from the internet' under Internet access. It tests the callback address too.",
        },
        {
            "step": "webhook",
            "done": None,   # only the ClickPesa dashboard knows; shown as a reminder
            "text": (f"In the ClickPesa dashboard set the payment callback (webhook) address to {webhook}"
                     if webhook else "After setting the public address, give ClickPesa the callback address shown here."),
        },
        {
            "step": "test",
            "done": None,
            "text": "Press 'Test connection'. It signs in to ClickPesa with the keys and moves no money.",
        },
        {
            "step": "provider",
            "done": str(settings.payments_mobile_provider or "").lower() == "clickpesa",
            "text": "Choose 'ClickPesa' under Mobile money.",
        },
        {
            "step": "live",
            "done": mode in {"LIVE", "MOCK"},
            "text": "When everything above is done, tick both 'real money' boxes and save. "
                    "Then pay a small amount from your own phone to check it end to end.",
        },
    ]
    return steps


async def test_connection() -> dict[str, Any]:
    """Sign in to ClickPesa with the saved keys. Moves no money, prompts no phone."""
    from app.infrastructure.payments import payment_provider_for

    provider = payment_provider_for("clickpesa")
    if not provider.configured():
        return {"ok": False, "message": "Enter the Client ID and API key first, then save."}
    provider._token = ""
    provider._token_at = 0.0
    try:
        await provider._bearer()
    except Exception as exc:  # noqa: BLE001 - shown to the operator, secrets already scrubbed
        code = getattr(exc, "code", "")
        if code == "auth_failed":
            message = "ClickPesa refused the keys. Check the Client ID and API key (no spaces) and that the app is active."
        else:
            message = "ClickPesa could not be reached. Check this computer's internet connection and the ClickPesa address."
        return {"ok": False, "message": message, "detail": str(exc)[:200]}
    target = "the ClickPesa test server" if provider.is_mock() else "ClickPesa"
    return {"ok": True, "message": f"Connected to {target}. The keys are correct."}


def _environment_overrides() -> list[str]:
    import os

    from app.env_tool import env_key

    keys = ("payments_mobile_provider", "clickpesa_client_id", "clickpesa_api_key", "clickpesa_checksum_key",
            "clickpesa_base_url", "clickpesa_live_enabled", "clickpesa_bank_enabled", "payments_live_provider_confirmed")
    return [key for key in keys if env_key(key) in os.environ]


def _env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


_SWITCHES = ("clickpesa_live_enabled", "payments_live_provider_confirmed")


def _is_test_server(values: dict[str, Any]) -> bool:
    from app.infrastructure.payments.clickpesa import is_mock_host

    return is_mock_host(str(values["clickpesa_base_url"] or DEFAULT_CLICKPESA_URL))


def _collects_real_money(values: dict[str, Any]) -> bool:
    return (all(values[key] for key in _SWITCHES) and values["payments_mobile_provider"] == "clickpesa"
            and bool(values["clickpesa_client_id"] and values["clickpesa_api_key"]) and not _is_test_server(values))


def turns_on_real_money(data: dict[str, Any]) -> bool:
    """Whether saving *data* switches real money on, or makes switches that are already on take effect."""
    before = {key: getattr(settings, key) for key in PaymentSettingsUpdate.model_fields if key != "confirm_live"}
    after = dict(before)
    for key, value in data.items():
        if key in after and value is not None:
            value = value.strip() if isinstance(value, str) else value
            if value or not key.endswith("_key"):       # an empty key keeps the stored one
                after[key] = value.lower() if key == "payments_mobile_provider" else value
    switched_on = any(after[key] and not before[key] for key in _SWITCHES)
    return (switched_on and not _is_test_server(after)) or (_collects_real_money(after) and not _collects_real_money(before))


def save_payment_settings(data: dict[str, Any], *, env_path=None, db: Session | None = None) -> dict[str, Any]:
    from app.env_tool import env_file_path, env_key, write_env

    updates: dict[str, Any] = {}
    provider = data.get("payments_mobile_provider")
    if provider is not None:
        provider = str(provider).strip().lower()
        if provider not in MOBILE_PROVIDERS:
            raise ValueError(f"Mobile money provider must be one of: {', '.join(MOBILE_PROVIDERS)}")
        updates["payments_mobile_provider"] = provider
    for key in ("clickpesa_client_id", "clickpesa_base_url"):
        if data.get(key) is not None:
            updates[key] = _clean(key, data[key])
    base_url = updates.get("clickpesa_base_url")
    if base_url:
        from app.services.outbound import clickpesa_address_problem, same_host

        problem = clickpesa_address_problem(base_url)
        if problem or not base_url.startswith(("http://", "https://")):
            raise ValueError(problem or "ClickPesa address must start with https://")
        # The API key travels to this address: a new one needs the key typed again,
        # or anybody who may change settings could have it sent to themselves.
        moved = not same_host(base_url, settings.clickpesa_base_url or DEFAULT_CLICKPESA_URL)
        if moved and not same_host(base_url, DEFAULT_CLICKPESA_URL) and (settings.clickpesa_api_key or "").strip() \
                and not str(data.get("clickpesa_api_key") or "").strip():
            raise ValueError("Type the API key again too: it would be sent to the new ClickPesa address.")
    # Secrets: empty means "keep what is stored".
    for key in ("clickpesa_api_key", "clickpesa_checksum_key"):
        value = data.get(key)
        if value is not None and str(value).strip():
            updates[key] = _clean(key, value)
    for key in ("clickpesa_live_enabled", "clickpesa_bank_enabled", "payments_live_provider_confirmed"):
        if data.get(key) is not None:
            updates[key] = bool(data[key])
    if not updates:
        return payment_settings_view(db)
    write_env(env_file_path(env_path), {env_key(key): _env_value(value) for key, value in updates.items()})
    for key, value in updates.items():
        setattr(settings, key, value)
    # New credentials: drop any cached ClickPesa access token.
    try:
        from app.infrastructure.payments import payment_provider_for

        provider_obj = payment_provider_for("clickpesa")
        if hasattr(provider_obj, "_token"):
            provider_obj._token = ""
            provider_obj._token_at = 0.0
        if hasattr(provider_obj, "_http"):
            # Rebuilt on next use with the new timeout and the new secrets to scrub from errors.
            provider_obj._http = None
    except Exception:
        pass
    return payment_settings_view(db)


def register() -> APIRouter:
    router = APIRouter()

    @router.get("/settings/payments")
    def get_payment_settings(db: Session = Depends(get_db), _: User = Depends(require("settings.manage"))):
        return payment_settings_view(db)

    @router.patch("/settings/payments")
    def patch_payment_settings(
        payload: PaymentSettingsUpdate,
        db: Session = Depends(get_db),
        user: User = Depends(require_confirmed("settings.manage")),
    ):
        from app.services.audit import key_change, write_audit

        data = payload.model_dump(exclude_unset=True)
        agreed = data.pop("confirm_live", None)
        going_live = turns_on_real_money(data)
        named = {"provider": "clickpesa", "webhook_url": _webhook_url(db)}
        if going_live and agreed != named:
            raise HTTPException(409, {
                "code": "live_money_confirmation_required", **named,
                "message": "This turns on real money: drivers will be charged through ClickPesa. ClickPesa reports "
                           f"payments to {named['webhook_url'] or '(no public address is set)'}.",
            })
        before = {key: getattr(settings, key) for key in PaymentSettingsUpdate.model_fields if key != "confirm_live"}
        old_keys = {key: before[key] for key in ("clickpesa_api_key", "clickpesa_checksum_key")}
        try:
            saved = save_payment_settings(data, db=db)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        changed = sorted(k for k in data if k not in {"clickpesa_api_key", "clickpesa_checksum_key"} or str(data[k] or "").strip())
        # Never write secret values to the audit log: names, and fingerprints of the keys.
        write_audit(db, user, "settings.payments", "site", "payments", ", ".join(
            f"{key} ({key_change(old_keys[key], getattr(settings, key))})" if key in old_keys else key for key in changed))
        if going_live:
            write_audit(db, user, "settings.payments.live_on", "site", "payments",
                        f"Real money confirmed: provider=clickpesa, webhook={named['webhook_url'] or 'none'}")
        testing = settings.payments_mobile_provider == "test" != before["payments_mobile_provider"]
        if testing:
            write_audit(db, user, "settings.payments.test_on", "site", "payments", "Test money chosen: the exit opens without real money")
        db.commit()
        different = [key for key, value in before.items() if getattr(settings, key) != value]
        if different:
            from app.services.owner_alerts import tell

            tell(db, user, "REAL MONEY switched on" if going_live else "TEST MONEY switched on, the exit opens without real money" if testing else "mobile-money settings changed", different)
        return saved

    @router.post("/settings/payments/test")
    async def test_payment_settings(_: User = Depends(require("settings.manage"))):
        return await test_connection()

    return router
