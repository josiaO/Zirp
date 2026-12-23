# Android cash kiosk: architecture

Status: proposal for review, December 2026. Nothing here is implemented.
Read `payment-system-current-state.md` first.

## What the kiosk is

The Android kiosk is a **hardware-facing payment client**. It finds one visit,
shows what the server says is owed, takes cash through the banknote validator,
tells the Site Service about every note it has collected, and prints what the
server confirms. It never computes a fee, never declares a visit paid, never
talks to PostgreSQL or ClickPesa, and never opens a barrier.

Operating assumption: **an attendant stands at the kiosk** and gives drivers
change from a float. The validator is not a change machine. An unattended
mode can be switched on later per device (see "Unattended mode").

## Target hardware and what we know about it

| Part | Known | Unknown, needs physical investigation |
|---|---|---|
| Controller | Android 7.1.2 (API 25), Rockchip RK3288, 2 GB RAM, 16 GB storage | root status, vendor image, whether `/dev/ttyS*` is readable by a normal app, USB host enabled |
| Screen | 1280 × 1024 touch | |
| Banknote validator | recognises TZS notes; can be enabled/disabled (vendor test app: `OpenCashReceiverTest`, `CloseCashReceiverTest`) | link (USB / UART / RS232 / RS485 / MDB), protocol, escrow support, per-denomination inhibit, stacked-event reporting, internal counters |
| `CashOut*Test` functions in the vendor app | exist | whether a dispenser is actually fitted; treated as absent |
| Receipt printer | prints (vendor `PrintTest`) | link, command set, paper-out / cover-open status |
| QR scanner | to be purchased | choose one that presents as USB HID keyboard or USB CDC serial with a documented protocol |
| RFID reader | fitted, backup only | link, card format |
| GPIO | vendor `GpioTest` exists | pin map, purpose |

We do not have the vendor APK or protocol documents. **No protocol is assumed
in this design.** Every hardware interface below is defined by behaviour; the
concrete driver is written after the investigation in roadmap Phase 0.

Replacing the controller is not a prerequisite. It becomes one only if Phase 0
shows that a normal or device-owner app cannot reach the validator and printer
reliably (for example, the serial ports are locked to a vendor system app and
the vendor will not provide a library).

## Android 7.1.2 constraints

| Topic | Decision |
|---|---|
| API level | `minSdkVersion 25`, `targetSdkVersion` as high as still runs correctly on 25 |
| Language / UI | Kotlin, native Android views. No WebView UI: the system WebView on 7.1 images is old and often not updatable without Play services |
| HTTP | OkHttp 4.x (supports API 21+). TLS 1.2 is available on API 25 |
| Certificate trust | The app trusts exactly the Site Service public key whose SHA-256 pin came in the setup code or from pairing (`PinnedTls`, a custom trust manager: the certificate is self-signed, so system CAs play no part; host name and dates are not checked, the key is). Plain HTTP only where a site switched kiosk TLS off: `LanOnly` then refuses any address that is not private, because Android's `domain-config` cannot name ranges, and setup says *Not encrypted* |
| Credential storage | AES key in Android Keystore wrapping the device credential in app-private storage. Keystore on RK3288 is likely software-backed: acceptable because the credential is revocable and LAN-scoped |
| Local journal | SQLite (Room) in WAL mode with `synchronous=FULL` |
| Kiosk lock | device-owner provisioning (`dpm set-device-owner` over ADB once) + `startLockTask()`; boot to the app; disable status bar and settings |
| Updates | no Play Store. Signed APK fetched from the Site Service and installed by the device-owner app through `PackageInstaller` (silent install is allowed for a device owner). Same signing key forever; key kept off the site PCs |
| USB serial | `usb-serial-for-android` if the devices are USB; native `/dev/tty*` only if Phase 0 shows the app can open them |
| Memory | 2 GB is enough for a native app; keep images small (server sends a thumbnail URL) |
| Clock | do not trust the kiosk clock for anything the server records; send it only as diagnostic data |

## Module structure

The Android app lives in this repository as `android-kiosk/`, a separate
Gradle build with its own version and release pipeline (see the decision
record). It shares no code with the Python server; it shares **API contracts**
(`payment-api-contracts.md`), kept as JSON examples that both test suites use.

```
android-kiosk/
  app/            Android UI, lock-task, update installer, DI wiring
  flow/           kiosk flow + cash operation state machine (pure Kotlin, JVM tests)
  api/            Site Service client, auth, retry, contract models
  journal/        durable local cash journal (Room)
  hal/            hardware interfaces + simulators
  hal-vendor/     real drivers, written after Phase 0
  contract-tests/ replays the shared JSON contract examples
```

`flow` depends only on interfaces from `api`, `journal` and `hal`, so the
whole payment flow, including crashes and outages, is testable on a laptop.

## Hardware abstraction layer

All hardware calls run on one dedicated thread per device, emit events into a
single ordered stream consumed by `flow`, and log every raw frame to a rolling
diagnostic file (no money data is derived from logs).

### CashValidator

| Aspect | Definition |
|---|---|
| Responsibility | enable/disable acceptance, report note events, optionally hold a note in escrow and stack or return it, optionally inhibit denominations |
| Boundary | `interface CashValidator { capabilities; enable(allowed: Set<Denomination>); disable(); stack(); returnNote(); events: Flow<ValidatorEvent>; counters(): Counters? }` |
| Events | `NoteDetected`, `NoteInEscrow(d)`, `NoteStacked(d)`, `NoteRejected(reason)`, `NoteReturned`, `Jam`, `CashboxRemoved`, `CashboxFull`, `Disconnected`, `Fault(code)` |
| Capabilities | `hasEscrow`, `canInhibitDenominations`, `reportsStacked`, `hasCounters` — filled from Phase 0 |
| Errors | any fault → `disable()`; the flow enters RECOVERY_REQUIRED if a note may be in transit |
| Disconnect | flow disables cash, marks any unconfirmed note uncertain, shows "call attendant" |
| Reconnect | re-handshake, read status and counters, never auto-enable; the flow decides |
| Diagnostics | raw frames, firmware version, counters at every enable/disable |
| Testing | `SimulatedValidator` with scripted events, including stack-then-crash and escrow-then-disconnect |

### ReceiptPrinter

| Aspect | Definition |
|---|---|
| Responsibility | print lines the **server** rendered; report paper and cover state |
| Boundary | `print(doc: ReceiptDoc): PrintResult`; `status(): PrinterStatus` |
| Rule | a "PAID" receipt is printed only from a server response that says the session is settled. Credit slips and "balance due" slips are printed from the kiosk journal and say clearly they are not proof of payment |
| Errors | paper out / fault → payment still stands; screen shows the code to read out; reprint later via `POST /kiosk/v1/cash-operations/{id}/receipt` |
| Testing | `SimulatedPrinter` writes to a file |
| Transports | chosen in setup per kiosk: none, file, serial (board port or USB-serial), USB printer (printer class or vendor bulk endpoints; a printer behind a USB-serial chip is opened as serial at the configured baud; `UsbPrinterTransport`), network (raw TCP 9100, `NetworkTransport`). `EscPosPrinter` renders for the paper width (32/42/48 columns), cut (full/partial/none), feed lines and the site's header/footer lines; non-ASCII is transliterated |

### QrScanner

Responsibility: deliver one decoded string per scan. Boundary:
`scans: Flow<String>`. A HID-keyboard scanner is read through a hidden focused
input with a terminator; a serial scanner through the HAL. The kiosk sends
the raw string to the server, which already extracts receipt tokens
(`app/services/kiosk_lookup.py`). Test with `SimulatedScanner`.
Setup chooses keyboard mode, serial mode, the kiosk's own camera (CameraX
preview + ZXing QR, 4 s debounce of the same code) or none (typed plate).

### RfidReader

Fallback identity only. Boundary: `cards: Flow<CardId>`. The server has no
RFID-to-visit mapping today; until one is designed, an RFID read is sent as a
lookup query and the server decides whether it identifies anything. RFID is
never a payment record.

### GpioController

Only for local indicators (lamp, buzzer) once the pin map is known. Never
gates, never barriers.

### KioskDeviceStatus

Aggregates HAL states, app version, journal backlog, free storage and uptime
into the heartbeat (`POST /kiosk/v1/heartbeat`, every 30 s).

## Usage modes

Each kiosk is configured in setup, not in the build:

| Setting | Values |
|---|---|
| Usage | `CASH` (note reader takes payment) or `CHECK_ONLY` (shows the fee; "pay elsewhere" text) |
| Note reader | none, simulated, ITL eSSP |
| Printer | none, file, serial, USB, network |
| Scanner | keyboard, USB direct (`UsbQrScanner`: HID-POS, keyboard reports or a vendor bulk protocol, decoded by `UsbScanDecoder`; never takes a touch screen or mouse), serial, camera, none |
| Driver screen | start text, plate entry on/off, entry photo on/off, default language |

A check-only kiosk and a kiosk with no reader never open a cash operation.
The heartbeat reports `usage`, `note_reader`, `printer_type` and `scanner`.

## Voice, sounds and help

- **Voice** (`audio/VoiceGuide.kt`): 18 prompts per language. A site
  recording in `<external files>/voice/<lang>/<prompt>.<ext>` is played
  first; otherwise Android text-to-speech says the sentence with its amounts.
  The voice is picked from the installed voices of the language (offline
  first); a voice that errors is skipped for the next one. Kiswahili is never
  read with an English voice.
- **Sounds** (`audio/Sounds.kt`): SoundPool clips in `res/raw` (tap, note,
  success, error, attention, help), each replaceable by
  `<external files>/sounds/<name>.<ext>`.
- **Help** (`help/`, `KioskViewModel.HelpState`): the driver calls the
  attendant, optionally with a camera photo (≤ 960 px JPEG) and a voice
  message (AAC, ≤ 30 s). `POST /kiosk/v1/help`, then the kiosk polls its call
  and reads the desk's reply aloud. Help never blocks or changes a payment
  in progress. On a device-owner kiosk the app grants itself CAMERA and
  RECORD_AUDIO; otherwise setup requests them, never the driver screen.

## Kiosk flow

```
IDLE -> IDENTIFY (QR / plate / RFID)
     -> GET /kiosk/v1/visits/lookup
     -> SHOW VISIT (plate, image, entry, duration, paid, outstanding, status)
     -> outstanding == 0: show "nothing to pay", back to IDLE
     -> driver taps "Pay cash"
     -> POST /kiosk/v1/cash-operations           (server opens the operation)
     -> cash state machine (below)
     -> PRINT server-confirmed receipt -> IDLE
```

## Cash operation state machine

States marked **P** depend on what Phase 0 discovers about the validator.

| State | Meaning | Validator | Exits |
|---|---|---|---|
| DISABLED | no operation | disabled | → OPENING when the driver taps Pay |
| OPENING | `POST cash-operations` in flight | disabled | ok → READY; error → DISABLED with message |
| READY / ACCEPTING | server confirmed an open operation with `remaining > 0` | enabled | note events |
| NOTE_DETECTED **P** | a note is being read | enabled | → IN_ESCROW / REJECTED |
| IN_ESCROW **P** | note validated, held | holding | journal `ESCROW`, then `stack()` (or `returnNote()` in unattended mode when it would need change) |
| NOTE_STACKED | the validator reports the note is in the cash box | — | journal `STACKED` → REPORTING |
| NOTE_REJECTED | note returned to the driver | — | → ACCEPTING |
| REPORTING | `POST .../notes` for one note | **disabled** while unconfirmed (one note in flight at a time) | ack → ACCEPTING or FULLY_COLLECTED; no answer → RETRYING |
| PARTIAL | at least one note credited, balance remains | enabled | more notes, or driver cancels / times out → PARTIAL_CLOSE |
| FULLY_COLLECTED | server says remaining = 0 | disabled | → CONFIRMING |
| CONFIRMING | `POST .../complete` | disabled | settled → CONFIRMED |
| CONFIRMED | server says session settled | disabled | print receipt (and change instruction) → IDLE |
| RETRYING | server unreachable with notes unconfirmed | disabled | ack → resume; 60 s → CREDIT_SLIP |
| CREDIT_SLIP | outage outlived the patience window | disabled | print slip, "call attendant"; journal keeps retrying in background |
| RECOVERY_REQUIRED | a note may be in the box but its value is not certain | disabled | report exception; attendant + cash-box count resolve it |
| HARDWARE_FAULT | jam, cash box removed, disconnect | disabled | attendant; after repair → RECOVERY_REQUIRED if a note was in transit, else DISABLED |

Rules:

- The validator is enabled **only** in READY, ACCEPTING and PARTIAL, and only
  while no note is waiting for server acknowledgement. Disabling between notes
  costs about one second per note and removes the "money taken, server down,
  more money still going in" case.
- A note is never credited because it was inserted. It is reported only after
  the validator says it is stacked (or, without a stacked event **P**, after
  the vendor-defined accept confirmation).
- The kiosk never computes the remaining amount. It displays the `remaining`
  value from the latest server response.

## The local cash journal

One SQLite table, append-and-update, synced to disk on every write:

| Field | Purpose |
|---|---|
| `device_seq` | per-device counter, strictly increasing, never reused (survives reinstall: the server returns the highest seq it has seen at sign-in) |
| `operation_id` | UUID the kiosk generated for the operation |
| `denomination` | TZS value |
| `state` | `ESCROW`, `STACKED`, `REPORTED`, `ACKED`, `UNCERTAIN` |
| `server_txn_id` | the ledger row id once acknowledged |
| `created_at_device` | diagnostic only |

Write order for one note:

1. `NoteInEscrow(d)` → insert `ESCROW` row, fsync.
2. Send `stack()`.
3. `NoteStacked(d)` → update to `STACKED`, fsync.
4. `POST /kiosk/v1/cash-operations/{op}/notes {seq, denomination}`.
5. Response → update to `ACKED` with `server_txn_id`.

On a validator without escrow **P**, steps 1–3 collapse into one write after
the accept event; the remaining gap is discussed below.

## Recovery: cash collected, Site Service unavailable

The note's idempotency key is `kiosk:<device_id>:<operation_id>:<seq>`. The
server records each stacked note as its own SUCCEEDED ledger row under that
key (and the same value as `provider_transaction_id`). A repeated report can
only ever return the original row.

| Failure | What the kiosk does | Money outcome |
|---|---|---|
| Response lost after the server committed | retry the same request | server returns `duplicate: true` with the original split; credited once |
| Site Service down after `STACKED` | disable cash; show "TZS X received, recording…"; retry with backoff | credited when the server returns, exactly once |
| Outage longer than 60 s | print a **cash credit slip** (operation code, device, notes, total, time, "not proof of payment"); attendant takes over; journal keeps retrying | credited later; vehicle exits only once the server shows it settled |
| Kiosk crash or power loss | on start-up, before showing any screen, replay every `STACKED`/`REPORTED` row | credited once |
| Crash with a row still in `ESCROW` | ask the validator what it holds **P**; returned → mark void; unknown → `UNCERTAIN`, report `POST /kiosk/v1/cash-exceptions` | not credited; resolved by cash-box count |
| Validator without escrow, crash between accept and the journal write **P** | gap in nothing the kiosk can see; validator counters (if any) compared at next start | detected by validator counters or the cash-box count |
| PostgreSQL down, Site Service up | server answers 503; same as Site Service down | same |
| LAN down | same as Site Service down | same |
| Internet down | no effect on cash | — |
| Session settled by mobile money while cash is in progress | server returns the whole note as change due | attendant hands it back |
| Credential revoked mid-operation | every call now gets 401; the kiosk stops, prints a credit slip from its journal | the open operation appears in the supervisor's exception list; a supervisor credits it from the slip and the cash-box count (`POST /kiosk-cash/exceptions/{id}/resolve`) |

The server also detects missing notes: device sequence numbers must be
contiguous; a gap raises an alert (`payments.kiosk_seq_gap`) for the
attendant's supervisor.

Offline cash acceptance (taking new notes while the Site Service is down) is
**not** part of this design. It may be considered only after the recovery path
has run in production and the cash-box reconciliation has shown no unexplained
differences.

## Change and overpayment

With an attendant present:

- The server credits the session at most what is owed and records the rest of
  the note as **change due** on the same ledger row (`extra.note_value`,
  `extra.change_due`). Nothing is silently clamped.
- When the balance reaches zero the validator is disabled immediately.
- The screen and the receipt say "Attendant: give TZS 2,000 change".
- The attendant's float is reconciled per shift against the sum of
  `change_due` for the device.

### Unattended mode (per device setting, off by default)

- With escrow and denomination inhibit **P**: only enable denominations ≤
  remaining; return any escrowed note that would need change.
- Without them: show "This machine gives no change" and require the driver to
  confirm before enabling; any excess is still recorded as change due and
  appears as an exception for the supervisor.

## Partial payment and walk-away

If the driver cancels or does nothing for 120 s with a balance remaining, the
kiosk calls `POST .../complete`; the server closes the operation, the notes
stay credited, and the kiosk prints a "balance still due" slip. The rest can
be paid by mobile money, at the kiosk again, or at the desk.

## Authentication and device security

- Enrollment reuses `KioskDevice` and `/kiosk/auth`, by **pairing with
  approval** (`app/services/kiosk_pairing.py`): the kiosk's setup takes the
  Site Service address and a name and sends `POST /kiosk/v1/pairing` with a
  random secret only it knows (over TLS: a scanned code brings the pin, and for
  a typed address the app first asks `GET /kiosk/v1/pairing/server`); the server answers a 4-digit check number. The
  request appears in the desktop (Users → Kiosk devices); an administrator
  approves it when the number matches the kiosk screen, which creates the
  device. The kiosk, polling with its secret, then collects its device id and
  a credential made at that moment, once. The credential is never typed,
  shown or stored in clear on the server. A scanned pin is certain; one asked
  for by a typed address is trusted on first use over the LAN. *Enrol kiosk…* in the desktop still gives values to type by
  hand. Setup itself is behind a setup PIN (PBKDF2 hash on the device; five
  wrong tries lock it for five minutes).
- The kiosk re-authenticates automatically when its token expires or a 401
  arrives, using the stored credential.
- A new role `Kiosk Cash Device` with only `kiosk.cash` and `kiosk.lookup`
  (see the decision record). It cannot list sessions, view payment history,
  manage users, open gates or touch cameras.
- Revocation in the desktop takes effect on the next request.

## Testing without hardware

- `flow` unit tests drive every state with simulated HAL and a fake API,
  including injected crashes between each journal write.
- A **contract test** suite replays the shared JSON examples against a running
  Site Service in CI (PostgreSQL).
- A Windows-side **kiosk simulator** (a small Python script in
  `tools/kiosk_sim/`) speaks the same API so the server can be tested without
  an Android build.
