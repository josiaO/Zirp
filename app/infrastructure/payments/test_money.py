"""Test money: the whole payment flow on this server, with nobody charged.

The driver's page, the waiting, the ledger and the exit work as with real
money, but nothing leaves this computer: no ClickPesa, no internet, no prompt
on a phone. What it confirms is marked as a test and left out of every total.
It confirms only while test money is the chosen provider.
"""

from __future__ import annotations

import re
import secrets
import time
from decimal import Decimal
from typing import Any

from app.config import settings
from app.infrastructure.payments.common import amount_string, normalize_msisdn, to_decimal

PHONE_SECONDS = 5.0
BANK_SECONDS = 20.0         # time to look at the control number
# What was asked for is in the reference, so a restart forgets nothing.
_REFERENCE = re.compile(r"TEST([MB])([A-Z]{3})(\d+)T(\d+)R\d{12}")


class TestMoneyProvider:
    id = "test"
    method = "MOBILE_MONEY"
    __test__ = False        # not a pytest class

    def mode(self) -> str:
        return "MOCK"

    def chosen(self) -> bool:
        return str(settings.payments_mobile_provider or "").strip().lower() == self.id

    def offers_bank(self) -> bool:
        return self.chosen()

    def health(self) -> dict[str, Any]:
        return {"provider_id": self.id, "mode": "MOCK", "real_money": False, "configured": True, "available": self.chosen(),
                "reason": "" if self.chosen() else "Test money is not chosen", "checksum_configured": True}

    def seconds(self, reference: str) -> float:
        return BANK_SECONDS if reference.startswith("TESTB") else PHONE_SECONDS

    def _reference(self, kind: str, amount: Decimal, currency: str) -> str:
        return f"TEST{kind}{currency}{int(amount * 100)}T{int(time.time())}R{secrets.randbelow(10**12):012d}"

    async def create_intent(self, request: dict[str, Any]) -> dict[str, Any]:
        currency, amount = (request.get("currency") or "TZS").upper(), to_decimal(request.get("amount"))
        if amount <= 0:
            raise ValueError("amount must be positive")
        phone = normalize_msisdn(str(request.get("phone") or ""))
        return {"status": "CREATED", "provider_id": self.id, "method": self.method, "tx_ref": self._reference("M", amount, currency),
                "amount": amount_string(amount, currency), "currency": currency, "phone": phone}

    async def initiate_collection(self, intent: dict[str, Any]) -> dict[str, Any]:
        if not self.chosen():
            return {"status": "BLOCKED", "provider_id": self.id, "error": "Test money is not chosen", "tx_ref": intent["tx_ref"]}
        return {"status": "PENDING", "provider_id": self.id, "tx_ref": intent["tx_ref"], "provider_status": "TEST"}

    async def create_control_number(self, request: dict[str, Any]) -> dict[str, Any]:
        if not self.chosen():
            return {"status": "BLOCKED", "error": "Test money is not chosen"}
        return {"status": "PENDING", "control_number": request["tx_ref"][-12:], "provider_status": "TEST"}

    def bank_reference(self, amount: Decimal, currency: str) -> str:
        return self._reference("B", amount, currency)

    async def close_control_number(self, number: str) -> bool:
        return True

    async def verify_callback(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"verified": False, "error": "test money has no webhook"}

    async def query_status(self, provider_ref: str) -> dict[str, Any]:
        found = _REFERENCE.fullmatch(str(provider_ref or ""))
        base = {"provider_id": self.id, "tx_ref": provider_ref}
        if found is None or not self.chosen():
            return {**base, "status": "FAILED", "provider_status": "TEST", "error": "Test money was switched off"}
        if time.time() - int(found[4]) < self.seconds(found[0]):
            return {**base, "status": "PENDING", "provider_status": "TEST"}
        return {**base, "status": "SUCCEEDED", "provider_status": "TEST", "provider_transaction_id": provider_ref,
                "amount": str(Decimal(found[3]) / 100), "currency": found[2]}
