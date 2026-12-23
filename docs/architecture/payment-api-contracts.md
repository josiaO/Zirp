# Payment API contracts

Status: the kiosk cash routes below are **implemented** (December 2026) in
`app/api/kiosk_cash.py` and `app/services/kiosk_cash.py`, tested in
`tests/test_kiosk_cash.py`. Items still to build are marked **planned**.

## Conventions

- All money is integer TZS in JSON (`"amount": 8000`), even though the
  database column is `Numeric(12,2)`.
- All times are UTC ISO-8601.
- Kiosk errors carry a machine-readable code:
  `{"detail": {"code": "nothing_due", "message": "Nothing to pay for this visit."}}`.
  Pydantic validation errors keep FastAPI's usual 422 shape.
- `/kiosk/*` and `/kiosk-cash/*` are LAN only. `public_ingress.py` never
  forwards them from the public hostname (tested).
- The routes are gated by the `payments.core` and `payments.kiosk` modules.

## Authentication

| Client | How | Scope |
|---|---|---|
| Android kiosk | `POST /kiosk/auth` with device id + credential → bearer token (24 h); sign in again on 401 | role `Kiosk Cash Device`: `kiosk.lookup`, `kiosk.cash` |
| Desktop kiosk page | same `/kiosk/auth` | role `Kiosk Operator` (unchanged) |
| Driver phone | none; the receipt token is the capability | one visit |
| ClickPesa | HMAC checksum on the webhook body | one intent |
| Supervisor / Admin | password sign-in | `payments.cash_exceptions` for exceptions and cash-box counts |

Enrol an Android kiosk in the desktop (Users → Kiosk devices → Enrol kiosk →
"Android cash kiosk"), or `POST /kiosk-devices {"name": "...", "kind": "ANDROID_CASH", "attended": true}`.

A `Kiosk Cash Device` account cannot use `/p/{token}/kiosk-pay`,
`/sessions/{id}/pay`, `/sessions` or any other route outside `/kiosk/v1`
(403, tested). A desktop kiosk cannot use `/kiosk/v1` (403, tested).

## Existing routes

| Route | Client | Notes |
|---|---|---|
| `POST /kiosk/auth` | kiosks | unchanged |
| `GET /p/{token}`, `/s/{token}`, `/p/{token}/status`, `/p/{token}/qr.png` | phone | public, unchanged |
| `POST /api/public/payment-intents` | phone | public; amount ignored, server-computed |
| `GET /api/public/payment-status/{token}` | phone | public |
| `POST /api/webhooks/clickpesa` | ClickPesa | public |
| `POST /p/{token}/kiosk-pay` | staffed desk | now accepts `request_id` (8–40 chars, `[A-Za-z0-9_-]`): a retry with the same id is one payment. An `amount` above the balance is credited at the balance and the rest returned as `change_due` (also kept on the ledger row as `tendered` / `change_due`) |
| `GET /p/{token}/snapshot.jpg` | kiosks, staff | now also allowed for `kiosk.lookup` |

## Pairing (no sign-in)

A kiosk that is not enrolled asks to be; nothing happens until an
administrator approves it in the desktop app.

`GET /kiosk/v1/pairing/server` → `{"tls": {"port": 8761, "pin": "sha256/…"}}`, or
`{"tls": null}` when the site switched kiosk TLS off. A kiosk whose address was
typed asks this over the plain port and then pairs over TLS. 503
`kiosk_tls_unusable`: it is on but not working; the kiosk stops there and does
not fall back to plain text.

`POST /kiosk/v1/pairing` `{"name": "Exit kiosk", "secret": "<43+ random chars>", "app_version": "0.1.0"}`
→ `{"request_id": "...", "code": "4821", "expires_in": 900}`. At most five
requests wait at once (429 `too_many_requests`); ten per address per ten minutes.

`GET /kiosk/v1/pairing/{request_id}` with header `X-Pairing-Secret: <secret>`
→ `{"status": "pending", "code": "4821"}`, then once
`{"status": "approved", "device_id": "kiosk-…", "credential": "…", "name": "Exit kiosk", "tls": {"port": 8761, "pin": "sha256/…"}}`
(`tls` only with kiosk TLS on), and afterwards `{"status": "collected"}`.
Also `rejected` or `expired` (15 minutes). A wrong secret is 404.

Desktop (`users.manage`): `GET /kiosk-cash/pairing` →
`{"requests": [...], "server_addresses": ["192.0.2.10"]}`;
`POST /kiosk-cash/pairing/{request_id}/approve` (creates the device);
`POST /kiosk-cash/pairing/{request_id}/reject`.

## Kiosk routes (`kiosk.lookup` / `kiosk.cash`)

### `GET /kiosk/v1/device`

Read after every sign-in. `last_note_seq` is where the device's note counter
stands on the server; a reinstalled kiosk continues from it. `site_name` and
`language` (`en` or `sw`, from Settings → Site) are the kiosk header and the
language each new driver starts in, unless the kiosk's own setup overrides it.

```json
{ "device_id": "kiosk-0123456789ab", "name": "Cash kiosk", "kind": "ANDROID_CASH", "attended": true,
  "last_note_seq": 412, "denominations": [1000, 2000, 5000, 10000], "currency": "TZS",
  "site_name": "Harbour Park", "language": "sw" }
```

### `GET /kiosk/v1/visits/lookup?q=<raw scan or plate>`

Rate limited to 30 per device per minute (429 with `Retry-After`). Returns one
visit or `404 visit_not_found`; never a list. Uses the existing
`kiosk_lookup.find_session`, `reopen_after_grace` and `quote_session`.
`entry_time` is in the site's timezone (Settings → Site) with its offset, so
the kiosk shows the driver's own clock time without trusting the board's
timezone setting.

```json
{
  "visit_id": 18342,
  "plate": "T000TEST",
  "image_url": "/kiosk/v1/visits/18342/photo.jpg",
  "plate_image_url": "/kiosk/v1/visits/18342/plate.jpg",
  "entry_time": "2026-12-01T10:12:40+03:00",
  "duration_seconds": 9100,
  "amount_due": 8000,
  "amount_paid": 0,
  "remaining": 8000,
  "currency": "TZS",
  "status": "ACTIVE",
  "cash_allowed": true,
  "open_operation_id": null
}
```

`cash_allowed` is false when nothing is due, the visit is closed or a
subscriber's, or the device is disabled.

`image_url` and `plate_image_url` are the entry photo and plate crop of the
capture used for this visit, or `null` when none is stored (media is pruned
after retention). Fetch them with the kiosk token:

### `GET /kiosk/v1/visits/{visit_id}/photo.jpg`, `GET /kiosk/v1/visits/{visit_id}/plate.jpg`

`image/jpeg`, unblurred: the driver compares the photo with their car before
paying. The public receipt page keeps its own photo privacy setting. `404
no_photo` when the file is gone.

### `POST /kiosk/v1/cash-operations`

Opens one cash collection for one visit.

```json
{ "operation_id": "6f1c2b0a9e3d4f5a8b7c6d5e4f3a2b1c", "visit_id": 18342 }
```

`operation_id` is a UUID the kiosk generates (dashes optional). The server
locks the visit, re-quotes, and creates a `PaymentIntent`
(`provider_id="kiosk_cash"`, `status="PENDING"`,
`idempotency_key="kiosk-op:<device_id>:<operation_id>"`). Response `201`, or
`200` with the same body for a repeat:

```json
{
  "operation_id": "6f1c2b0a9e3d4f5a8b7c6d5e4f3a2b1c",
  "intent_id": 5521,
  "visit_id": 18342,
  "status": "PENDING",
  "remaining": 8000,
  "currency": "TZS",
  "attended": true,
  "allowed_denominations": [1000, 2000, 5000, 10000],
  "expires_at": "2026-12-01T09:47:00+00:00",
  "notes": 0, "total_inserted": 0, "credited": 0, "change_due": 0,
  "visit_status": "ACTIVE"
}
```

`allowed_denominations` is every note when `attended`; in unattended mode only
notes ≤ remaining. An operation expires 15 minutes after its last note.

Errors: `409 nothing_due`, `409 operation_open` (another unexpired operation
on this visit), `409 operation_conflict` (id reused for another visit),
`400 bad_operation_id`, `403 device_disabled`.

### `GET /kiosk/v1/cash-operations/{operation_id}`

The same view, for a kiosk that restarted mid-operation.

### `POST /kiosk/v1/cash-operations/{operation_id}/notes`

Reports **one stacked note**.

```json
{ "device_seq": 412, "denomination": 5000 }
```

In one transaction the server:

1. finds the operation (it must belong to this device). Notes are accepted
   even after the operation expired or completed: the money is in the box;
2. locks the visit row (`SELECT … FOR UPDATE` on PostgreSQL);
3. splits the note: `credited = min(note, remaining)`, `change_due = note − credited`;
4. writes one ledger row with `record_succeeded_payment(..., settle_intent=False)`:
   `idempotency_key = "kiosk:<device_id>:<operation_id>:<seq>"`,
   `provider_transaction_id = "kiosk-seq:<device_id>:<seq>"` (the unique
   constraint makes a device sequence number creditable once, ever),
   `extra = {device_id, operation_id, device_seq, note_value, change_due}`;
5. advances `kiosk_devices.last_note_seq`; a jump records a `seq_gap` exception.

```json
{ "transaction_id": 99120, "duplicate": false, "device_seq": 412, "note_value": 5000,
  "credited": 3000, "change_due": 2000, "remaining": 0, "visit_status": "PAID" }
```

A repeat returns the original row with `"duplicate": true`. The same seq with
a different note or operation returns `409 seq_conflict` and records an
exception. `400 bad_denomination` for anything other than 1,000, 2,000,
5,000 or 10,000 (500 is a coin, not a note the validator stacks).

### `POST /kiosk/v1/cash-operations/{operation_id}/complete`

```json
{ "reason": "settled" }
```

`reason`: `settled`, `driver_cancelled`, `timeout`. Idempotent. The intent
becomes `SUCCEEDED` if any note was credited, else `EXPIRED`. Returns the
operation view plus the server-rendered receipt:

```json
{
  "status": "SUCCEEDED", "remaining": 0, "total_inserted": 10000, "credited": 8000, "change_due": 2000,
  "receipt": {
    "kind": "PAID",
    "lines": ["PARKING PAYMENT", "Vehicle: T000TEST", "Entry: 2026-12-01 07:12 UTC",
              "Cash inserted: TZS 10,000", "Paid for parking: TZS 8,000", "Change given: TZS 2,000",
              "PAID - you may exit", "Ref: K-5521"],
    "change_due": 2000, "remaining": 0
  }
}
```

`receipt.kind`: `PAID` (nothing left to pay), `BALANCE_DUE`, or `NO_CHARGE`.
The kiosk prints a PAID receipt only from this response.

### `POST /kiosk/v1/cash-operations/{operation_id}/receipt`

The same receipt again, for a reprint.

### `POST /kiosk/v1/cash-exceptions`

A note whose value the kiosk cannot vouch for (escrow at crash time, fault
mid-stack). Never credited automatically.

```json
{ "operation_id": "6f1c…", "device_seq": 413, "last_known": "ESCROW", "denomination": 10000, "detail": "power loss" }
```

Stored as a `PaymentIntent` with `status="RECOVERY_REQUIRED"`. Returns
`{"exception_id": 77, "status": "RECOVERY_REQUIRED"}`.

### `POST /kiosk/v1/heartbeat`

```json
{ "app_version": "1.0.3 (17)", "validator": "READY", "printer": "PAPER_LOW", "journal_backlog": 0, "usage": "CASH", "note_reader": "ESSP", "printer_type": "USB", "scanner": "CAMERA" }
```

Updates `last_seen_at`, `last_heartbeat_at`, `app_version` and `health`
(flat values only, 30 keys). Returns
`{"ok": true, "disabled": false, "server_time": "...", "attended": true, "update": null, "site_version": "9f2c4b7a1d3e5f60"}`.
`update` is **planned** (APK distribution). `site_version` changes when
Settings → Kiosks changes: the kiosk then reads `/kiosk/v1/site`. The kiosk
sends the version it has as `site_version` in its own heartbeat.

### `GET /kiosk/v1/site`

What the PC sets for every kiosk: its voice recordings, alert sounds and
shared options. An option that is `null` is left to the kiosk's own setup.

`{"version": "9f2c4b7a1d3e5f60", "options": {"look": "cyber", "volume": 80, "welcome_text": null}, "files": [{"name": "sw/paid.mp3", "sha256": "…", "size": 48211, "url": "/kiosk/v1/site/media/sw/paid"}]}`

The kiosk checks each file's SHA-256 before using it and removes files that
are no longer listed. A recording made on the kiosk itself wins.

### `POST /kiosk/v1/help`

A driver pressed **Help**. Rate limited to 6 calls per device per 10 minutes;
at most 3 open calls per device (pressing again re-rings the newest one).

```json
{ "reason": "help", "message": "", "plate": "T000TEST", "visit_id": 18342, "operation_id": "", "screen": "paying", "language": "sw", "photo_jpeg": "<base64 JPEG>", "audio": "<base64 m4a/ogg/wav>" }
```

`reason` is one of `help`, `payment`, `ticket`, `note_stuck`, `receipt`,
`other`. `photo_jpeg` (≤ 800 kB, must be JPEG) and `audio` (≤ 1.5 MB; AAC/MP4,
Ogg, WAV, MP3 or AMR, checked by content) are optional. Returns the kiosk's
view of its call:

```json
{ "id": "db01aa5227ac7120", "status": "open", "reply": "", "answered_by": "", "answered_at": null }
```

### `GET /kiosk/v1/help/{id}`, `POST /kiosk/v1/help/{id}/cancel`

The kiosk polls its own call (every 3 s while the help sheet is up) and reads
the desk's `reply` aloud; `status` is `open`, `coming`, `resolved` or
`cancelled`. Cancel is the driver's *My problem is solved*. A kiosk sees only
its own calls. Calls are kept 24 hours (50 at most) in the site setting
`kiosk_help`; their photo and voice files in `<data dir>/kiosk-help`.

## Desk help routes (`alerts.view`, `exits.confirm` or `payments.cash_exceptions`)

| Route | Purpose |
|---|---|
| `GET /kiosk-cash/help?include_closed=false` | Calls, newest first, with `device_name`, `reason`, `plate`, `screen`, `rings`, `photo_url`, `audio_url` |
| `POST /kiosk-cash/help/{id}/answer` | `{"status": "coming" \| "resolved", "reply": "On my way"}`; audited as `kiosk_help.coming` / `kiosk_help.resolved` |
| `GET /kiosk-cash/help/{id}/photo.jpg` | The kiosk camera photo |
| `GET /kiosk-cash/help/{id}/voice` | The driver's voice message |

The desktop app polls the list every 4 s, shows an amber bar and rings while
a call is open.

## Supervisor routes (`payments.cash_exceptions`)

| Route | Purpose |
|---|---|
| `GET /kiosk-cash/exceptions` | `uncertain_note`, `seq_gap`, `seq_conflict`, `stale_operation` (open past expiry), `device_revoked_open_operation` |
| `POST /kiosk-cash/exceptions/{id}/resolve` | `{"action": "credit" \| "dismiss" \| "close", "reason": "...", "amount": 5000, "visit_id": 18342}`. `credit` books through the ledger with key `kiosk-exception:<id>` (once only; change split as for notes); `dismiss` marks it FAILED; `close` closes an open operation. Every resolution is audited and needs a reason |
| `POST /kiosk-cash/collections` | `{"kiosk_device_id": 3, "counted_amount": 120000, "note": ""}` → counted vs ledger face value since the previous count, change paid out, notes count, difference |
| `GET /kiosk-cash/collections?kiosk_device_id=3` | count history |

## Idempotency rules

| Operation | Key | Repeat |
|---|---|---|
| Open cash operation | intent `kiosk-op:<device_id>:<operation_id>` | same operation |
| Note | `kiosk:<device_id>:<operation_id>:<seq>`; provider id `kiosk-seq:<device_id>:<seq>` | original split, `duplicate: true` |
| Complete | operation state | same result |
| Uncertain note | intent `kiosk-exc:<device_id>:<operation_id>:<seq>` | same exception |
| Exception credit | `kiosk-exception:<id>` | one credit at most |
| Desk cash with `request_id` | `session:<id>:cash:req:<request_id>` | one payment |
| Desk cash without it | `session:<id>:cash:<paid_before>:<amount>` (unchanged) | double click recognised |
| Mobile credit | `mobile:<tx_ref>` + `clickpesa:<provider id>` (unchanged) | one credit |

All keys fit the existing 80-character columns.

## State transitions

Cash operation intent (`provider_id="kiosk_cash"`):

```
PENDING --complete, ≥1 note--> SUCCEEDED
PENDING --complete, 0 notes--> EXPIRED --late note--> SUCCEEDED
PENDING --past expires_at--> listed as stale_operation (supervisor may close)
RECOVERY_REQUIRED --supervisor credit--> SUCCEEDED
RECOVERY_REQUIRED --supervisor dismiss--> FAILED
```

Note transaction: written once as `SUCCEEDED`, never updated.

Mobile intent (unchanged): `CREATED → PENDING → SUCCEEDED | FAILED | EXPIRED | MISMATCH | BLOCKED`.

Visit: `ACTIVE --ledger total ≥ due--> PAID --grace expires, more due--> ACTIVE`.
The exit lane reads the ledger itself; an open operation is not payment (tested).

## Kiosk behaviour per error

| HTTP | `code` | Kiosk does |
|---|---|---|
| 401 | — | sign in again once; if still 401, stop and print a credit slip for unconfirmed notes |
| 403 | `device_disabled` | "out of service" |
| 404 | `visit_not_found` | ask to rescan |
| 409 | `nothing_due` | "nothing to pay" |
| 409 | `operation_open` | "this visit is being paid elsewhere" |
| 409 | `seq_conflict` | stop; RECOVERY_REQUIRED |
| 429 | `rate_limited` | wait `Retry-After` |
| 5xx / timeout | — | retry the same body; after 60 s print a credit slip |
