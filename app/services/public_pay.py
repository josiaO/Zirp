"""Public receipt payment page helpers (QR → phone pay or kiosk scan)."""

from __future__ import annotations

from app.infrastructure.payments.ledger import cash_settlement_key

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.infrastructure.payments import payment_provider_for, record_succeeded_payment, transaction_dict
from app.models import ParkingSession
from app.services.simulation import quote_session
from app.services.session_presentation import session_presentation


def session_by_public_token(db: Session, token: str) -> ParkingSession | None:
    from app.services.kiosk_lookup import extract_receipt_token

    token = extract_receipt_token(token)
    if not token:
        return None
    return db.scalar(select(ParkingSession).where(ParkingSession.public_token == token))


def public_session_payload(db: Session, row: ParkingSession, *, audience: str = "driver") -> dict:
    """Return the shared presentation projection for Driver or kiosk use."""
    body = session_presentation(db, row, audience=audience)
    remaining = float(body["amount_remaining"])
    payable = remaining > 0.0001
    from app.services.mobile_payments import BANK, active_mobile_provider_id, bank_payment_offered, external_provider_ids

    mobile_provider = active_mobile_provider_id()
    if mobile_provider in external_provider_ids():
        pay_methods = ["MOBILE_MONEY", *([BANK] if bank_payment_offered() else []), "KIOSK_CASH"]
        pay_endpoint = "/api/public/payment-intents"
    else:
        from app.config import settings
        pay_methods = ["KIOSK_CASH"]
        pay_endpoint = ""
        if settings.allow_public_simulated_payments:
            pay_methods.insert(0, "MOBILE_SIMULATED")
            pay_endpoint = f"/p/{row.public_token}/pay"
    body.update({
        "mobile_provider": mobile_provider,
        "pay_endpoint": pay_endpoint,
        "online_payment_available": bool(pay_endpoint),
        "pay_methods": pay_methods if payable else [],
    })
    if audience != "operator":
        body.pop("image_plate", None)
        body.pop("image_matches_plate", None)
        body.pop("parker_kind", None)
    return body


async def pay_public_session(
    db: Session,
    row: ParkingSession,
    *,
    method: str = "MOBILE_SIMULATED",
    amount: float | None = None,
    operator_id: int | None = None,
    audience: str = "driver",
    request_id: str | None = None,
) -> dict:
    """Settle via simulated mobile or kiosk ledger path.

    Cash: ``amount`` is what the operator received. The visit is credited at
    most what it owes and the rest is reported as ``change_due`` (and kept on
    the ledger row), so the books never show less than was taken.
    ``request_id`` makes a retried partial payment the same payment.

    Real mobile-money aggregators must replace SimulatedPaymentProvider with a
    webhook that calls record_succeeded_payment only after verification.
    """
    from app.infrastructure.payments.ledger import reopen_after_grace

    reopen_after_grace(db, row)
    quote_session(db, row)
    due = float(row.amount_due or 0)
    paid = float(row.amount_paid or 0)
    remaining = max(0.0, due - paid)
    if remaining <= 0.0001:
        return {"ok": True, "already_paid": True, **public_session_payload(db, row, audience=audience)}

    method = (method or "MOBILE_SIMULATED").strip().upper()
    tendered = float(amount) if amount is not None else remaining
    if tendered <= 0:
        raise ValueError("Nothing to pay")
    pay_amount = min(tendered, remaining)
    change_due = round(max(0.0, tendered - pay_amount), 2)

    if method in {"MOBILE_SIMULATED", "MOBILE_MONEY", "SIMULATED", "CARD_SIMULATED"}:
        from app.config import settings
        if not settings.allow_public_simulated_payments:
            raise PermissionError("Public simulated payments are disabled")
        ledger_method = "CARD_SIMULATED" if method == "CARD_SIMULATED" else "MOBILE_SIMULATED"
        provider = payment_provider_for("simulated")
        intent = await provider.create_intent({
            "session_id": row.id,
            "amount": pay_amount,
            "currency": row.currency or "TZS",
            "method": ledger_method,
            "token": row.public_token,
        })
        pending = await provider.initiate_collection(intent)
        verified = await provider.verify_callback({**pending, "token": row.public_token})
        if not verified.get("verified"):
            raise RuntimeError("Mobile payment was not verified")
        recorded = record_succeeded_payment(
            db,
            row,
            amount=pay_amount,
            method=ledger_method,
            provider_id="simulated",
            operator_id=operator_id,
            idempotency_key=f"session:{row.id}:{ledger_method.lower()}:{pay_amount:.2f}",
        )
        return {
            "ok": True,
            "method": ledger_method,
            "transaction": transaction_dict(recorded["transaction"]),
            "duplicate": recorded["duplicate"],
            **public_session_payload(db, recorded["session"], audience=audience),
        }

    if method in {"KIOSK_CASH", "CASH", "KIOSK"}:
        if operator_id is None:
            raise PermissionError("Kiosk cash requires a signed-in operator")
        key = (f"session:{int(row.id)}:cash:req:{request_id}" if request_id
               else cash_settlement_key(row.id, paid, pay_amount))
        recorded = record_succeeded_payment(
            db,
            row,
            amount=pay_amount,
            method="KIOSK_CASH",
            provider_id="kiosk_manual",
            operator_id=operator_id,
            idempotency_key=key,
            extra={"tendered": tendered, "change_due": change_due},
        )
        txn = recorded["transaction"]
        return {
            "ok": True,
            "method": "KIOSK_CASH",
            "transaction": transaction_dict(txn),
            "change_due": float((txn.extra or {}).get("change_due") or 0),
            "duplicate": recorded["duplicate"],
            **public_session_payload(db, recorded["session"], audience=audience),
        }

    raise ValueError(f"Unsupported pay method: {method}")
