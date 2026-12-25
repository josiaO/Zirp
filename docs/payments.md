# Payments

Zirp takes payment in three ways:

- **Cash** at a cashier desk or an attended kiosk
- **Mobile money** (M-Pesa, Mixx by Yas, Airtel Money, HaloPesa) through **ClickPesa**,
  our only mobile-money provider
- **Bank**: a control number from ClickPesa that the driver pays at the bank
- **Pay page**: the driver scans the QR code on the receipt and pays from their
  phone

Cash and the kiosk work with no internet at all. Mobile money obviously needs
the internet, but if it drops, cash still works and exits keep running.

## How a payment is recorded

Every payment ends up as one row in an append-only ledger. The rules that keep
the money right:

- **The server computes the amount.** A browser or phone never says how much
  to charge. Zirp works out what's outstanding on the visit and asks for
  exactly that.
- **A provider payment is recorded once.** Each one is keyed on ClickPesa's
  own transaction ID and on our request reference. A webhook that arrives
  twice, a webhook plus a status check, or two at the same moment still give
  one ledger entry. We test that against PostgreSQL with 8 simultaneous
  deliveries.
- **Webhooks are verified.** The checksum is checked and Zirp then asks
  ClickPesa for the payment status itself. Amount, currency and reference must
  all match what we requested.
- **Cash is confirmed by a person.** Only a signed-in operator can record cash.
  A double click on "paid" is recognised and recorded once. If the operator
  types more than is owed, the visit is credited what it owes and the rest is
  shown (and recorded) as change.
- **A cash kiosk with a banknote validator reports every note.** Each note
  that reaches the cash box is recorded once, however often the kiosk retries,
  and anything above what's owed is recorded as change for the attendant to
  hand back. Notes the kiosk isn't sure about go to a supervisor, never
  straight to the visit. See `docs/architecture/payment-api-contracts.md`.

## Daily close

Whoever took cash counts it on the page **Daily close**, on the desktop or in the
back office. The page says how many cash payments there were, and shows the
expected amount only after the count is saved. A supervisor or administrator
then approves the count; never the person who took the cash or entered the count.
They also see who has not counted yet, and can count a kiosk's cash box.

A wrong count is not changed. **Correct** adds a new count with a reason, and
another person approves that one. The database refuses to change or remove a
count. Cash stays "at risk" in the Manager view until its count is approved.

## Exit grace

After paying, a driver gets time to walk back and drive to the exit without
being charged again: **15 minutes** by default. Change it under **Settings →
Parking rules**. Set it to 0 to re-quote at the exit. If the grace runs out,
the visit reopens and the extra time is charged.

## Setting up ClickPesa

Get the client ID, API key and checksum key from your ClickPesa dashboard, then
enter them under **Settings → Integrations → Mobile money** in the desktop app. Setting up a
PC by script instead? The same values go in
`C:\ProgramData\SmartParkEdge\config\zirp.env`:

```
SMARTPARK_PAYMENTS_MOBILE_PROVIDER=clickpesa
# The API key and checksum key: Settings -> Integrations -> Mobile money, or
# "python -m app.cli env set". A line here is moved to the secret store at the next start.
SMARTPARK_CLICKPESA_CLIENT_ID=...
SMARTPARK_CLICKPESA_API_KEY=...
SMARTPARK_CLICKPESA_CHECKSUM_KEY=...
SMARTPARK_PUBLIC_BASE_URL=https://pay.your-site.co.tz
```

ClickPesa needs to reach the webhook, so the pay page and
`/api/webhooks/clickpesa` must be reachable from the internet through
`SMARTPARK_PUBLIC_BASE_URL`. Everything else stays on the LAN.

### Trying it without money: test money

**Settings → Integrations → Mobile money → Test money** runs the whole payment
page on the Site Server. ClickPesa is not used, no phone gets a prompt and
nobody is charged; the keys stay saved for later. A phone payment is confirmed
after about 5 seconds, a bank payment after about 20. Test payments are marked
as tests and left out of every total, **but the exit opens as if they were
real**, so choose ClickPesa again before drivers use the site. A ClickPesa
request that was still open when test money was chosen is followed until it is
settled or runs out: that money is real.

The driver cannot choose the provider; the page always uses the site's choice.

### Bank payment (control number)

Tick **Offer bank payment with a control number**. The pay page then has a
*Bank* choice that gives a 12-digit number for exactly what is owed (ClickPesa
BillPay). According to ClickPesa it can be paid at CRDB (SimBanking, internet
banking, Wakala, branch).

- Your ClickPesa account must have BillPay. There is no test server at
  ClickPesa: pay one small amount yourself before you offer it to drivers.
- Zirp shows the same number again while the amount is the same. When the fee
  has grown, the driver pays by phone, or 30 minutes pass, the number is closed
  at ClickPesa. Money that was already on its way is still credited.
- Subscriptions are paid by phone or at the office, not by control number.

### Making the pay page and the callback reachable

A site on a local network can't be reached from the internet until something
connects the two. **Settings → Integrations → Internet access** guides you
through it, and nothing is published until you do this:

1. Choose a name on your own domain, such as `pay.example.com`, and save
   `https://pay.example.com` as the public address.
2. Connect the name to the Site Server. Two recipes are on the screen: Cloudflare
   Tunnel, which needs no change to your router, and Caddy, a reverse proxy for a
   site with a fixed address. Both forward to `http://localhost:8760`.
3. Press **Allow only the payment pages**. Through that name the server then
   answers only the paths the screen lists. It works at once, without a restart.
4. Press **Check from the internet**. The server calls its own public address and
   tests three things: that the name leads to this server, that ClickPesa's
   callback gets through, and that no staff page answers.
5. Open the address on a phone with Wi-Fi off, then give ClickPesa the callback
   address. The **Copy** button is next to it.

If your own network answers for the public name with a local address, the check
says so and can't decide; use the phone. To offer subscriptions as well, forward
the name to the portal on port 3000 instead of 8760. Never forward the kiosk
port, cameras, PostgreSQL or remote desktop.

A tunnel that is managed with a `config.yml` can limit the paths itself too:

```yaml
ingress:
  - hostname: pay.example.com
    path: ^/(p|s|api/public)/|^/api/webhooks/clickpesa$|^/manual-opens/[0-9]+/photo\.jpg$
    service: http://localhost:8760
  - service: http_status:404
```

### Publishing the pay page without the sign-in page

The pay pages share a port with the staff screens: 3000 on the portal, 8760 on
the Site Service. The staff screens and sign-in answer only private (LAN)
addresses and this computer, so a tunnel to either port publishes the payment
pages only. Everyone else gets "Not Found". To allow only the office network, or
to add a VPN, set **Networks for staff screens** in the control center, or
`SMARTPARK_ADMIN_NETWORKS=192.168.1.0/24,10.8.0.0/24`, then restart the Site
Service. If the list is wrong, the Site Server itself still gets in.

Your tunnel or proxy must report the visitor's address. Cloudflare Tunnel and
Caddy do; for nginx see [the portal's README](../portal/README.md#drivers-from-anywhere-staff-from-the-site-only).
One that reports nothing looks like a computer on the site: with such a proxy,
also list the public name under **Public host names** (for a tunnel to the Site
Service) and block `/admin` and `/api/zirp` in the proxy (for the portal). To
check, open `https://<your pay address>/admin` on a phone with Wi-Fi off. It must
say "Not Found".

Once the public address starts with `https://`, the portal's staff sign-in is
kept only over https. Staff on the LAN who used `http://<server>:3000/admin` then
need the https address, or the server's own screen (`http://localhost:3000/admin`).

### Switching on real money

Keys alone don't collect money. That's deliberate, so a test setup can't charge
anyone by accident. **Settings → Integrations → Mobile money** shows the mode:

| Mode | Meaning |
|---|---|
| `UNCONFIGURED` | No keys yet |
| `MOCK` | Pointed at a test server; no real money can move |
| `LIVE_DISABLED` | Keys saved, real collection still switched off |
| `LIVE` | Real payments |

To go live, tick both boxes under **Mobile money** ("Collect real money
with ClickPesa" and the confirmation). In `zirp.env` they are:

```
SMARTPARK_CLICKPESA_LIVE_ENABLED=true
SMARTPARK_PAYMENTS_LIVE_PROVIDER_CONFIRMED=true
```

Zirp then names the provider and the address ClickPesa reports payments to, and
asks once more. The audit log records who agreed and when.

Saving the tab applies at once; after editing `zirp.env` by hand, restart the
services.

## Testing without real money

We ship a ClickPesa mock with the same API, a fake phone where you approve or
decline the USSD push, and switches for late, duplicated or forged webhooks:

```powershell
cd "C:\Program Files\Zirp\current"
.\python64\python.exe -m app.mock_services.clickpesa --port 9100
.\python64\python.exe -m app.cli env preset mock-payments
```

Open `http://127.0.0.1:9100/phone` to play the driver and
`http://127.0.0.1:9100/admin` to inject faults.

## Receipts

The entry receipt carries a QR code tied to the visit. Scanning it at a cashier
desk or kiosk finds the visit straight away. Scanning it with a phone opens the
pay page. Entry photos aren't shown on the public receipt page by default.
