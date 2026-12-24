# Payment system: current state

Status: investigation, December 2026. Describes the code as it was on the
`production-readiness` branch before the Android kiosk work. Nothing here is a
proposal; proposals are in the other documents in this folder.

**Since then (roadmap Phase 1):** limitations 1–6 below are addressed. Cash
from a validator kiosk now has its own device protocol (`/kiosk/v1`, see
`payment-api-contracts.md`); desk cash takes a `request_id` and reports change
instead of clamping; Android cash devices have a narrower role and report
health and version. Limitations 7–9 (LAN TLS, mobile refunds, booked
reversals) remain.

## Summary

Zirp already has **one payment domain and one ledger**. Cash and mobile money
both end in `record_succeeded_payment()` in
`app/infrastructure/payments/ledger.py`, which writes an immutable
`PaymentTransaction` row. A session's paid state is always recomputed from the
SUCCEEDED rows; the exit lane reads the same ledger at decision time.

The mobile-money path (ClickPesa) is a full provider state machine:
PENDING intent → verified webhook or reconciliation → server-side status query
→ amount/currency/reference check → credit exactly once.

The cash path is a **single operator confirmation**: a signed-in person says
"I have the money" and the server records the remaining balance. It has no
notion of a cash device, of individual notes, or of a collection that is in
progress. That is correct for a staffed desk and is the main gap for a
validator-driven Android kiosk.

## Components and how they run

| Component | Technology | Runs as | Code |
|---|---|---|---|
| Site Service | FastAPI (Python 3.11) | Windows service `SmartParkSiteService` | `app/api/`, `app/services/` |
| Media service | Python + MediaMTX | `SmartParkMediaService` | `app/services/media_gateway*`, `app/services/mediamtx*` |
| Recognition worker | Python, FastALPR | `SmartParkRecognitionWorker` | `app/recognition_worker/` |
| HVX SDK host | 32-bit Python | `SmartParkHvxHost` | `tools/` |
| Portal (back office, driver pay page) | Next.js | `SmartParkPortal` | `portal/` |
| Shared cache | Redis on 127.0.0.1 | `SmartParkCache` | `app/services/shared_cache.py` |
| Mock ClickPesa (test only) | Python | `SmartParkMockPayments` | `packaging/installer/bin/zirpctl.ps1` |
| Operator desktop | PySide6 + embedded web pages | user process | `app/desktop/`, `app/web/assets/` |
| Current payment kiosk | the operator desktop in kiosk mode | `Zirp-Kiosk.ps1` runner under the kiosk account | `app/web/assets/pages/30_kiosk.js` |
| PostgreSQL | PostgreSQL | Windows service | `app/models/`, `app/migrations/` |

Services are installed and supervised by `packaging/installer/Zirp.iss` and
`packaging/installer/bin/zirpctl.ps1`.

The Site Service binds to `127.0.0.1` by default (`api_host` in
`app/config.py`). The setup wizard switches it to `0.0.0.0` for the
multi-PC roles (`app/desktop/setup_parts/40_navigation.py`). LAN traffic is
plain HTTP; there is no TLS on the Site Service listener today.

## Data model

Both tables are in `app/models/audit_billing.py`.

### `payment_intents` (`PaymentIntent`)

"A request to collect money. Not paid until a verified transaction succeeds."

| Column | Meaning today |
|---|---|
| `session_id` | the parking session |
| `provider_id` | `kiosk_manual`, `simulated`, `clickpesa` |
| `method` | `KIOSK_CASH`, `MOBILE_MONEY`, `MOBILE_SIMULATED`, `CARD_SIMULATED` |
| `amount`, `currency` | requested amount (server-computed) |
| `status` | `CREATED`, `PENDING`, `SUCCEEDED`, `FAILED`, `EXPIRED`, plus `BLOCKED`, `MISMATCH` written by `mobile_payments.py` |
| `idempotency_key` | unique (`uq_payment_intent_idempotency`); for ClickPesa it is the provider `tx_ref` |
| `operator_id` | user who recorded it (cash) |
| `extra` | JSON: masked phone, `tx_ref`, webhook history, verification result, late-success and reversal flags |

### `payment_transactions` (`PaymentTransaction`)

"Immutable ledger row. Session paid amount is derived from SUCCEEDED rows."

| Column | Meaning today |
|---|---|
| `intent_id`, `session_id` | links |
| `provider_id`, `method` | as above |
| `amount`, `currency` | money actually credited |
| `status` | always `SUCCEEDED` when written by the ledger |
| `provider_transaction_id` | unique (`uq_payment_provider_txn`). Provider's id for mobile money, a random `kiosk_manual:<hex>` for cash |
| `idempotency_key` | unique (`uq_payment_txn_idempotency`) |
| `operator_id`, `confirmed_at`, `extra` | audit |

`parking_sessions` carries derived fields: `amount_due`, `amount_paid`,
`status` (`ACTIVE` / `PAID` / ...), `payment_status`, `paid_at`,
`payment_exit_grace_until`, and the receipt `public_token`.

`kiosk_devices` (`app/models/identity.py`, `KioskDevice`): `device_id`,
`site_id`, `name`, `status`, `credential_hash`, `user_id` (service account),
`created_by`, `created_at`, `last_seen_at`, `revoked_at`.

### How the schema maps to the concepts in the brief

| Concept | Where it lives today |
|---|---|
| Payment method | `method` on intent and transaction |
| Payment provider | `provider_id` |
| Payment source / client | not stored as a field. Inferable from `operator_id` (kiosk service accounts are `kiosk-device:<id>` users) and from `provider_id` |
| Payment intent | `payment_intents` |
| Payment transaction | `payment_transactions` |
| Payment status | `status` on both; session `payment_status` is derived |
| Cash collection confirmation | the operator's request itself; no device evidence |
| Provider payment confirmation | `settle_intent()` after `query_status()`; evidence in intent `extra.verification` |

The schema represents everything the new kiosk needs except the cash device's
evidence (which note, which device sequence number, change due). Those fit in
`extra` on the existing rows; see the architecture decision record.

## The ledger (`app/infrastructure/payments/ledger.py`)

- `record_succeeded_payment(db, row, amount, method, provider_id, operator_id,
  idempotency_key, intent, provider_transaction_id, extra)`:
  1. looks up an existing row by `idempotency_key`, then by
     `provider_transaction_id`; if found, returns it with `duplicate=True`;
  2. otherwise creates a synthetic SUCCEEDED intent (cash) or marks the given
     intent SUCCEEDED (mobile), inserts the transaction, flushes;
  3. on `IntegrityError` (a racing duplicate) rolls back and returns the
     winner as a duplicate;
  4. calls `apply_session_payment_state()` and commits.
- `paid_total(db, session_id)`: sum of SUCCEEDED transactions.
- `apply_session_payment_state()`: sets `amount_paid`; marks the session
  `PAID` when paid ≥ due and starts the exit grace.
- `reopen_after_grace()` / `reopen_expired_graces()`: a paid car still inside
  after the grace is re-quoted and goes back to `ACTIVE` if more is due.
- `cash_settlement_key(session_id, paid_before, amount)`:
  `session:<id>:cash:<paid_before>:<amount>`.

## Flow 1: cash at the current kiosk / cashier desk

```
30_kiosk.js  POST /p/{token}/kiosk-pay {method: KIOSK_CASH}
  -> payment_handlers.kiosk_receipt_pay   (requires payments.create | kiosk.use | simulation.run)
     -> _refuse_cash_on_unattended_kiosk  (kiosk device + kiosk_cash_enabled=false -> 403)
     -> _operator_payment_method          (only KIOSK_CASH accepted)
     -> public_pay.pay_public_session(method=KIOSK_CASH, amount=payload.amount, operator_id)
        -> reopen_after_grace, quote_session
        -> pay_amount = amount or remaining; clamped to remaining
        -> record_succeeded_payment(key=cash_settlement_key(id, paid_before, pay_amount))
```

Alternative path: `POST /sessions/{id}/pay` → `mark_paid()`
(`app/services/simulation/40_exit.py`), which always records the full
remaining balance with the same key scheme and refuses with 409 when nothing
is due.

The desktop kiosk page never sends `amount`, so today every cash payment
settles the full balance.

## Flow 2: mobile money from the driver's phone

```
phone: GET /p/{token}  (portal driver page; FastAPI redirects to the portal)
phone: POST /api/public/payment-intents {token, phone, network}
  -> mobile_payments.start_mobile_payment
     -> amount = server-computed remaining (the request's amount is ignored)
     -> reuse a PENDING intent < 90 s old for the same amount (no second USSD push)
     -> payment_prompt_guard: rate limit per phone and per receipt
     -> PaymentIntent(CREATED, idempotency_key=tx_ref) committed BEFORE the provider call
     -> provider.initiate_collection -> PENDING | FAILED | BLOCKED
phone: GET /api/public/payment-status/{token}  (polls)

ClickPesa: POST /api/webhooks/clickpesa
  -> mobile_payments.handle_webhook
     -> provider.verify_callback  (HMAC-SHA256 checksum over the key-sorted payload)
     -> unknown reference: 202, nothing credited
     -> reversal after success: flagged + audited, ledger NOT rewritten
     -> settle_intent
        -> provider.query_status  (server-side truth; DB connection released first)
        -> _check_match: reference, currency, Decimal amount
        -> record_succeeded_payment(intent, key="mobile:<tx_ref>",
                                    provider_transaction_id="clickpesa:<id>")
        -> late success after local EXPIRED/FAILED is still credited and flagged

background: _payments_reconcile_loop (05_background_tasks.py)
  -> every payments_reconcile_seconds (60 s): reconcile_pending -> settle_intent
```

`POST /p/{token}/pay` (instant simulated payment) is refused with 409 when a
real provider is active, and only works when
`allow_public_simulated_payments` is true.

## How the session becomes PAID and how the exit finds out

- PAID is set only by `apply_session_payment_state()` inside the ledger
  transaction.
- The exit lane (`app/application/exit_lane.py`, `ExitLaneController`) does
  not trust the cached `status`: at every exit decision it calls
  `paid_total(db, row.id)` and either honours the exit grace (price frozen) or
  re-quotes the stay and compares. A barrier opens only after that decision
  commits (the authorization-commit rule in `docs/architecture.md`).
- Payment code never opens a barrier.

## Duplicates, delays and restarts

| Situation | What protects it |
|---|---|
| Two webhooks for the same payment | `provider_transaction_id` unique + `mobile:<tx_ref>` key |
| Webhook and reconciliation at the same time | same keys; `IntegrityError` turned into `duplicate` |
| Webhook never arrives | reconciliation loop queries ClickPesa |
| Driver approves after local expiry | `settle_intent` re-checks EXPIRED/FAILED on webhook and credits as late |
| Site Service restart mid-payment | intent committed before the provider call; reconciliation picks it up |
| Double click on cash "paid" | `cash_settlement_key` gives the same key |

## Internet dependency

| Needs internet | Works on LAN only |
|---|---|
| ClickPesa collection, status queries, webhooks | cameras, recognition, entry/exit decisions, barriers |
| the public driver pay page through the tunnel | parking sessions, PostgreSQL, Redis |
| SMS / email alerts | cash at the desk or kiosk, receipts |
| | operator desktop, local reporting |

The public surface is enforced by `app/services/public_ingress.py`: on a host
listed in `public_ingress_hosts` only the receipt page and its images,
`/api/public/payment-intents`, `/api/public/payment-status/*`,
`/api/webhooks/clickpesa`, `/health` and signed alert photos are
reachable, with per-route rate limits. Kiosk cash and simulated pay are
explicitly excluded. The tunnel connector is a separate optional process.

## Redis

`shared_cache.py` holds short-lived lane facts shared between the Site Service
and the Recognition Worker, with sub-second timeouts and an in-memory
fallback. No payment code reads or writes it. PostgreSQL is the only payment
record.

## Kiosk authentication

- Enrollment: `create_device()` in `app/services/kiosk_devices.py` creates a
  `kiosk-device:<id>` service account with an unusable password, the
  `Kiosk Operator` role, and a random credential shown once.
- Sign-in: `POST /kiosk/auth {device_id, credential}` with login throttling;
  returns a 24-hour session token. The desktop re-authenticates on expiry.
- Revocation: `revoke_device()` disables the account and deletes its sessions.
- Role `Kiosk Operator` = `kiosk.use`, `payments.create`.

## Tests that exist today

| File | Covers |
|---|---|
| `tests/test_kiosk_payments.py` | unattended cash guard, kiosk mobile button uses the intent flow |
| `tests/test_desktop_kiosk_device.py` | kiosk device enrollment and sign-in from the desktop |
| `tests/test_payments_clickpesa.py` | ClickPesa adapter, checksum, verification |
| `tests/test_payments_mock_clickpesa.py` | end-to-end against the mock ClickPesa service |
| `tests/test_mobile_payment_flow.py` | the public pay flow: nothing is credited before ClickPesa confirms amount, currency and reference |
| `tests/test_payment_exit_grace.py` | exit grace and reopening |
| `tests/test_payment_settings_api.py` | payment settings API |
| `tests/test_public_ingress.py` | public surface allow-list and rate limits |
| `tests/test_authorization_commit.py` | barrier only after committed decision |

`docs/payments.md` states that concurrent webhook delivery is tested against
PostgreSQL with 8 simultaneous deliveries.

## Known limitations relevant to an Android cash kiosk

1. **Cash has no device protocol.** Cash is one confirmation call. There is no
   "collection in progress" state, no per-note record, no device sequence
   number, and nothing to reconcile against a cash box.
2. **Cash retries after a lost response can double-credit partial payments.**
   `cash_settlement_key` includes `paid_before`. If a partial payment commits
   and the response is lost, the retry sees a higher `paid_before`, builds a
   new key and records the same cash again. Today's clients always pay the
   full balance (the retry then gets `already_paid`), so this is latent, but
   any client that sends `amount` is exposed.
3. **Overpayment is silently clamped.** `pay_public_session` reduces
   `pay_amount` to the remaining balance. A note worth more than the balance
   would be recorded at the lower figure, so the cash box and the ledger would
   disagree.
4. **The unattended-kiosk rule is binary.** `kiosk_cash_enabled=false` means
   "nobody is here to take cash". A validator-equipped kiosk is a third case.
5. **The Kiosk Operator role is broader than a validator needs.**
   `payments.create` lets a kiosk post an arbitrary cash amount through
   `kiosk_receipt_pay` and `/sessions/{id}/pay`, and also run
   `/payments/reconcile`.
6. **No device health or version reporting.** `last_seen_at` is updated only at
   sign-in.
7. **No LAN TLS.** Device credentials and session tokens cross the LAN in
   clear text.
8. **Mobile overpayment after settlement has no refund flow.** A late ClickPesa
   success on a session already paid in cash is credited (the money was taken)
   but nothing proposes a refund.
9. **Reversals are flagged, not booked.** Correct, but there is no operator
   workflow that books a reversal entry.
