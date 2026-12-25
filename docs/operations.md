# Running a site: services, logs and recovery

## The services

On a Site Server or Edge Node, Zirp runs as Windows services. They start with
Windows, run with nobody signed in, and restart on their own if they crash
(after 5 s, then 15 s, then 60 s).

| Service | What it does | Port |
|---|---|---|
| `SmartParkSiteService` | API, parking decisions, payments, alerts, lane sweeper | TCP 8760 |
| `SmartParkMediaService` | Camera streams, live video (MediaMTX) | TCP 8889, UDP/TCP 8189 |
| `SmartParkRecognitionWorker` | Plate recognition (FastALPR) | — |
| `SmartParkHvxHost` | 32-bit QY/HVX camera SDK host (or a sign-in task) | 127.0.0.1:8765 |
| `SmartParkPortal` | Back office and driver pay page | TCP 3000 |
| `SmartParkCache` | Shared cache (Redis), camera PCs only, when the release bundles it | 127.0.0.1:6391 |

The shared cache holds short-lived lane state that the Site Service and the
Recognition Worker both need, such as how many times the car at each camera
has been read. It keeps nothing on disk and is not a record: PostgreSQL is.
If it's stopped, Zirp carries on with each process's own memory and picks the
cache up again a few seconds after it's back. Its settings file is
`config\redis.conf`, rewritten on every install.

Ground-loop boards talk to the Site Service on UDP 8000. The installer opens
the LAN firewall ports for the local subnet only.

## zirpctl

All of these run from an administrator PowerShell:

```powershell
$z = "C:\Program Files\Zirp\bin\zirpctl.ps1"
& $z status                      # installed versions, role, service state
& $z services restart            # stop and start everything in the right order
& $z services stop
& $z services start
& $z backup -Label manual        # database dump now
& $z report                      # deployment report: logs\install\deployment-report-latest.md
& $z service-accounts status     # which Windows accounts the services use (below)
& $z lane-login list             # which database login each lane PC uses (below)
& $z rollback                    # back to the previous version
& $z rollback -RestoreDatabase   # ...and the database from before the update
```

Start menu shortcuts: **Zirp status and versions**, **Zirp logs** and **Zirp
startup check**.

## Fewer rights for services and lane PCs

Two settings, both off until you switch them on. Try each on one computer first
and take a car in and out before you do the next.

**Service accounts.** As installed, the services run as LocalSystem, and anyone
signed in to Windows can start and stop them. With

```powershell
& $z service-accounts restricted
```

each service runs under its own Windows account (`NT SERVICE\SmartParkSiteService`
and so on). It has no password and no administrator rights, and can write only
the folders under `C:\ProgramData\SmartParkEdge` it needs. Only administrators and
members of the local group **Zirp technicians** can start and stop Zirp;
everyone else can still see whether it runs. Add someone with:

```powershell
Add-LocalGroupMember -Group "Zirp technicians" -Member NAME
```

They sign out and in again. If a service doesn't run under its new account, the
command goes back to the old accounts by itself. The choice stays through
updates; uninstalling Zirp forgets it. Test afterwards: a car in and out,
barriers, photos, printing, live video and a backup copy to another computer.
To go back: `& $z service-accounts standard`. The nightly backup still runs as
SYSTEM, and a camera SDK host that starts at sign-in still runs as that user.

**A database login for each lane PC.** As installed, an Edge Node uses the
site's own database login, which may change everything. To give it one that can
only do a lane's work, see
[A login for each lane PC](database.md#a-login-for-each-lane-pc).

## Is it healthy?

From any browser on the LAN:

| URL | Tells you |
|---|---|
| `http://<server>:8760/health/live` | The Site Service is up |
| `http://<server>:8760/health/ready` | It's ready to take traffic |
| `http://<server>:8760/health/database` | The database link is fine |
| `http://<server>:8760/health/pipeline` | Per camera: frame age, reconnects, recognition state |
| `http://<server>:8760/metrics` | Numbers for a monitoring program (Prometheus format). Needs a signed-in account that may see hardware |

What to look at in `/metrics`:

| Number | Worry when |
|---|---|
| `zirp_queue_depth{queue="plate-events"}` | It stays above 0: reads wait to be decided |
| `zirp_lane_decision_seconds` | The 0.95 value passes a few seconds: a slow database, printer or barrier |
| `zirp_db_connections_in_use` | It stays at `zirp_db_connections_limit`: requests wait for a connection |
| `zirp_disk_free_ratio` | Below 0.20; below 0.10 make room now |
| `zirp_event_loop_lag_seconds` | The 0.95 value passes 0.25: video and screens stutter |
| `zirp_metrics_unreadable` | Above 0: a group of numbers couldn't be read |

## Logs

Everything is under `C:\ProgramData\SmartParkEdge\logs`:

| Folder | Contents |
|---|---|
| `logs\services\` | One log per service, rotated at 10 MB |
| `logs\install\` | Every install, update and rollback (`last-error.txt` explains a failed one) |

Lines worth searching for: `MANUAL OPEN` (barrier opened by hand), `ALERT`
(alert delivery), `stale` (old frames or events that were ignored on purpose)
and `RUNTIME` (heartbeat).

## Changing settings

Most settings are on screen in the desktop app, under **Settings**, and apply
without a restart:

| Tab | What's there |
|---|---|
| Site | Name, currency (tariffs use it too), timezone, date and time format, plate validation (also the recognition country), public address, support contact |
| Parking rules | Exit grace times, kiosk cash, text on the exit display, printer. On an installed site "take the ticket first" and "pay before exit" are always on and shown in grey |
| Recognition | Who triggers the camera pictures, the two-reads-per-car limit, the photo on the driver's receipt page, searching only inside the camera's own recognition area (off by default), looking for plates only when the picture moves (on by default; saves CPU) |
| Camera calibration | Each camera's zone, lines and minimum confidence |
| Mobile money | ClickPesa keys and switching on real money |
| Alerts | Who is told about manual openings and failed gate commands |
| Kiosks | For every Android kiosk: upload voice recordings and alert sounds, choose the look, volume, texts and what drivers may do |
| Integrations | SMS, e-mail and webhook connections, AI second opinion, network printer, public access and kiosks |
| Advanced | Plate reading, repeats, photo retention, video, cameras, gates and loops, logs, database link. These are used after a restart unless the screen says otherwise |

Every setting has a **?** beside it that folds out an explanation; **Show all
help** opens them all.

Each setting is in one place only. The search box in Integrations and Advanced
says where the others are. Values saved on screen are kept in the site
database and override `zirp.env`. Keys, passwords and values needed before the
database opens are kept in this server's `zirp.env` instead; with more than one
Zirp PC, set those in that PC's own file.

### Setting up e-mail

Settings > Integrations > E-mail. Save, then press **Send a test e-mail**.

- **Resend (recommended).** Create an account at resend.com, verify your
  domain under Domains, create an API key with "Sending access", then fill in
  the key and a From address on that domain. Before the domain is verified,
  `onboarding@resend.dev` works for mail to your own Resend address only.
- **Your own mail server.** Choose Gmail, Microsoft 365 or Zoho Mail to fill in
  the server, the port and the security, or type your own (587 with STARTTLS, or
  465 with SSL). Then add the user name and the password. Gmail and Outlook need an app password.
  The server's certificate is checked before the password is sent. A server on
  your own network without a real certificate needs "Check the server's
  certificate" switched off.

A site that already used a mail server keeps using it after an update. If its
certificate isn't valid, e-mail now stops with a message that says so.

Who receives the messages is under Settings > Integrations > Alert recipients.

### Setting up the owner digest

A daily or weekly e-mail with the site's money, cash, cars and open items. Set
up e-mail first. Then, under Settings > Integrations > Owner digest:

1. Add a recipient and press **Save digest**.
2. Press **Send a sample now** and look at the e-mail.
3. Switch on **Every day** or **Every week**, choose the time and save again.

It is about finished days: at 07:00 it tells about yesterday. Whoever is on the
list sees what the site earned, so Zirp asks for your password and tells the
alert recipients about every change. The page also says when the next one goes
out and whether the last one arrived at the mail server.

The link opens only on the site's own network or over its VPN. If phones can't
find the server by its name, type its network address in "Address of the back
office", for example `http://192.0.2.10:3000`.

### Setting up the AI second opinion

Settings > Integrations > AI second opinion. Create a key at
aistudio.google.com/apikey, save it and press **Test the AI**. The test sends a
drawn plate, never a real car. Real cars are only sent after "Allow real photos
to be sent" is switched on. The answer is shown on the Detections page and in
Live Gates; it never changes a plate, a fee or a barrier. The Site Server also
asks about cars read on other Zirp PCs, so the key is needed there only.

If a saved value ever stops a service from starting, set
`SMARTPARK_IGNORE_SAVED_SETTINGS=1` as a Windows system environment variable
and restart the services: Zirp then ignores the values saved under Integrations
and Advanced until you remove it.

What the setup wizard decides (role, database address, ports) stays in
`C:\ProgramData\SmartParkEdge\config\zirp.env`, where `zirp.env` also gives
the starting value for the on-screen settings. Each setting starts with
`SMARTPARK_`. Editing the file needs an administrator. After a change, restart
the services:

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1" services restart
```

There's also a small helper that lists and checks settings, and hides secret
values:

```powershell
cd "C:\Program Files\Zirp\current"
.\python64\python.exe -m app.cli env list --changed
.\python64\python.exe -m app.cli env check
```

Most day-to-day settings (tariffs, parking rules, calibration, mobile money,
alerts) are in the desktop app under **Settings**, not in the file.

## Entry tickets

Settings → **Tickets** in the desktop app (needs *settings.manage*) decides
how the printed entry ticket looks. Changes apply to the next ticket; no
restart.

| Setting | What it does |
| --- | --- |
| Language | English, Kiswahili, or both (labels side by side, each instruction in both) |
| Paper | 80 mm roll (48 characters a line) or 58 mm roll (32). Pick the roll in the printer, or lines break badly |
| Ticket size | Small (the default) or Large: taller words and a QR of up to about 3.7 cm. Both fit either roll |
| Blank paper before the cut | How far the paper is pushed out before the blade falls (30 mm). Raise it when the last words of a ticket come out on the next one; lower it when the ticket ends in too much white |
| Lines under the name | Up to 3: address, phone, TIN… The name itself is the site name from the **Site** tab |
| Lines at the bottom | Up to 3: "Thank you · Asante", opening hours, the lost-ticket charge… |
| Help phone | Printed as "Help: …" / "Msaada: …" |
| Show rate, gate, reference, "scan it at the exit" line | Hide what your site doesn't need. Keep the reference if drivers type tickets at the kiosk |

The small ticket is about 10 cm long with a QR of about 2.3 cm. A smaller QR
stops scanning when the print head is worn or the paper is creased.

**Preview** renders a sample ticket (plate `T123ABC`, not a real visit) with
the changes you haven't saved yet and opens it in the browser, laid out line
for line like the thermal print. Parking rules → **Print test ticket** prints
one on the real printer at the chosen paper width.

**Which printer.** Settings → Parking rules → *Ticket and receipt printer*
lists what is connected to the computer whose Zirp service this app talks to:
the **Site Server**, or on a lane PC (Edge Node) that PC itself. Each of them has its own
printer, its own test tickets and its own alerts; a printer plugged
into a lane PC is not there. After plugging one in, press **Look again**.

| Printer | How the ticket is sent |
| --- | --- |
| USB ticket printer (58 or 80 mm, ESC/POS) without a Windows driver | Straight to the USB port. It is listed as "USB printer" with its port |
| Ticket printer that Windows has a printer for | ESC/POS through Windows |
| Office printer (A4, Letter) | One page through its own driver. It cannot cut, and has no roll |
| Network ticket printer | Its address is under Settings → Integrations |

A USB printer that is not listed at all is not seen by Windows either: try
another cable or socket, and look in Device Manager. A few cheap models show
up as a serial (COM) port; those need their maker's Windows driver.

### Opening the gate when the ticket is taken

The rule *Print, wait until the driver takes it, then open* needs a printer that
reports a taken ticket. Not every ticket printer has that sensor. To find out:

1. Do this when no cars are coming, with no old ticket hanging in the printer.
   Settings → Parking rules, choose the printer, press **Print test ticket**.
2. Leave the ticket in the printer until **Ticket-taken signal** says *Take the
   ticket now*, then pull it out.
3. *Working* means the gate can wait for it. Some printers need a second test
   ticket to make sure. *Does not report* means staff would have to let every
   car in; use *Print and open* with such a printer.

At the gate Zirp has to see the ticket in the printer and then see it gone. A
printer that is switched off, unplugged, open or out of paper never opens the
gate. When the ticket is not taken within 3 minutes, or the printer stops
answering, the gate stays closed and the visit asks for staff in Sessions.
Test again after changing the printer.

### Gate alerts: a ticket left, paper low, paper out

Every computer where staff is signed in to the desktop app shows a line and
sounds a buzzer through its speakers when:

| Alert | When | Sound |
|---|---|---|
| Ticket not taken | it hangs in the printer for 20 s (Settings → Parking rules) | every 10 s |
| A car waits for staff | its ticket failed or was not taken | every 10 s |
| Paper out | the printer has no paper | every 10 s |
| Printer open | the cover stays open for 30 s | every 10 s |
| Printer stopped | it neither prints nor answers for 20 s | every 10 s |
| Paper low | the roll is almost finished | every 15 min |

**Silence** stops the sound on that computer until something new happens. View →
*Sound for gate alerts* turns it off on that computer. Turn up the speakers.

The alerts start working after one **Print test ticket**: only a printer that
answered then is asked again, because an office printer would print the question.
Do it again after changing the printer. A printer without a sensor simply never
raises that alert.

**Other hardware later.** The parts do not know each other:

- *Reading a printer:* `app/infrastructure/hardware/printer_state.py`. ESC/POS
  printers work as they are; another kind needs one reader in `READERS`.
- *What is wrong now:* `app/services/device_alerts.py`. A new sensor, such as an
  ESP32, calls `report(source, problems)`.
- *Who is told:* the desktop reads `GET /device-alerts`, which also gives one lamp
  colour (`red`, `amber`, `green`) and `buzzer` (`true`, `false`). A buzzer or a
  light on an ESP32 registers with `add_output`.

The same settings are on the API: `GET`/`PATCH /settings/ticket`, and
`GET /settings/ticket/preview` (saved) or `POST` with a draft.

## Cash kiosk: when a driver calls the attendant

The kiosk speaks English or Kiswahili (the driver switches at the top right;
each new driver starts in the site's language, Settings → Site). It sends a
driver to the attendant in these cases:

| The kiosk says | What happened | What you do |
| --- | --- | --- |
| **Change: TZS …** | The last note was more than was owed | Give that change from the float. The receipt prints "Change given" |
| **Keep this slip** (credit slip) | The Site Server stopped answering with cash already in the box | Keep the driver's slip. The kiosk retries on its own; when the server is back, check the visit in Sessions. The slip is not a paid receipt |
| **Please call the attendant** + Reference | The note reader faulted, or a note needs checking | Look up the reference under Payments; nothing uncertain is credited automatically |
| **Cannot take cash** | Nothing is owed, or another kiosk is already taking payment for this visit | Check the visit in Sessions |
| **Receipt was not printed** | Printer out of paper or jammed | Fix the printer and press **Reprint receipt** on the kiosk |

A driver who walks away mid-payment is timed out after 2 minutes; whatever was
inserted is already credited. The screen returns to the start after a short
countdown (any touch gives more time), and the next driver never sees the
previous car's photo.

## What happens when things fail

| What fails | What Zirp does | What you do |
|---|---|---|
| A service crashes | Windows restarts it | Check its log if it keeps happening |
| Power cut during a barrier command | The command shows as *interrupted*; it's never re-sent blindly | Check the lane, retry from the desktop if needed |
| Power cut between a manual opening and its alert | The alert is still sent once the server is back | Nothing |
| A camera drops off the network | Reconnects in the background; the camera shows as disconnected | Check cable and power if it doesn't come back |
| Internet is down | Cash, kiosk, gates and exits keep working; mobile money and alerts wait | Nothing; they catch up |
| An update fails its health check | The previous version is switched back automatically | Read `logs\install\last-error.txt` |
| A database restore file is broken | Nothing is changed (one transaction) | Use another backup |

## Rebooting

After a reboot the services start on their own, before anyone signs in. Only
the camera SDK host waits for a sign-in, if you didn't install it as a service
(see [install.md](install.md#pick-a-role)). `tools\Test-RebootRecovery.ps1`
checks a planned reboot end to end.

## Changes that ask for the password again

A desktop is often left signed in at a counter, so these changes ask for the
password once more: mobile-money settings, alert settings and test messages,
integration keys, barrier, gate, camera-connection and database settings, the
public address, users and roles, and adding or approving a kiosk. After that the
same sign-in is not asked again for five minutes. Tuning settings, such as plate
reading and video, never ask.

Desktops older than the Site Server do not know this question and show an error
instead; update them together with the server.

## Passwords and two-step sign-in

A password needs at least 10 characters. Common ones (`P@ssw0rd2026!`), only
numbers, repeated pieces, and ones that contain the user name are refused. This
applies when a password is set; existing ones keep working.

A password that somebody else chose works for one sign-in: the first-run
password, the one from **Reset administrator**, and one an administrator sets for
another person under Users. Zirp then asks for a new one and allows nothing else
until it is saved. A new user's first password is not included. The web portal
can't change passwords: do it in the desktop or the web console.

Anyone who can change settings or users can turn on a second step under
**Actions → My sign-in** in the desktop: scan the QR code with an authenticator
app and type the code it shows. It needs no internet. Write down the ten recovery
codes; each works once instead of the phone. The phone and the Site Server must
show the same time, to about half a minute.

If the phone and the codes are lost, an administrator runs this on the Site
Server; the password stays the same:

```powershell
zirpctl reset-second-factor -User NAME
```

The secret is kept in the Site Server's own secret store, not in the database.
After moving the database to another server, use a recovery code or the command
above, then turn it on again.

## The audit log

Each entry names the person, the time, the address the request came from and the
name of the desktop computer. A changed key is written as two short fingerprints
(`ab12 -> cd34`), never as the key.

About once a minute the Site Server seals new entries with a key kept in its own
secret store. `GET /audit/verify` (for anyone who may read the log) checks all
seals and answers `"ok": false` when a sealed entry was changed or removed in the
database. Restoring an older backup is reported the same way, because the newest
entries are then really missing. After moving the database to a new server, older
entries are counted as `sealed_by_earlier_server`: that server's key is gone, so
they can no longer be checked.

## What the owner is told

Everyone under **Settings → Integrations → Alert recipients** also gets a message when somebody changes
mobile-money settings, switches real money on or off, changes alert settings or
other protected settings, changes the public address or the barrier switch in
Developer Playground, adds, changes or removes an administrator, changes anybody's
roles, adds or approves a kiosk, or types three wrong passwords when asked to
confirm. The message says what, who, when and from which computer, never a key.

These messages go out even when alerts are switched off, and a recipient who was
just removed still gets the one about it. They use the same SMS, e-mail or
webhook settings: if those are what was broken, the message waits in the queue,
and the change is still in the audit log.
