# ADR 0001: Android cash kiosk and payment separation

Status: accepted, December 2026. Server side implemented (roadmap Phase 1 and
part of Phase 2); the Android app and the TLS listener are not built yet.

## Context

Zirp needs a dedicated Android app on the existing physical kiosk to take
cash through its banknote validator, while drivers keep paying by mobile money
from the receipt QR. The current kiosk is the PySide6 desktop in kiosk mode,
and cash is recorded by a person confirming "I have the money". An attendant
stays at the kiosk and gives change.

The full investigation is in `payment-system-current-state.md`.

## Decision

**Separate clients, one payment domain, one ledger.** The Android kiosk and
the phone pay page are independent clients with their own authentication.
Both converge on the Site Service and the existing PostgreSQL ledger.

**Cash and mobile money keep different workflows.** Cash follows a device
protocol (operation → stacked notes → complete). Mobile money keeps the
provider protocol (intent → webhook / reconciliation → verified credit). Both
end in `record_succeeded_payment`.

**Each stacked note is its own ledger entry**, keyed by device, operation and
a per-device sequence number, written to a durable kiosk journal before it is
reported. Retries can only return the original entry.

**No cloud dependency for local operations.** The kiosk talks only to the
Site Service on the LAN. Internet loss affects only mobile money.

## Reuse

| What | Why |
|---|---|
| `PaymentIntent`, `PaymentTransaction` and their unique constraints | they already model intents, immutable credits and duplicate protection; one cash operation = one intent, one note = one transaction |
| `record_succeeded_payment`, `paid_total`, `apply_session_payment_state` | single place that credits and derives PAID; the exit lane already reads it |
| ClickPesa adapter, `mobile_payments.py`, reconciliation loop | correct and tested; untouched |
| `public_ingress.py` | already exposes only the payment surface; no Payment Bridge needed |
| `KioskDevice`, `/kiosk/auth`, revocation, login throttle | device identity model fits Android unchanged |
| `quote_session`, `reopen_after_grace`, `kiosk_lookup.extract_receipt_token` | the fee and lookup rules stay on the server |

## Change

| What | Why |
|---|---|
| Ledger option to credit without closing the linked intent | a cash operation stays open across several notes |
| Silent clamp in `pay_public_session` | the ledger must never record less than was collected |
| `cash_settlement_key` for client-supplied partial amounts | a retry after a lost response must not double-credit |
| Unattended-cash guard | refuse the old one-shot cash routes for Android cash devices |

## Add

| What | Why |
|---|---|
| `/kiosk/v1` routes (lookup, cash operations, notes, complete, exceptions, heartbeat) | the device protocol that makes cash recoverable |
| Role `Kiosk Cash Device` (`kiosk.lookup`, `kiosk.cash`) | narrower than `Kiosk Operator`, which can post arbitrary cash amounts |
| `KioskDevice` columns: `kind`, `last_note_seq`, `app_version`, `last_heartbeat_at`, `health`, `attended` | sequence-gap detection, health and version reporting, per-device unattended mode; no existing column holds these |
| `CashBoxCollection` table | cash-box counts are a new fact with no existing home; needed to reconcile physical cash |
| Supervisor exception routes and desktop screens | uncertain notes need a person and a record |
| TLS kiosk listener with a pinned certificate | the LAN has no encryption today and the kiosk carries money and credentials |
| `android-kiosk/` in this repository as a separate Gradle build | one place for contracts and server changes that must ship together; separate version and artifact |

Not added: payment source/client field (already derivable from `provider_id`
`kiosk_cash` and the device in `extra`), separate cash tables, a Payment
Bridge, offline cash acceptance.

## Leave untouched

Camera streaming, FastALPR, the HVX SDK host, barrier control, parking session
logic, the exit lane decision, Redis usage, ClickPesa integration, the public
pay page, and production configuration.

## Why the Android app lives in this repository

The API contract and the server endpoints change together; keeping them in
one repository lets one review cover both and lets the contract tests run
against the server in the same CI. The Android build is fully separate
(`android-kiosk/`, own Gradle wrapper, own version, own signed APK), so it
does not touch the Windows installer. If a separate team takes it over later,
it can be split out with its history.

## Consequences

- More ledger rows per cash payment (one per note). Reports group by intent.
- The attendant's float becomes a reconciled quantity.
- A small residual risk remains on validators without escrow: a crash between
  the validator accepting a note and the journal write. It is detected by
  validator counters or the cash-box count, not prevented.
- Offline cash stays out until the recovery path has a production record.
