# Payment deployment architecture

Status: proposal for review, December 2026.

## Principle

Zirp is LAN-first. Cameras, recognition, entry and exit decisions, barriers,
parking sessions, PostgreSQL, the operator desktop, local reporting **and the
Android cash kiosk** work with the internet unplugged. Only ClickPesa, the
public pay page and outgoing SMS/email need the internet, and their failure
never blocks a lane or a cash payment.

## Boundaries

```mermaid
flowchart LR
    subgraph INTERNET["Internet"]
        PHONE["Driver phone"]
        CP["ClickPesa"]
    end
    subgraph EDGE["Public edge (optional process)"]
        TUN["Tunnel connector<br/>forwards public hostname only"]
    end
    subgraph LAN["Site LAN"]
        SS["Site Service<br/>FastAPI"]
        PG[("PostgreSQL")]
        RD[("Redis<br/>lane cache only")]
        PORTAL["Portal<br/>driver page"]
        DESK["Operator desktop"]
        AK["Android cash kiosk"]
        LANES["Cameras · recognition · barriers"]
    end
    PHONE -- "HTTPS: receipt page,<br/>payment-intents, status" --> TUN
    CP -- "HTTPS webhook" --> TUN
    TUN -- "public_ingress allow-list" --> SS
    SS -- "HTTPS: collect, query status" --> CP
    AK -- "HTTPS on LAN: /kiosk/v1/*<br/>pinned certificate" --> SS
    DESK --> SS
    PORTAL --> SS
    LANES <--> SS
    SS <--> PG
    SS <--> RD
```

| Traffic | Path | Guard |
|---|---|---|
| Driver phone → pay page / intents / status | internet → tunnel → Site Service | `public_ingress.py` host allow-list, per-route rate limits, privacy headers (unchanged) |
| ClickPesa → webhook | internet → tunnel → Site Service | allow-list + HMAC checksum + server-side status query (unchanged) |
| Site Service → ClickPesa | outbound HTTPS | DB connection released during provider I/O (unchanged) |
| Android kiosk → Site Service | LAN only, never through the tunnel | device credential + pinned TLS + `/kiosk/v1` route allow-list on the kiosk listener (new) |
| Desktop, portal, lanes → Site Service | LAN | existing auth |

### Why no separate Payment Bridge

The existing `public_ingress` middleware already exposes only the payment
surface on the public hostname, and the tunnel connector is a separate,
optional process. A separate Payment Bridge service would add a second
deployable, a second database client and a second set of secrets for no
security gain over the current allow-list. **Keep the current boundary.**
Two additions only:

1. `/kiosk/v1/*` is added to the "never public" list explicitly, with a test,
   so a future allow-list edit cannot expose it.
2. A deployment check in `zirpctl` that fails if the tunnel is configured to
   forward anything other than the public hostname.

## Stable address for the kiosk

The kiosk must not know which PC runs the Site Service.

- The site gets one stable name, for example `zirp-site.lan`, served by the
  site router's DNS, pointing to the Site Server's reserved DHCP address.
- The name and the certificate fingerprint are written into the kiosk at
  provisioning (enrollment QR). The kiosk never stores a raw IP.
- If the DNS server is unreliable, the provisioning QR may also carry the
  reserved address as a fallback; the kiosk tries the name first.
- Future failover moves the name (or a virtual IP) to the standby server.
  The certificate is issued for the name, so the pin survives the move.

## Kiosk listener and TLS

The kiosk sends a device credential and handles money, so its traffic is
encrypted. The Site Service's own port has no TLS on the LAN.

Built and on by default: on `SMARTPARK_KIOSK_TLS_PORT` (8761; 0 = off) the Site
Server starts a **second listener** in the same process (`SMARTPARK_KIOSK_TLS_HOST`,
default all interfaces). On first start it creates a self-signed P-256
certificate (10 years) under `ProgramDataSmartParkEdgekiosk-tls`, or uses the
pair in `SMARTPARK_KIOSK_TLS_CERT` / `SMARTPARK_KIOSK_TLS_KEY`. A middleware on
that listener answers 404 to everything except `/kiosk/auth` and `/kiosk/v1/*`.
The kiosk pins the public key, so no CA is needed and a renewed certificate
with the same key keeps working. The existing listener and all other clients
are unchanged. If the secure port cannot be opened, the Site Service runs on
without it and logs `KIOSK TLS NOT RUNNING`. The installer makes the certificate,
opens the port, and gives its folder to SYSTEM and Administrators only.

## Responsibilities

| Component | Owns | Never does |
|---|---|---|
| Site Service | fee calculation, visit lookup, cash operations, note crediting, change-due split, ClickPesa orchestration, reconciliation, exit decisions | trust a client amount; open a barrier from payment code |
| PostgreSQL | every payment record, intent, transaction, operation, exception, device sequence | — |
| Redis | short-lived lane facts (recognition votes, locks) | hold any payment state; payment code does not read it |
| Android kiosk | identifying the visit, driving the validator and printer, the local journal, retrying | compute fees, mark paid, hold ClickPesa keys, talk to PostgreSQL |
| Driver pay page | showing the server's figures, starting a mobile-money request, polling status | declare success |
| Tunnel connector | forwarding the public hostname | forward anything else |

## Flows

### Cash at the Android kiosk

```mermaid
sequenceDiagram
    participant D as Driver
    participant K as Android kiosk
    participant J as Kiosk journal
    participant S as Site Service
    participant P as PostgreSQL
    D->>K: scan receipt QR
    K->>S: GET /kiosk/v1/visits/lookup
    S->>P: quote visit
    S-->>K: plate, entry, paid, remaining
    D->>K: Pay cash
    K->>S: POST /kiosk/v1/cash-operations {operation_id}
    S->>P: intent PENDING (kiosk_cash)
    S-->>K: open, remaining
    K->>K: enable validator
    D->>K: insert note
    K->>J: ESCROW (fsync)
    K->>K: stack, disable validator
    K->>J: STACKED (fsync)
    K->>S: POST .../notes {seq, denomination}
    S->>P: ledger row key kiosk:dev:op:seq (credited + change_due)
    S-->>K: credited, change_due, remaining
    K->>J: ACKED
    K->>S: POST .../complete
    S-->>K: settled, receipt lines
    K->>D: print receipt, "give change TZS X"
```

### Mobile money from the phone

Unchanged from `payment-system-current-state.md`, Flow 2.

### Mixed: part cash, rest mobile money

Both write to the same ledger for the same session. The second payer sees the
server-computed remaining amount. If both complete for the same balance, the
later one is credited in full (money was actually taken): cash surplus becomes
change due; a mobile-money surplus is flagged for refund review.

## Failure behaviour

| Event | Lanes and exits | Cash kiosk | Mobile money |
|---|---|---|---|
| Internet outage | unaffected | unaffected | new requests fail with a clear message; pending ones reconcile on reconnect |
| LAN outage (kiosk side) | unaffected | cash disabled; unconfirmed notes retried; credit slip after 60 s | unaffected |
| Site Service restart | lanes pause until back (existing behaviour) | as LAN outage; journal replays on reconnect | reconcile loop resumes; intents were committed before provider calls |
| PostgreSQL outage | lanes go to their existing fail-safe | server returns 503; as LAN outage | webhooks return 5xx; ClickPesa retries; reconciliation catches up |
| Kiosk restart during payment | — | journal replay before any screen | — |
| Validator disconnect | — | cash disabled; in-transit note → recovery | — |
| Printer failure | — | payment stands; operation code shown; reprint later | — |
| Delayed ClickPesa confirmation | exit refused until settled | — | reconciliation, late-success credit |
| Redis outage | in-memory fallback (existing) | none | none |

A vehicle exits only when the exit lane's own ledger read says it has paid.
An initiated mobile payment or an unconfirmed cash note never opens a barrier.

## Reconciliation

| Check | When | Source |
|---|---|---|
| ClickPesa pending intents | every 60 s (existing) | `reconcile_pending` |
| Kiosk device sequence gaps | on every note report and nightly | ledger `extra.device_seq` per device |
| Open cash operations older than 10 min | every minute | intents `provider_id='kiosk_cash'` still PENDING |
| Cash box count vs ledger | each cash-box collection | sum of `extra.note_value` per device since last collection |
| Attendant float | end of shift | sum of `extra.change_due` per device per shift |
| Cash exceptions | until resolved | `RECOVERY_REQUIRED` reports and revoked-device operations |
