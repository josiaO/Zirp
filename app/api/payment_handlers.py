"""Payment, public receipt and kiosk payment HTTP handlers.

Moved out of the exec-composed runtime (``runtime_parts/07_payments.py``,
defect D11). Routes are registered by :mod:`app.api.payments` (route table)
and by ``router`` below; ``runtime_parts/07_payments.py`` only re-exports
these handlers so ``app.api_main.<name>`` keeps working.

Runtime-owned helpers (node scope, gates, parking settings, the ledger
helpers, audit) are looked up on the live runtime module at call time as
``_rt.<name>``, so ``patch("app.api_main.<name>")`` still reaches them.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from html import escape
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db, run_db
from app.domain.site import DEFAULT_SITE_ID
from app.models import Receipt, User
from app.schemas import ExitQrScanRequest, PaymentConfirm, PublicPaymentIntentRequest, SimExitRequest
from app.security import require, require_any


class _RuntimeProxy:
    """Late-bound access to the composed Site Service runtime (app.api_main)."""

    def __getattr__(self, name: str):
        import sys

        return getattr(sys.modules["app.api.runtime"], name)


_rt = _RuntimeProxy()
log = logging.getLogger("smartpark")
router = APIRouter()


def list_payments(
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    method: str | None = None,
    status: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    _: User = Depends(require_any("payments.view", "fees.view")),
):
    """Payments, newest first. With ``date_from`` / ``date_to`` (site-local
    days, the end day included), ``method`` or ``status`` only those."""
    start_at = end_at = None
    if date_from is not None or date_to is not None:
        from app.services.reports_desk import parse_range
        from app.services.site_policy import site_policy

        start_at, end_at = parse_range(date_from, date_to, site_policy(db))
    rows = _rt.list_transactions(db, limit=max(1, min(int(limit or 100), 1000)), start_at=start_at, end_at=end_at,
                                 method=method or None, status=status or None)
    return [_rt.transaction_dict(row) for row in rows]


async def mobile_money_webhook(request: Request, db: Session = Depends(get_db)):
    """Deprecated compatibility endpoint; never credits a parking session."""
    from app.infrastructure.payments import payment_provider_for

    raw = await request.body()
    signature = request.headers.get("x-signature") or request.headers.get("x-smartpark-signature") or ""
    try:
        import json
        payload = json.loads(raw.decode("utf-8") or "{}") if raw else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    provider = payment_provider_for("mobile_money")
    verified = await provider.verify_callback({
        **payload,
        "signature": signature or payload.get("signature") or "",
        "raw_body": raw,
        "x_signature": signature,
    })
    if not verified.get("verified"):
        raise HTTPException(400, verified.get("error") or "Unverified webhook")
    # This compatibility endpoint cannot prove a provider transaction because
    # the old adapter has no server-side status API.  Accepting its session_id
    # and amount would let a signed-but-unbound callback credit any visit.
    # Real deployments must use /api/webhooks/clickpesa, which
    # binds the callback to a pending intent and queries the provider.
    raise HTTPException(
        status_code=410,
        detail="Legacy mobile-money callbacks are disabled; configure ClickPesa and use the external payment-intent flow.",
    )


@router.post("/sim/exit")
async def sim_exit_ep(payload: SimExitRequest, db: Session = Depends(get_db), user: User = Depends(require("simulation.run"))):
    _rt._require_development_simulation()
    gate = await run_db(_rt.get_gate_or_404, db, payload.gate_id)
    result = await _rt.handle_exit(db, plate=payload.plate, gate=gate, side=payload.side)

    def _finish():
        _rt.write_audit(db, user, "sim.exit", "gate", str(gate.id), payload.plate)
        db.commit()

    await run_db(_finish)
    if not result.get("ok") and not result.get("pay_required"):
        raise HTTPException(409, result.get("message") or "Exit failed")
    return result


def _driver_portal_redirect(request: Request, db: Session, token: str):
    """One driver pay page: send /p/{token} to the configured public portal.

    Receipt QR codes already point at the public receipt URL (normally the
    Zirp portal). Someone who opens this server's own /p/{token} is sent
    there too, so drivers never see two different pay pages. With no public
    URL set, or one that points back at this server, the built-in page is
    served: it is the fallback that needs nothing but the Site Server.
    """
    from urllib.parse import urlsplit

    from app.services.receipts import resolve_public_base_url

    base = (resolve_public_base_url(db) or "").strip().rstrip("/")
    target = urlsplit(base)
    if not target.scheme or not target.netloc:
        return None
    here = (request.headers.get("host") or request.url.netloc or "").lower()
    if target.netloc.lower() == here:
        return None
    from urllib.parse import quote

    return RedirectResponse(f"{base}/p/{quote(token, safe='')}", status_code=307)


def public_receipt(token: str, request: Request, db: Session = Depends(get_db)):
    from app.services import mobile_payments
    from app.services.public_pay import public_session_payload, session_by_public_token
    from app.services.public_ingress import privacy_headers
    from app.services.public_pay_i18n import PAY_PAGE_STRINGS, pay_page_language
    from app.services.site_policy import format_when, site_policy
    from app.services.ticket_settings import ticket_site_name

    policy = site_policy(db)
    row = session_by_public_token(db, token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    redirect = _driver_portal_redirect(request, db, token)
    if redirect is not None:
        for key, value in privacy_headers().items():
            redirect.headers[key] = value
        return redirect
    data = public_session_payload(db, row)
    lang = pay_page_language(request.query_params.get("lang"), policy.get("language"))
    T = PAY_PAGE_STRINGS[lang]

    def t(key: str) -> str:
        return escape(T[key])

    def i18n(key: str, tag: str = "span", attrs: str = "") -> str:
        """An element whose text the language switch can replace."""
        return f'<{tag} data-i18n="{key}"{attrs}>{t(key)}</{tag}>'

    external_pay = str(data.get("pay_endpoint") or "").startswith("/api/public/")
    online = bool(data.get("online_payment_available"))
    remaining = float(data["amount_remaining"])
    paid = float(data["amount_paid"])
    due = float(data["amount_due"])
    currency = escape(str(data["currency"]))
    entry = "—"
    if row.entry_time:
        try:
            # public_session_payload is already projected into site-local
            # time. Use that value so the phone receipt follows Settings.
            entry = format_when(datetime.fromisoformat(str(data.get("entry_time"))), policy, local=True)
        except (TypeError, ValueError):
            entry = format_when(row.entry_time, policy)
    if data["paid"]:
        chip_key, chip_class = "chip_paid", "paid"
    elif remaining <= 0:
        chip_key, chip_class = "chip_free", "paid"
    else:
        chip_key, chip_class = "chip_due", ""
    success_display = "" if data.get("payment_stage") in ("PAID", "NO_PAYMENT_REQUIRED") else ' style="display:none"'
    display_site = escape(ticket_site_name(db))
    decimals = max(0, int(policy.get("currency_precision") or 0))
    contact = " ".join(str(policy.get("support_contacts") or "").split())
    contact_line = f'<p class="footer-note">{i18n("support_contact")}: <b>{escape(contact)}</b></p>' if contact else ""
    display_plate = escape(str(row.plate or "—"))
    display_gate = escape(str(data.get("entry_gate") or "—"))
    display_token = escape(str(token))
    snapshot = data.get("snapshot_url") or ""
    crop = data.get("crop_url") or ""
    if snapshot:
        photo_block = f'<img class="vehicle-photo" src="{escape(str(snapshot), quote=True)}" alt="">'
    else:
        photo_block = (
            f'<div class="vehicle-photo vehicle-photo-empty">{i18n("photo_missing")}'
            f'{i18n("photo_missing_hint", "small")}</div>'
        )
    crop_block = ""
    if crop:
        crop_label = i18n("plate_crop", "span", ' class="eyebrow"')
        crop_block = (
            f'<div class="crop-panel">{crop_label}'
            f'<img class="plate-crop" src="{escape(str(crop), quote=True)}" alt=""></div>'
        )
    # A badge only when the server actually compared the photo with the plate.
    matches = data.get("image_matches_plate")
    if matches is True:
        plate_badge = i18n("read_by_camera", "span", ' class="verified"')
    elif matches is False:
        plate_badge = i18n("check_plate", "span", ' class="verified warning"')
    else:
        plate_badge = ""
    image_note_class = "evidence-note warning" if matches is False else "evidence-note"
    inside_key = "still_inside" if data.get("still_inside") else "visit_done"

    if external_pay:
        method_options = (
            '<label class="method"><input type="radio" name="payment-method" value="MOBILE_MONEY" checked>'
            f'<span class="method-icon">M</span><span>{i18n("mobile", "b")}{i18n("mobile_hint", "small")}</span></label>'
        )
        if "BANK" in (data.get("pay_methods") or []):
            method_options += (
                '<label class="method"><input type="radio" name="payment-method" value="BANK">'
                f'<span class="method-icon">B</span><span>{i18n("bank", "b")}{i18n("bank_hint", "small")}</span></label>'
            )
    else:
        disabled = "" if online else " disabled"
        cls = "method" if online else "method method-disabled"
        hint_m = "demo_mobile_hint" if online else "off_hint"
        hint_c = "demo_card_hint" if online else "off_hint"
        method_options = (
            f'<label class="{cls}"><input type="radio" name="payment-method" value="MOBILE_SIMULATED" checked{disabled}>'
            f'<span class="method-icon">M</span><span>{i18n("mobile", "b")}{i18n(hint_m, "small")}</span></label>'
            f'<label class="{cls}"><input type="radio" name="payment-method" value="CARD_SIMULATED"{disabled}>'
            f'<span class="method-icon">▤</span><span>{i18n("card", "b")}{i18n(hint_c, "small")}</span></label>'
        )
    phone_field = ""
    number_label = i18n("control_number", "span", ' class="detail-label"')
    if external_pay:
        phone_field = (
            f'<div id="bank-box" class="bank-box" hidden>{number_label}'
            '<b id="bank-number"></b><p id="bank-steps"></p></div><div id="phone-box">'
            f'<label class="field-label" for="phone" data-i18n="phone">{t("phone")}</label>'
            f'<input id="phone" type="tel" inputmode="tel" autocomplete="tel" data-i18n-placeholder="phone_placeholder" '
            f'placeholder="{t("phone_placeholder")}" aria-describedby="phone-hint">'
            f'<p class="field-hint" id="phone-hint" data-i18n="phone_hint">{t("phone_hint")}</p></div>'
        )
    pay_disabled = "" if data.get("payable") and online else 'disabled style="display:none"'
    test_money = external_pay and mobile_payments.active_provider_mode() == "MOCK"
    test_banner = i18n("test_banner", "div", ' class="pin-warning test-banner"') if test_money else ""
    page_strings = json.dumps(PAY_PAGE_STRINGS, ensure_ascii=False).replace("</", "<\\/")

    html = f"""<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><title>{display_plate} · {display_site}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="theme-color" content="#0d1b34">
    <style>
      :root{{--navy:#0d1b34;--ink:#172033;--muted:#5b6a82;--line:#dbe3ef;--bg:#f1f5fa;--blue:#1f5eff;--blue-dark:#1547c7;--green:#087a3e;--green-bg:#e9f8ef;--amber:#8a5100;--amber-bg:#fff5df;--red:#b3261e}}
      *{{box-sizing:border-box}}
      body{{font:16px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:0;background:var(--bg);color:var(--ink);overflow-x:hidden}}
      .topbar{{background:var(--navy);color:#fff;border-bottom:4px solid #2f74ff}}
      .topbar-inner{{max-width:1120px;margin:0 auto;padding:16px 24px;display:flex;align-items:center;justify-content:space-between;gap:12px}}
      .brand{{display:flex;align-items:center;gap:10px;min-width:0;font-weight:750;letter-spacing:-.02em;font-size:18px}}
      .brand-logo{{width:38px;height:38px;flex:0 0 38px;border-radius:10px;background:#fff;display:grid;place-items:center;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.18)}}
      .brand-logo img{{width:100%;height:100%;object-fit:contain;transform:scale(2.2);display:block}}
      .brand-name{{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
      .top-actions{{display:flex;align-items:center;gap:12px;flex:0 0 auto}}
      .secure{{font-size:12px;color:#d7e5ff;display:flex;align-items:center;gap:6px;white-space:nowrap}}
      .secure::before{{content:"";width:8px;height:8px;border-radius:50%;background:#53d88e;box-shadow:0 0 0 4px rgba(83,216,142,.14)}}
      .lang{{font:inherit;font-size:14px;font-weight:700;color:#fff;background:transparent;border:2px solid rgba(255,255,255,.7);border-radius:99px;padding:7px 14px;min-height:40px;cursor:pointer}}
      .lang:hover,.lang:focus-visible{{background:rgba(255,255,255,.14);outline:none;border-color:#fff}}
      main{{max-width:1120px;margin:0 auto;padding:32px 24px 56px}}
      .eyebrow{{font-size:11px;letter-spacing:.12em;text-transform:uppercase;font-weight:750;color:var(--muted)}}
      .heading{{display:flex;align-items:flex-end;justify-content:space-between;gap:20px;margin-bottom:22px}}
      h1{{font-size:31px;line-height:1.1;letter-spacing:-.04em;margin:7px 0 0;color:var(--navy)}}
      .heading-copy{{max-width:650px}}
      .heading-copy p{{margin:10px 0 0;color:var(--muted)}}
      .site-label{{text-align:right;color:var(--muted);font-size:13px;max-width:240px}}
      .summary{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:15px 18px;margin-bottom:20px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}}
      .summary .plate{{font-size:22px;letter-spacing:.1em;font-weight:800;color:var(--navy)}}
      .summary-divider{{height:24px;width:1px;background:var(--line)}}
      .status{{font-size:12px;text-transform:uppercase;letter-spacing:.08em;font-weight:800;border-radius:99px;padding:5px 10px;background:var(--amber-bg);color:var(--amber)}}
      .status.paid{{color:var(--green);background:var(--green-bg)}}
      .layout{{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(340px,.9fr);gap:20px;align-items:start}}
      .card{{background:#fff;border:1px solid var(--line);border-radius:14px;box-shadow:0 4px 18px rgba(19,42,78,.04)}}
      .card-head{{padding:19px 22px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:flex-start;gap:14px}}
      .card-head h2{{font-size:17px;margin:0;color:var(--navy);letter-spacing:-.02em}}
      .card-head p{{margin:3px 0 0;color:var(--muted);font-size:13px}}
      .card-body{{padding:22px}}
      .vehicle-media{{display:grid;grid-template-columns:minmax(0,1fr) 150px;gap:12px;margin-bottom:18px}}
      .vehicle-photo{{width:100%;height:clamp(200px,24vw,250px);display:block;object-fit:cover;background:#101b2d;border-radius:10px}}
      .vehicle-photo-empty{{display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;color:#cad5e6;padding:20px;background:linear-gradient(145deg,#15243c,#263a5a)}}
      .vehicle-photo-empty small{{color:#9fb0c8;margin-top:5px}}
      .crop-panel{{border:1px solid var(--line);border-radius:10px;padding:10px;background:#fafcff;display:flex;flex-direction:column;gap:8px;min-width:0}}
      .plate-crop{{width:100%;height:75px;object-fit:contain;background:#fff;border-radius:6px}}
      .platebox{{border:1px solid var(--line);border-radius:10px;padding:14px 16px;display:flex;align-items:center;justify-content:space-between;gap:10px;background:#fbfcff}}
      .platebox .plate{{font-size:25px;letter-spacing:.12em;font-weight:850;color:var(--navy)}}
      .verified{{font-size:12px;font-weight:700;color:var(--green);background:var(--green-bg);border-radius:99px;padding:6px 9px;white-space:nowrap}}
      .verified.warning{{color:var(--amber);background:var(--amber-bg)}}
      .evidence-note{{margin:12px 0 20px;color:var(--muted);font-size:13px}}
      .evidence-note:empty{{display:none}}
      .evidence-note.warning{{color:var(--amber)}}
      .details{{display:grid;grid-template-columns:1fr 1fr;gap:15px 20px;border-top:1px solid var(--line);padding-top:18px;margin-top:16px}}
      .detail-label{{display:block;font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);font-weight:700;margin-bottom:3px}}
      .detail-value{{font-weight:650;color:var(--ink)}}
      .amount-box{{margin-top:20px;border-radius:11px;background:#f5f8fd;padding:16px;display:flex;align-items:end;justify-content:space-between;gap:12px}}
      .amount-box .due{{font-size:30px;line-height:1.1;font-weight:850;letter-spacing:-.04em;color:var(--navy)}}
      .amount-box .paid{{font-size:13px;color:var(--muted);text-align:right}}
      .notice{{border:1px solid #cfe0ff;background:#f1f6ff;color:#35527e;border-radius:10px;padding:12px 13px;font-size:14px;margin-bottom:18px}}
      .notice b{{color:var(--navy)}}
      .pin-warning{{border:2px solid var(--red);background:#fdecea;color:var(--red);border-radius:10px;padding:12px 14px;margin-bottom:16px;font-weight:800;font-size:15px;line-height:1.4}}
      .test-banner{{border-color:var(--amber);background:var(--amber-bg);color:var(--amber)}}
      .bank-box{{border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:16px;text-align:center}}
      .bank-box b{{display:block;font-size:26px;letter-spacing:.06em;color:var(--navy);user-select:all;overflow-wrap:anywhere}}
      .bank-box p{{margin:8px 0 0;font-size:14px;text-align:left}}
      [hidden]{{display:none!important}}
      .methods{{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:16px}}
      @media(max-width:480px){{.methods{{grid-template-columns:1fr}}}}
      .methods:has(.method:only-child){{grid-template-columns:1fr}}
      .method{{min-width:0;display:flex;align-items:center;gap:9px;border:1px solid var(--line);border-radius:10px;padding:12px;background:#fff;cursor:pointer;min-height:56px}}
      .method:has(input:checked){{border-color:#86a9ff;background:#f5f8ff;box-shadow:0 0 0 2px rgba(31,94,255,.09)}}
      .method:has(input:focus-visible){{outline:3px solid rgba(31,94,255,.35);outline-offset:2px}}
      .method-disabled{{opacity:.62;cursor:not-allowed}}
      .method input{{width:18px;height:18px;flex:0 0 18px;accent-color:var(--blue)}}
      .method-icon{{width:30px;height:30px;flex:0 0 30px;border-radius:8px;background:#edf2fa;display:grid;place-items:center;font-weight:850;color:var(--navy)}}
      .method b,.method small{{display:block}}
      .method b{{font-size:14px;color:var(--navy)}}
      .method small{{font-size:12px;line-height:1.35;color:var(--muted);margin-top:2px}}
      label.field-label{{display:block;font-size:13px;font-weight:700;color:var(--ink);margin:14px 0 6px}}
      .field-hint{{font-size:12px;color:var(--muted);margin:6px 0 0}}
      input{{font:inherit;font-size:18px;width:100%;padding:12px 13px;border:1px solid #b9c6d8;border-radius:9px;background:#fff;color:var(--ink);letter-spacing:.04em}}
      input:focus{{outline:3px solid rgba(31,94,255,.2);border-color:var(--blue)}}
      input[aria-invalid="true"]{{border-color:var(--red)}}
      .btn{{display:block;width:100%;min-height:52px;text-align:center;background:var(--blue);color:#fff;border:0;border-radius:10px;padding:14px 15px;margin-top:14px;font:inherit;font-weight:750;font-size:16px;cursor:pointer;transition:background .15s ease}}
      .btn:hover{{background:var(--blue-dark)}}
      .btn:focus-visible{{outline:3px solid #ffbf47;outline-offset:2px}}
      .btn:disabled{{opacity:.5;cursor:not-allowed}}
      .btn.secondary{{background:#eef2f8;color:var(--ink);text-decoration:none}}
      .btn.secondary:hover{{background:#e2e9f3}}
      #msg{{min-height:1.5em;margin:12px 0 0;font-size:14px}}
      #msg.error{{color:var(--red);font-weight:600}}
      .muted{{color:var(--muted)}}
      .ok{{color:var(--green);font-weight:700}}
      .success{{background:var(--green-bg);border:1px solid #9bd8b5;border-radius:14px;padding:21px;text-align:center;margin-bottom:20px}}
      .success h2{{color:var(--green);margin:5px 0 7px;font-size:22px}}
      .success .check{{width:48px;height:48px;margin:auto;border-radius:50%;display:grid;place-items:center;background:#c9f0d8;color:var(--green);font-size:28px;font-weight:800}}
      .success p{{margin:5px 0}}
      .kiosk-card{{margin-top:20px}}
      .kiosk-content{{display:flex;align-items:center;gap:18px}}
      img.qr{{width:142px;height:142px;flex:0 0 142px;background:#fff;padding:8px;border:1px solid var(--line);border-radius:9px}}
      .kiosk-content p{{margin:0 0 9px;color:var(--muted);font-size:14px}}
      code{{background:#eef2f8;padding:2px 6px;border-radius:4px;font-size:14px;color:var(--navy);font-weight:700;word-break:break-all}}
      .footer-note{{text-align:center;color:var(--muted);font-size:13px;margin:25px auto 0;max-width:620px}}
      @media (max-width:1120px){{
        main{{padding-left:20px;padding-right:20px}}
        .heading{{align-items:flex-start}}
        .layout{{grid-template-columns:minmax(0,1fr)}}
        #pay-mobile{{position:fixed;z-index:20;left:20px;bottom:max(12px,env(safe-area-inset-bottom));width:calc(100% - 40px);margin:0;box-shadow:0 7px 24px rgba(13,27,52,.24)}}
      }}
      @media (max-width:760px){{
        .topbar-inner,main{{padding-left:16px;padding-right:16px}}
        .topbar-inner{{padding-top:12px;padding-bottom:12px}}
        main{{padding-top:18px;padding-bottom:96px}}
        .heading{{display:block}}
        .site-label{{text-align:left;margin-top:12px}}
        h1{{font-size:27px}}
        .vehicle-media{{grid-template-columns:1fr}}
        .vehicle-photo{{height:clamp(150px,42vw,220px)}}
        .crop-panel{{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:12px}}
        .plate-crop{{height:64px}}
      }}
      @media (max-width:430px){{
        .secure{{display:none}}
        .card-head{{padding:16px}}
        .card-body{{padding:16px}}
        .summary{{padding:13px 15px;gap:7px 10px}}
        .summary-divider{{display:none}}
        .summary .plate{{font-size:20px;flex:1 0 100%}}
        .details{{gap:10px 12px}}
        .amount-box{{margin-top:14px;padding:13px}}
        .amount-box .paid{{text-align:left}}
        .kiosk-content{{align-items:stretch;flex-direction:column}}
        img.qr{{width:min(180px,100%);height:auto;align-self:center}}
      }}
      @media (prefers-reduced-motion:reduce){{*{{transition:none!important}}}}
    </style></head>
    <body><header class="topbar"><div class="topbar-inner">
      <div class="brand"><span class="brand-logo"><img src="/assets/zirp-logo.png" alt=""></span><span class="brand-name">{display_site}</span></div>
      <div class="top-actions">{i18n("secure", "span", ' class="secure"')}<button class="lang" id="lang" type="button" lang="{'en' if lang == 'sw' else 'sw'}">{t("lang_switch")}</button></div>
    </div></header>
    <main>
      <div class="heading"><div class="heading-copy">{i18n("eyebrow", "div", ' class="eyebrow"')}{i18n("title", "h1")}{i18n("subtitle", "p")}</div><div class="site-label">{i18n("receipt_link")}<br>{i18n("keep_page", "span", ' class="muted"')}</div></div>
      <div class="summary"><span class="plate">{display_plate}</span><span class="summary-divider"></span><span class="muted">{i18n("entry_gate")}: {display_gate}</span><span class="status {chip_class}" id="status" role="status" data-i18n="{chip_key}">{t(chip_key)}</span></div>
      <div class="success" id="success" role="status" aria-live="polite"{success_display}><div class="check" aria-hidden="true">✓</div><h2 id="success-title"></h2><p id="success-detail"></p><p class="ok" id="success-next"></p></div>
      <div class="layout">
        <section class="card" id="receipt-details"><div class="card-head"><div>{i18n("vehicle_visit", "h2")}{i18n("evidence", "p")}</div>{i18n("receipt", "span", ' class="eyebrow"')}</div>
          <div class="card-body">
            <div class="vehicle-media">{photo_block}{crop_block}</div>
            <div class="platebox"><span class="plate">{display_plate}</span>{plate_badge}</div>
            <p class="{image_note_class}">{escape(str(data.get("image_note") or ""))}</p>
            <div class="details">
              <div>{i18n("entry_time", "span", ' class="detail-label"')}<span class="detail-value">{escape(entry)}</span></div>
              <div>{i18n("gate", "span", ' class="detail-label"')}<span class="detail-value">{display_gate}</span></div>
              <div>{i18n("time_inside", "span", ' class="detail-label"')}<span class="detail-value" id="stay">{escape(str(data.get("duration_label") or "—"))}</span></div>
              <div>{i18n("visit_state", "span", ' class="detail-label"')}<span class="detail-value" id="inside-state" data-i18n="{inside_key}">{t(inside_key)}</span></div>
            </div>
            <div class="amount-box"><div>{i18n("amount_due", "span", ' class="detail-label"')}<div class="due" id="due">{currency} {remaining:,.{decimals}f}</div></div><div class="paid" id="paid-of"></div></div>
          </div>
        </section>
        <section class="card" id="pay-card"><div class="card-head"><div>{i18n("pay_title", "h2")}{i18n("pay_sub", "p")}</div></div>
          <div class="card-body">
            <div class="notice">{i18n("check_first", "b")} {i18n("check_first_body")}</div>
            {i18n("pin_warning", "div", ' class="pin-warning" role="note"')}{test_banner}
            <div class="methods" role="radiogroup">{method_options}</div>
            {phone_field}
            <button class="btn" id="pay-mobile" type="button" {pay_disabled}></button>
            <p id="msg" class="muted" role="status" aria-live="polite"></p>
            {i18n("cash_hint", "p", ' class="muted" style="font-size:13px;margin:12px 0 0"')}
          </div>
        </section>
      </div>
      <section class="card kiosk-card" id="kiosk"><div class="card-head"><div>{i18n("kiosk_title", "h2")}{i18n("kiosk_sub", "p")}</div>{i18n("other_ways", "span", ' class="eyebrow"')}</div><div class="card-body kiosk-content"><img class="qr" src="/p/{display_token}/qr.png" alt=""><div><p>{i18n("kiosk_body_1")} <code>{display_token}</code></p>{i18n("kiosk_body_2", "p")}<a class="btn secondary" href="#pay-card" data-i18n="back_to_pay">{t("back_to_pay")}</a></div></div></section>
      {contact_line}
      {i18n("footer", "p", ' class="footer-note"')}
    <script>
      const STRINGS = {page_strings};
      let lang = {json.dumps(lang)};
      const token = {json.dumps(str(token))};
      const externalPay = {'true' if external_pay else 'false'};
      const testMoney = {'true' if test_money else 'false'};
      let last = {json.dumps({k: data.get(k) for k in ("currency", "amount_remaining", "amount_paid", "amount_due", "paid", "payable", "online_payment_available", "payment_stage", "can_exit", "still_inside")}, default=str)};
      let msgState = null;   // [key, className] so the message follows a language switch
      const $ = id => document.getElementById(id);
      const payBtn = $("pay-mobile"), phoneInput = $("phone"), msg = $("msg");
      const t = (key, vars) => String((STRINGS[lang] || STRINGS.en)[key] || STRINGS.en[key] || key)
        .replace(/\\{{(\\w+)\\}}/g, (_, k) => (vars && vars[k] != null) ? vars[k] : "");
      const money = (cur, n) => cur + " " + (Number(n) || 0).toLocaleString("en-US", {{minimumFractionDigits: {decimals}, maximumFractionDigits: {decimals}}});
      function selectedMethod() {{ return document.querySelector('input[name="payment-method"]:checked')?.value || "MOBILE_SIMULATED"; }}
      function say(key, cls) {{ msgState = key ? [key, cls || "muted"] : null; msg.textContent = key ? t(key) : ""; msg.className = key ? (cls || "muted") : "muted"; }}
      function sayText(text, cls) {{ msgState = null; msg.textContent = text; msg.className = cls || "error"; }}
      function apiError(data, fallbackKey) {{
        const d = data && (data.detail ?? data.error);
        if (d && typeof d === "object") return d.message || d.code || t(fallbackKey);
        return d ? String(d) : t(fallbackKey);
      }}
      /** Tanzanian mobile number as 2557XXXXXXXX, or null. Same rule as the portal. */
      function tzPhone(raw) {{
        let n = String(raw || "").replace(/[^\\d+]/g, "").replace(/^\\+/, "");
        if (n.startsWith("255")) n = n.slice(3);
        if (n.startsWith("0")) n = n.slice(1);
        return /^[67]\\d{{8}}$/.test(n) ? "255" + n : null;
      }}
      const bankIntent = d => d.intent && d.intent.status === "PENDING" && d.intent.method === "BANK" && d.intent.control_number ? d.intent : null;
      function render() {{
        const d = last, cur = d.currency || "TZS";
        $("due").textContent = money(cur, d.amount_remaining);
        $("paid-of").textContent = t("paid_of", {{paid: money(cur, d.amount_paid), due: money(cur, d.amount_due)}});
        const amount = money(cur, d.amount_remaining);
        payBtn.textContent = !d.online_payment_available ? t("btn_off")
          : selectedMethod() === "BANK" ? t("btn_bank", {{amount}})
          : externalPay ? t("btn_send", {{amount}})
          : t(selectedMethod() === "CARD_SIMULATED" ? "btn_sim_card" : "btn_sim_mobile", {{amount}});
        // Nothing to press when mobile money is off: the message says so, and on phones the
        // button floats over the page.
        payBtn.style.display = d.payable && d.online_payment_available ? "block" : "none";
        if (externalPay) {{
          const bank = selectedMethod() === "BANK", open = bankIntent(d);
          const current = open && Number(open.amount) === Number(d.amount_remaining);
          $("phone-box").hidden = bank;
          $("bank-box").hidden = !(bank && open);
          if (bank && open) {{
            $("bank-number").textContent = open.control_number;
            $("bank-steps").textContent = !current ? t("bank_changed") : testMoney ? t("bank_test_steps") : t("bank_steps", {{amount: money(cur, open.amount)}});
            if (current) payBtn.style.display = "none";
          }}
        }}
        const status = $("status");
        const chip = d.paid ? "chip_paid" : (Number(d.amount_remaining) <= 0 ? "chip_free" : "chip_due");
        status.dataset.i18n = chip; status.textContent = t(chip);
        status.className = "status" + (chip === "chip_due" ? "" : " paid");
        const inside = $("inside-state");
        if (d.still_inside != null) {{ inside.dataset.i18n = d.still_inside ? "still_inside" : "visit_done"; inside.textContent = t(inside.dataset.i18n); }}
        const success = $("success");
        if (d.payment_stage === "PAID") {{
          success.style.display = "block";
          $("success-title").textContent = t("success_title");
          $("success-detail").textContent = t("paid_amount", {{amount: money(cur, d.amount_paid)}});
          $("success-next").textContent = d.can_exit ? t("go_exit") : t("follow_exit");
        }} else if (d.payment_stage === "NO_PAYMENT_REQUIRED") {{
          success.style.display = "block";
          $("success-title").textContent = t("no_fee_title");
          $("success-detail").textContent = t("no_fee_body");
          $("success-next").textContent = d.can_exit ? t("go_exit") : t("keep_receipt");
        }} else {{
          success.style.display = "none";
        }}
        if (msgState) msg.textContent = t(msgState[0]);
      }}
      function applyLanguage(next) {{
        lang = STRINGS[next] ? next : "en";
        document.documentElement.lang = lang;
        document.querySelectorAll("[data-i18n]").forEach(el => {{ el.textContent = t(el.dataset.i18n); }});
        document.querySelectorAll("[data-i18n-placeholder]").forEach(el => {{ el.placeholder = t(el.dataset.i18nPlaceholder); }});
        const btn = $("lang");
        btn.textContent = t("lang_switch");
        btn.lang = lang === "sw" ? "en" : "sw";
        render();
      }}
      $("lang").addEventListener("click", () => {{
        const next = lang === "sw" ? "en" : "sw";
        try {{ localStorage.setItem("zirp.lang", next); }} catch (_) {{}}
        applyLanguage(next);
      }});
      document.querySelectorAll('input[name="payment-method"]').forEach(input => input.addEventListener("change", render));
      const statusUrl = externalPay
        ? "/api/public/payment-status/" + encodeURIComponent(token)
        : "/p/" + encodeURIComponent(token) + "/status";
      let pendingSince = 0, offline = false;
      async function refresh() {{
        let data;
        try {{
          const res = await fetch(statusUrl, {{cache: "no-store"}});
          if (!res.ok) return;
          data = await res.json();
        }} catch (_) {{
          if (!offline) {{ offline = true; say("offline", "error"); }}
          return;
        }}
        if (offline) {{ offline = false; say(null); }}
        if (!last.intent && bankIntent(data)) {{          // reopened page: show the number again
          const choice = document.querySelector('input[name="payment-method"][value="BANK"]');
          if (choice && !pendingSince) choice.checked = true;
        }}
        last = data;
        render();
        const intent = data.intent || null;
        const waiting = externalPay && intent && intent.status === "PENDING" && intent.method !== "BANK" && !data.paid;
        payBtn.disabled = !data.payable || !data.online_payment_available || waiting;
        if (!data.payable) {{
          if (data.pay_blocked_reason) sayText(data.pay_blocked_reason, "muted");
          else say(data.paid ? "paid_exit" : "nothing", data.paid ? "ok" : "muted");
        }} else if (!data.online_payment_available) {{
          say("unavailable", "muted");
        }} else if (waiting) {{
          say("approve", "muted");
        }} else if (externalPay && intent && ["FAILED", "EXPIRED", "BLOCKED", "MISMATCH"].includes(intent.status) && pendingSince) {{
          say(intent.status === "MISMATCH" ? "mismatch" : "failed", "error");
          pendingSince = 0;
        }}
      }}
      payBtn.addEventListener("click", async () => {{
        let phone = null;
        const bank = externalPay && selectedMethod() === "BANK";
        if (externalPay && !bank) {{
          phone = tzPhone(phoneInput && phoneInput.value);
          phoneInput.setAttribute("aria-invalid", phone ? "false" : "true");
          if (!phone) {{ say(phoneInput.value.trim() ? "phone_invalid" : "enter_phone", "error"); phoneInput.focus(); return; }}
        }}
        payBtn.disabled = true;
        try {{
          let res, data;
          if (externalPay) {{
            say(bank ? "making_number" : "sending");
            res = await fetch("/api/public/payment-intents", {{
              method: "POST", headers: {{"Content-Type": "application/json"}},
              body: JSON.stringify(bank ? {{token: token, method: "BANK"}} : {{token: token, phone: phone}}),
            }});
            data = await res.json().catch(() => ({{}}));
            if (!res.ok) {{ sayText(apiError(data, "start_failed")); payBtn.disabled = false; return; }}
            if (data.already_paid) say("already_paid", "ok");
            else {{ pendingSince = Date.now(); say(bank ? null : "approve"); }}
          }} else {{
            say("confirming");
            res = await fetch("/p/" + encodeURIComponent(token) + "/pay", {{
              method: "POST", headers: {{"Content-Type": "application/json"}},
              body: JSON.stringify({{method: selectedMethod()}}),
            }});
            data = await res.json().catch(() => ({{}}));
            if (!res.ok) {{ sayText(apiError(data, "start_failed")); payBtn.disabled = false; return; }}
            say(data.already_paid ? "already_paid" : "recorded", "ok");
          }}
          await refresh();
        }} catch (_) {{
          say("offline", "error");
          payBtn.disabled = false;
        }}
      }});
      let saved = null;
      try {{ saved = localStorage.getItem("zirp.lang"); }} catch (_) {{}}
      if (saved && saved !== lang && !new URLSearchParams(location.search).has("lang")) applyLanguage(saved); else render();
      refresh();
      setInterval(refresh, externalPay ? 3000 : 5000);
    </script>
    </main></body></html>"""
    return HTMLResponse(html, headers={**privacy_headers(), **PAY_PAGE_SECURITY_HEADERS})


# The built-in pay page loads nothing from other sites. Its script and styles
# are inline (one self-contained file), so those two need 'unsafe-inline';
# everything else is locked to this origin and the page cannot be framed.
PAY_PAGE_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'self'; object-src 'none'"
    ),
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


def public_receipt_status(token: str, db: Session = Depends(get_db)):
    from app.services.public_pay import public_session_payload, session_by_public_token
    from app.services.public_ingress import privacy_headers

    row = session_by_public_token(db, token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    return JSONResponse(public_session_payload(db, row), headers=privacy_headers())


def public_receipt_short_link(token: str, db: Session = Depends(get_db)):
    """Open the canonical receipt QR path in the public Driver page."""
    from app.services.public_pay import session_by_public_token
    from app.services.public_ingress import privacy_headers

    if not session_by_public_token(db, token):
        raise HTTPException(404, "Receipt not found")
    return RedirectResponse(f"/p/{token}", headers=privacy_headers(), status_code=307)


async def public_receipt_pay(token: str, payload: PaymentConfirm = PaymentConfirm(method="MOBILE_SIMULATED"), db: Session = Depends(get_db)):
    """Phone payment from the receipt QR page.

    Uses the simulated provider until a live mobile-money aggregator is wired.
    Kiosk cash must use the authenticated kiosk endpoint instead.
    """
    from app.services.public_pay import pay_public_session, session_by_public_token
    from app.services.public_ingress import privacy_headers

    row = await run_db(session_by_public_token, db, token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    method = (payload.method or "MOBILE_SIMULATED").strip().upper()
    if method in {"KIOSK_CASH", "CASH", "KIOSK"}:
        raise HTTPException(401, "Kiosk cash requires a signed-in operator. Open Sessions and pay there, or POST /p/{token}/kiosk-pay.")
    from app.services import mobile_payments

    if mobile_payments.active_mobile_provider_id() in mobile_payments.external_provider_ids():
        # A real aggregator is configured: the instant simulated path must not
        # be reachable from a browser. Money only moves via payment intents.
        raise HTTPException(409, "Mobile payments use POST /api/public/payment-intents on this site.")
    try:
        result = await pay_public_session(db, row, method=method, amount=payload.amount)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        # A public page: log the cause, never show internals to the phone.
        log.exception("public receipt payment failed session_id=%s", row.id)
        raise HTTPException(502, "The payment could not be completed. Please try again or pay at the kiosk.") from exc
    return JSONResponse(result, headers=privacy_headers())


# ---------------------------------------------------------------------------
# Narrow public payment surface (tunnel-exposed). Everything else stays LAN.
# ---------------------------------------------------------------------------


async def public_payment_intent(payload: PublicPaymentIntentRequest, db: Session = Depends(get_db)):
    """Start a mobile-money collection, or give a bank control number, for a receipt token.

    Creates a PENDING PaymentIntent and asks the provider to push a USSD
    prompt. Nothing is marked paid here; verification happens server-side.
    """
    from app.services import mobile_payments
    from app.services.public_pay import session_by_public_token
    from app.services.public_ingress import privacy_headers

    row = await run_db(session_by_public_token, db, payload.token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    provider_id = mobile_payments.active_mobile_provider_id()       # the site's choice, never the caller's
    if (payload.provider or provider_id).strip().lower() != provider_id:
        raise HTTPException(409, "This payment provider is not active on this site.")
    if provider_id not in mobile_payments.external_provider_ids():
        raise HTTPException(409, "No external mobile-money provider is active on this site.")
    import math

    from app.services.payment_prompt_guard import PaymentPromptCooldown

    try:
        if (payload.method or "").strip().upper() == mobile_payments.BANK:
            result = await mobile_payments.start_bank_payment(db, row)
        else:
            result = await mobile_payments.start_mobile_payment(
                db, row, phone=payload.phone, provider_id=provider_id, network=payload.network, amount=payload.amount,
            )
    except PaymentPromptCooldown as exc:
        seconds = str(int(math.ceil(exc.retry_after)))
        return JSONResponse(
            status_code=429,
            content={"ok": False, "detail": str(exc), "retry_after_seconds": int(seconds)},
            headers={**privacy_headers(), "Retry-After": seconds},
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not result.get("ok"):
        return JSONResponse(status_code=503, content={**result, "token": row.public_token}, headers=privacy_headers())
    return JSONResponse({**result, "token": row.public_token}, headers=privacy_headers())


def public_payment_status(token: str, db: Session = Depends(get_db)):
    """Read-only status for the phone page: session paid state + latest intent."""
    from app.services import mobile_payments
    from app.services.public_pay import public_session_payload, session_by_public_token
    from app.services.public_ingress import privacy_headers

    row = session_by_public_token(db, token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    body = public_session_payload(db, row)
    latest = mobile_payments.latest_intent_for_session(db, row.id)
    body["intent"] = mobile_payments.intent_dict(latest) if latest else None
    body["mobile_provider"] = mobile_payments.active_mobile_provider_id()
    # MOCK / LIVE / SIMULATED: the phone page shows "test payment" unless LIVE.
    body["payment_mode"] = mobile_payments.active_provider_mode()
    return JSONResponse(body, headers=privacy_headers())


async def payment_provider_webhook(provider_id: str, request: Request, db: Session = Depends(get_db)):
    """Authenticated provider callback. Never opens a barrier; never trusts the body for money."""
    from app.services import mobile_payments

    if provider_id not in mobile_payments.external_provider_ids():
        raise HTTPException(404, "Unknown provider")
    raw = await request.body()
    status, body = await mobile_payments.handle_webhook(
        db, provider_id, raw_body=raw, headers={k.lower(): v for k, v in request.headers.items()},
    )
    return JSONResponse(status_code=status, content=body)


def payments_health_ep(db: Session = Depends(get_db), _: User = Depends(require_any("payments.view", "fees.view", "kiosk.use"))):
    from app.services import mobile_payments
    from app.services.public_ingress import describe as ingress_describe

    return {**mobile_payments.payments_health(db), "public_ingress": ingress_describe()}


async def payments_reconcile_ep(db: Session = Depends(get_db), _: User = Depends(require_any("payments.view", "payments.create"))):
    """Operator-triggered reconciliation (same code path as the background job)."""
    from app.services import mobile_payments

    return await mobile_payments.reconcile_pending(db=db)


async def kiosk_receipt_pay(
    token: str,
    payload: PaymentConfirm = PaymentConfirm(method="KIOSK_CASH"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("payments.create", "kiosk.use", "simulation.run")),
):
    """Operator confirms cash after scanning the receipt QR at the kiosk."""
    from app.services.public_pay import pay_public_session, session_by_public_token

    def _prepare():
        _rt._refuse_cash_on_unattended_kiosk(db, user)
        return session_by_public_token(db, token)

    row = await run_db(_prepare)
    if not row:
        raise HTTPException(404, "Receipt not found")
    try:
        result = await pay_public_session(
            db, row, method=_rt._operator_payment_method(payload.method), amount=payload.amount, operator_id=user.id,
            audience="operator", request_id=payload.request_id,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    await run_db(_rt.write_audit, db, user, "payments.create", "parking_session", str(row.id), f"kiosk QR {row.plate}")
    return result




@router.post("/exit/qr-scan")
async def exit_qr_scan(
    payload: ExitQrScanRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require("gates.open")),
):
    """Authenticated QR fallback for an exit lane.

    The same entry-receipt QR resolves the existing site session and enters the
    same ExitLaneController used by plate recognition. This route never creates
    a parallel exit/payment path.
    """
    from uuid import uuid4
    from app.application.exit_lane import ExitLaneController
    from app.application.entry_lane import policy_from_parking_settings

    def _prepare():
        gate = _rt._gate_for_node(db, int(payload.gate_id), action="exit-qr-scan")
        if not gate.enabled:
            raise HTTPException(404, "Exit gate not found or disabled")
        camera = _rt._camera_for_node(db, int(payload.camera_id), action="exit-qr-scan") if payload.camera_id else None
        if camera is not None and camera.gate_id not in {None, gate.id}:
            raise HTTPException(409, "Camera is assigned to a different gate")
        site_id = int(payload.site_id or gate.site_id or DEFAULT_SITE_ID)
        if int(gate.site_id or DEFAULT_SITE_ID) != site_id:
            raise HTTPException(409, "Gate does not belong to the requested site")
        return gate, camera, site_id, policy_from_parking_settings(_rt.parking_settings(db))

    gate, camera, site_id, policy = await run_db(_prepare)
    out = await ExitLaneController().submit_qr(
        db,
        raw_scan=payload.raw_scan,
        event_id=f"qr-{uuid4().hex}",
        site_id=site_id,
        gate=gate,
        camera=camera,
        lane_id=payload.lane_id or (camera.lane_id if camera else None),
        policy=policy,
        source="operator-qr",
    )
    await run_db(
        _rt.write_audit,
        db, user, "exit.qr_scan", "parking_session",
        str((out.get("session") or {}).get("id") or ""),
        # The end is counted by the Manager view (figures.ticket_exits).
        f"gate={gate.id} result={out.get('reason')} opened={'yes' if out.get('barrier_opened') else 'no'}",
    )
    if not out.get("ok") and out.get("reason") in {"invalid_qr", "no_session"}:
        raise HTTPException(404, out.get("message") or "No active session for that QR")
    if not out.get("ok") and out.get("reason") in {"gate_unavailable", "gate_unassigned"}:
        raise HTTPException(503, out.get("message") or "Exit barrier unavailable")
    return out

@router.get("/sessions/by-token/{token}")
def session_by_token(token: str, db: Session = Depends(get_db), _: User = Depends(require_any("sessions.view", "fees.view", "kiosk.use", "payments.create"))):
    from app.services.public_pay import public_session_payload, session_by_public_token

    row = session_by_public_token(db, token)
    if not row:
        raise HTTPException(404, "No session for that receipt code")
    return public_session_payload(db, row, audience="operator")


@router.get("/sessions/lookup")
def lookup_session(q: str = "", db: Session = Depends(get_db), _: User = Depends(require_any("sessions.view", "fees.view", "kiosk.use", "payments.create"))):
    """Find a visit from a scanned QR, a receipt link, or a number plate."""
    from app.services.kiosk_lookup import find_session
    from app.services.public_pay import public_session_payload

    row = find_session(db, q)
    if not row:
        raise HTTPException(404, "No visit matches that QR code or plate")
    return public_session_payload(db, row, audience="operator")


@router.get("/sessions/near-matches")
def session_near_matches(plate: str = "", db: Session = Depends(get_db), _: User = Depends(require_any("sessions.view", "fees.view", "kiosk.use", "payments.create"))):
    """Open visits with a plate close to *plate*: an operator "did you mean" list.

    Read-only. Choosing one only loads that visit; it never opens a barrier.
    """
    from app.services.kiosk_lookup import near_matches

    return near_matches(db, plate)


STAFF_PHOTO_PERMISSIONS = {"cameras.view", "kiosk.use", "kiosk.lookup", "sessions.view"}


def _staff_may_see_photos(db: Session, request: Request | None) -> bool:
    from app.security import optional_media_user

    if request is None:
        return False
    user = optional_media_user(db, request)
    if user is None:
        return False
    perms = _rt.user_permissions(user)
    return "*" in perms or bool(perms & STAFF_PHOTO_PERMISSIONS)


def _session_image(db: Session, token: str, kind: str, request: Request | None = None):
    from app.services.kiosk_lookup import capture_for_session
    from app.services.preview import media_path
    from app.services.public_pay import session_by_public_token
    from app.services.public_ingress import privacy_headers
    from app.services.receipt_privacy import PHOTO_BLURRED, blurred_jpeg, public_image_allowed, public_photo_mode

    row = session_by_public_token(db, token)
    if not row:
        raise HTTPException(404, "Receipt not found")
    staff = _staff_may_see_photos(db, request)
    if not staff and not public_image_allowed(kind):
        # Same answer as "no photo" so the receipt link does not reveal more.
        raise HTTPException(404, "No photo for this visit")
    # Resolve the exact capture used to build the presentation. Never fall
    # back to the latest plate/camera capture: repeated visits may share both.
    capture = capture_for_session(db, row)
    stored = (capture.snapshot_path if kind == "snapshot" else capture.crop_path) if capture else ""
    if not stored or "/" not in stored.replace("\\", "/"):
        raise HTTPException(404, "No photo for this visit")
    folder, name = str(stored).replace("\\", "/").split("/", 1)
    path = media_path(folder, name)
    if path is None:
        raise HTTPException(404, "No photo for this visit")
    if not staff and public_photo_mode() == PHOTO_BLURRED:
        try:
            return Response(content=blurred_jpeg(path), media_type="image/jpeg", headers=privacy_headers())
        except Exception:
            log.exception("could not blur receipt photo session_id=%s", row.id)
            raise HTTPException(404, "No photo for this visit")
    return FileResponse(path, media_type="image/jpeg", headers=privacy_headers())


def public_snapshot(token: str, request: Request, db: Session = Depends(get_db)):
    return _session_image(db, token, "snapshot", request)


def public_crop(token: str, request: Request, db: Session = Depends(get_db)):
    return _session_image(db, token, "crop", request)


def public_receipt_qr(token: str, db: Session = Depends(get_db)):
    row = db.scalar(select(Receipt).where(Receipt.public_token == token).order_by(Receipt.id.desc()).limit(1))
    from app.services.public_ingress import privacy_headers
    path = Path(row.qr_path) if row and row.qr_path else None
    if path:
        root = settings.media_dir.joinpath("receipts").resolve()
        candidate = path if path.is_absolute() else settings.media_dir.joinpath(path)
        try:
            safe_path = candidate.resolve()
        except OSError:
            safe_path = None
        if safe_path and safe_path.is_relative_to(root) and safe_path.exists():
            return FileResponse(safe_path, media_type="image/png", headers=privacy_headers())
    from app.domain.receipt_engine import session_qr_payload
    from app.services.receipts import _qr_png, resolve_public_base_url
    png = _qr_png(session_qr_payload(token, base_url=resolve_public_base_url(db)))
    if not png:
        raise HTTPException(404, "QR not available")
    return Response(content=png, media_type="image/png", headers=privacy_headers())
