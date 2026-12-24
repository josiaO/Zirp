# Desktop app as the one admin tool

Status: December 2026. This compares the Zirp desktop app with the two web front ends: the **browser console** (`app/web`, served by the Site Service at `/`) and the **portal** (`portal/`, Next.js). It records what the desktop app lacked, what was added, and what retiring the web front ends would take.

## One source of truth

There is one database per site: PostgreSQL on the Site Server. None of the front ends opens the database. They all call the Site Service API, and the API reads and writes PostgreSQL.

| Computer | Runs a Site Service? | How its front ends reach the data |
|---|---|---|
| Site Server | Yes (Windows service "Zirp Site Service", `python -m app.site_service`) | Desktop, browser console and portal call `http://<server>:8760`. |
| Edge Node | Yes. Same service, installed for the node's role. It connects directly to the Site Server's PostgreSQL. A node set to SQLite is sent back to setup and does not start. | The desktop calls the node's own Site Service, which serves only the gate assigned to that node. Site-wide administration (node assignment, modules) stays on the Site Server. |
| Operator workstation | No. It runs no local API, database, camera or recognition process. | The desktop and browser call the Site Server's API over the LAN. |

### Why a delete in the desktop still showed in the web console

Deleting a kiosk that has already taken money cannot remove its rows: the cash and payment records point at it. The kiosk is therefore kept with status `DELETED`, and its sign-in account (`kiosk-device:<id>`) is kept as `DISABLED`. `GET /kiosk-devices` already left `DELETED` kiosks out. `GET /users`, however, returned every account. The desktop's Users page hid kiosk accounts **in the client**, while the browser console listed what the server sent. So after a kiosk was deleted in the desktop, its account was still listed in the browser console's Users & Roles. The deployment report also counted deleted kiosks as devices and kiosk accounts as users.

The data was never out of step. The two clients filtered the same rows differently.

**Fix: the server decides what is listed, for every client.**

- `GET /users` leaves kiosk service accounts out (`app/services/users.py`).
- `PATCH /users/{id}` and `DELETE /users/{id}` refuse a kiosk account with 409, "manage it under Kiosk devices". This stops a people screen from deleting a kiosk's account and breaking the kiosk.
- New user names may not start with `kiosk-device:`.
- The deployment report skips deleted kiosks and counts only accounts that belong to people.
- The desktop's own client-side filter is removed.

Tests: `tests/test_one_source_of_truth.py`.

## Feature comparison

✓ = already in the desktop app · **added** = brought into the desktop in this change · n/a = no backend behind it, or not an admin task.

### Browser console (`app/web`)

| Web page or control | Desktop |
|---|---|
| Dashboard, Live Gates, Detections, Sessions, Payments ledger, Vehicles (incl. bulk import and delete), Reports and CSV export, Setup Wizard, Gates, Users & Roles, Kiosk devices, System Health, Settings, Hardware Lab, Testing & Simulation, camera add, edit and calibration, camera-to-gate assignment, plate correction, admit without receipt, kiosk receipt payment | ✓ |
| Manager home, the list behind each number, one item, trends (back office) | ✓ (Manager) |
| Tariffs & Schedules: edit tariff | ✓ (Settings → Tariffs) |
| Tariffs: **quote a stay** (`/fees/quote`) | **added** (Settings → Tariffs → Try the tariff) |
| **Lane assignment: Edge Node → gate** (`/nodes`, `/nodes/{id}/assignments`) | **added** (Settings → Lanes & modules). Also added: unassign, and revoke a node, which the API already supported. |
| **Module profile / custom modules** (`/modules`, `/modules/profile`, `/modules/enabled`) | **added** (Settings → Lanes & modules). Required dependencies are added the same way the console added them. |
| Developer controls (switches) | ✓ (Settings → Developer) |
| **Developer: record counts, delete test captures and sessions** (`/developer/summary`, `/developer/*/bulk-delete`) | **added** (Settings → Developer → Test data) |
| Alerts, Incidents, Watchlists pages | n/a: static placeholders in the console with no API behind them. Alert settings are ✓ in Settings. |

### Portal (`portal/`)

| Portal page | Desktop |
|---|---|
| `/admin` overview, sessions, reports, CSV export, subscription applications and plans | ✓ |
| `/admin/payments`: ledger | ✓ |
| `/admin/payments`: **provider health and "Check pending now"** (`/payments/health`, `/payments/reconcile`) | **added** (Payments page → Mobile money provider) |
| Public pages: pay page `/p`, `/s`; apply `/apply`, `/a`, `/m`; ClickPesa webhook pass-through | n/a: these are for drivers and the payment provider, not for staff. They must stay on the web. |

New code: `app/desktop/admin_tools.py`. Tests: `tests/test_desktop_admin_tools.py`.

## Retiring the web front ends (not done; the decision is yours)

**Browser console (`app/web`)**: nothing in day-to-day or admin work needs it any more. To retire it:

1. Stop serving `index.html` and `/assets/*` from the Site Service (`app/api/runtime_parts/01_bootstrap.py`). Keep `/assets/zirp-logo.png` if receipts use it.
2. Remove the browser entry point `app/web/launch.py` and any Start-menu shortcut the installer creates for it.
3. Remove the desktop's "Open web console" button (`SettingsPage.open_web`).
4. Check the tests that load the console's HTML or JS, and the docs that point at it.
5. Note that Linux sites then need the PySide desktop app, which runs on Linux too, instead of a browser.

**Portal**: retire only its `/admin` section (`portal/app/admin`, `portal/components/admin`). The public pay page, subscription pages and webhook pass-through must stay, unless they move into the Site Service. That would be a separate project, and it also means exposing the Site Service to drivers' phones.
