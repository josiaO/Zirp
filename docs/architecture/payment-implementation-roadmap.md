# Payment implementation roadmap

Status: proposal for review, December 2026. No phase starts before the
architecture documents in this folder are approved.

Phases are ordered by risk: the hardware investigation and the server-side
cash protocol come before any Android UI, because they decide whether the
recovery design holds.

## Phase 0 — Hardware investigation (on site, no code in the product)

Goal: replace every **P** in `android-kiosk-architecture.md` with facts.

- Image the controller's storage (or at least list `/system/app`,
  `/system/priv-app`, `/dev/tty*`, `/dev/bus/usb`, `getprop`).
- Recover the vendor APK from the device (`pm path` + `adb pull`) and inspect
  its manifest, native libraries and the classes behind `OpenCashReceiverTest`,
  `PrintTest`, `QrScanCodeTest`, `GpioTest`, `Serial Device Setup`.
- Identify the validator and printer by label; obtain their protocol manuals
  from the manufacturers.
- Capture the serial/USB traffic of the vendor test functions.
- Answer: escrow? stacked event? per-denomination inhibit? counters? Can a
  normal (or device-owner) app open the ports?
- Decide on the QR scanner model (HID keyboard or documented CDC serial).

Deliverable: `docs/architecture/kiosk-hardware-findings.md` and a go/no-go on
keeping the controller.

Risk: ports only reachable by a vendor system app. Mitigation: vendor library,
or a USB-serial adapter to the validator, or (last resort) controller
replacement with evidence.

## Phase 1 — Server: cash protocol and ledger fixes

Status: **done** (December 2026), except the PostgreSQL concurrency tests,
which are written (`KioskCashPostgresTests` in `tests/test_kiosk_cash.py`)
but only run when `ZIRP_TEST_POSTGRES_URL` points at a disposable database.

Depends on: approval. Independent of Phase 0.

Files:

- `app/infrastructure/payments/ledger.py`: `record_succeeded_payment` gains an
  option to leave the linked intent's status alone (kiosk notes must not close
  the operation intent).
- `app/services/kiosk_cash.py` (**new**): open operation, record note with the
  change-due split under a row lock, complete, exceptions, seq-gap check.
- `app/api/kiosk_cash.py` (**new**) registered like `app/api/payments.py`.
- `app/models/identity.py`: `KioskDevice` gains `kind` (`DESKTOP` /
  `ANDROID_CASH`), `last_note_seq`, `app_version`, `last_heartbeat_at`,
  `health` (JSON), `attended` (bool).
- `app/models/audit_billing.py`: `CashBoxCollection` (**new**: device, counted
  amount, ledger amount, counted_by, counted_at).
- Alembic migration in `app/migrations/`.
- `app/api/runtime_parts/01_bootstrap.py`: role `Kiosk Cash Device`
  (`kiosk.lookup`, `kiosk.cash`); permission `payments.cash_exceptions` for
  Supervisor and Admin.
- `app/api/runtime_parts/06_parking.py`: `_refuse_cash_on_unattended_kiosk`
  also refuses the old cash routes for `ANDROID_CASH` devices.
- `app/services/public_ingress.py`: `/kiosk/*` explicitly private + test.
- `app/services/public_pay.py`: stop clamping silently; fix
  `cash_settlement_key` for client-supplied partial amounts (key on a client
  request id when one is given).

Tests (PostgreSQL):

- note recorded once under 8 concurrent repeats;
- lost response → retry returns `duplicate` with the same split;
- change-due split when the note exceeds the balance; whole note as change
  when the visit was settled by mobile money meanwhile;
- concurrent notes from two devices on one visit (second gets `operation_open`);
- partial cash then ClickPesa for the rest; ClickPesa webhook after cash
  settled (credited, flagged);
- seq gap and seq conflict raise exceptions;
- revoked device: 401 on all routes; open operation listed as exception;
- exit lane refuses after an open operation with no notes; allows after
  settlement;
- `/kiosk/*` unreachable on the public hostname.

Acceptance: all of the above green; existing payment tests unchanged and green.

## Phase 2 — Server: device management, TLS listener, supervisor screens

Status: **partly done.** Done: device kind at enrolment (desktop dialog and
API), heartbeat with version and health, supervisor exception and cash-box
routes, `tools/kiosk_sim/kiosk_sim.py` (with a test that cuts power after a
stacked note and replays the journal). Still to do: the TLS kiosk listener,
the provisioning QR, APK update offers, and desktop screens for exceptions and
cash-box counts (the API exists; today a supervisor needs a client for it).

- Kiosk listener with installer-generated certificate (`app/api/`,
  `packaging/installer/bin/zirpctl.ps1`, `Zirp.iss`).
- Provisioning QR in the desktop kiosk-device page (`app/desktop/`).
- Heartbeat, remote disable, APK update offer.
- Desktop pages: cash exceptions, cash-box collection, attendant float report.
- `tools/kiosk_sim/`: Python kiosk simulator speaking `/kiosk/v1`.

Tests: TLS listener allow-list; provisioning QR content; simulator end-to-end
against a test Site Service.

## Phase 3 — Android: flow, journal, API client with simulators

Depends on: Phase 1 contracts. Independent of Phase 0.

- `android-kiosk/` Gradle project: `flow`, `journal`, `api`, `hal` with
  simulators, `app` with lock-task and screens.
- Contract tests against the shared JSON examples.
- Crash-injection tests: kill the process after each journal write, restart,
  check exactly-once crediting against a real Site Service.

Acceptance: full cash flow, outage, crash and credit-slip scenarios pass with
simulated hardware on an RK3288-class device or emulator at API 25.

## Phase 4 — Android: real drivers

Depends on: Phase 0 findings.

- `hal-vendor/` drivers for validator, printer, scanner (and RFID if kept).
- Bench rig: real validator and printer on a desk with the controller.
- Physical tests: every denomination, rejected notes, jam, cash box removed,
  power pulled mid-stack, cable pulled mid-stack, paper out.

Acceptance: a 500-note bench run where the cash box count equals the ledger
total and the attendant change total equals the sum of `change_due`.

## Phase 5 — Pilot at one site, shadow first

- Install alongside the existing kiosk app; attendant uses it for a subset of
  payments.
- Daily reconciliation: cash box vs ledger, seq gaps, exceptions.
- Two weeks with zero unexplained differences before the old app is removed.

## Not in this roadmap

- Offline cash acceptance (deliberately excluded; see the kiosk architecture).
- A separate Payment Bridge (not justified; see the deployment architecture).
- RFID-to-visit mapping (no backend support today; design after Phase 0 if
  still wanted).
- Mobile-money refunds (separate change).

## Risks

| Risk | Effect | Mitigation |
|---|---|---|
| Validator protocol unobtainable | no driver | Phase 0 first; vendor library; hardware swap as last resort |
| Validator without escrow or stacked event | larger crash window | rely on validator counters and cash-box count; document residual risk |
| Android 7.1 TLS/WebView limits | broken HTTPS or UI | native UI, OkHttp, pinned self-signed cert |
| Attendant forgets to give change | driver complaint | change shown on screen and receipt; float report per shift |
| DNS on site router unreliable | kiosk cannot find server | fallback address in provisioning QR |
| Schema change on a live site | migration risk | additive columns only; existing installer migration path |
