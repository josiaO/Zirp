# Installing and updating Zirp

Zirp ships as one Windows installer, `Zirp-Setup-<version>.exe`. It carries
everything it needs: Python, the recognition models, the camera SDK, FFmpeg,
MediaMTX and the web portal. You don't need Python, Node or Git on the site PC,
and you don't need internet during installation. It installs the compiled program, not its source code.

**Download:** grab the latest installer from the
[Releases page](https://github.com/josiaO/Zirp/releases). Each release
also has a `.sha256` file so you can check the download is intact:

```powershell
Get-FileHash .\Zirp-Setup-<version>.exe -Algorithm SHA256
```

The hash should match the one in the `.sha256` file and in the release notes.

> Until a release is code-signed, Windows SmartScreen may say "Unknown
> publisher". A signed release names its publisher in the Windows prompt; a new
> signature can still bring the SmartScreen warning until enough people have
> installed it. Click **More info → Run anyway** after you've
> checked the hash.

## Before you start

| You need | Why |
|---|---|
| Windows 10 (1809 or later) or Windows 11, 64-bit | The installer refuses older systems. |
| An administrator account | Zirp installs per machine and registers Windows services. |
| PostgreSQL on the Site Server | The site database. The installer brings PostgreSQL 18 and sets it up by itself. If the PC already has PostgreSQL, Zirp uses that; see [database.md](database.md). |
| 2 GB free disk at least | Photos and database backups grow over time; plan for more. |
| A fixed LAN IP for the Site Server | Every other PC, camera and kiosk talks to it. Use a static address or a DHCP reservation; see [Network](#network). |

Everything runs on the local network. Internet is only needed for mobile-money
payments (ClickPesa) and optional cloud backups, and even without it gates,
kiosks, cash and exits keep working.

## Pick a role

The installer asks what this computer does on the site. The same names are
used in the installer, the setup wizard and these guides:

| Role | What it runs | Database | Use it for |
|---|---|---|---|
| **Site Server** | Site Service, portal, backups, plus media, recognition and camera SDK host | Hosts the site's PostgreSQL database | A small site where one PC does everything |
| **Site Server (software only)** | Site Service, portal, backups | Hosts the site's PostgreSQL database | The central server when lanes have their own Edge Nodes |
| **Processing / Edge Node** | Site Service, media, recognition, camera SDK host for its gate | Uses the Site Server's PostgreSQL database; none of its own | A lane PC wired to cameras and barriers |
| **Operator Workstation** | Desktop app only | None on this PC | Cashier and supervisor desks |
| **Windows Payment Kiosk** | Full-screen kiosk screen | None on this PC | A driver-facing pay station that runs Windows |

The setup wizard shows Site Server for both Site Server roles (the installer
already decided whether cameras run on it) and one entry for Operator
Workstations and Windows Payment Kiosks, which connect to the Site Server the
same way.

The **Android cash kiosk** is a different product: an Android app for the
cash kiosk device, built from `android-kiosk/` and installed on that device.
The Windows installer does not install it. See [kiosk-install.md](kiosk-install.md).

A Site Server or Edge Node never silently falls back to a local SQLite file.
SQLite exists only as an explicit development, demo or evaluation choice on a
single Site Server; see [database.md](database.md).

For a kiosk, the installer asks which Windows account runs it. Use a dedicated
standard (non-admin) account that signs in automatically. Zirp starts full
screen when that account signs in and comes back if someone closes it.

For roles with cameras, you also choose how the 32-bit camera SDK host runs:
as a Windows service (works with nobody signed in) or when a user signs in. Use
the service option only once the camera model has been tested that way on site.

## Network

The setup wizard lists this PC's network adapters with their address, subnet,
gateway and whether DHCP assigned the address, and asks which one is on the
site LAN. It refuses disconnected, loopback and self-assigned (169.254.x.x)
adapters, and warns about DHCP addresses, virtual or VPN adapters and public
addresses. It never changes adapter, address, gateway or DNS settings; no
site address is built into Zirp.

Ports between the computers:

| On | Port | Used by |
|---|---|---|
| Site Server | TCP 8760 | Every Zirp computer (API) |
| Site Server | TCP 5432 | Edge Nodes (PostgreSQL), site subnet only |
| Site Server | TCP 3000 | Web portal in a browser |
| Site Server, Edge Node with cameras | TCP 8889, UDP/TCP 8189 | Live video to workstations |
| Edge Node | TCP 8760 | The Site Server (node API) |

The installer adds Windows Firewall rules for Zirp's own ports, open to the
local subnet only. Sign-in and staff screens also refuse any address outside
private networks ([payments.md](payments.md#publishing-the-pay-page-without-the-sign-in-page)).
PostgreSQL's rule is yours to add, also limited to the site
subnet ([database.md](database.md)).

## First install

1. Run the installer as administrator.
2. Pick the role (see above) and click through.
3. The installer copies the files and registers the services. On a first
   installation the services stay stopped until setup is finished (there is
   no database connection yet); on an update it waits until Zirp answers its
   health check and switches back if it doesn't.
4. Open **Zirp** from the Start menu. On a fresh site the setup wizard walks
   you through the site LAN adapter, the site details (name, site code,
   country, currency, timezone), the database connection and the first
   administrator account.
5. Sign in. After setup, the **Setup checklist** page opens.

### Setup checklist

The page shows what works and what is still to do: database, cameras, barriers,
ticket printer, payment kiosk, mobile money, alerts, backup and free disk
space. Each part has a button to the place where you set it up. Anyone who may
change the site's settings can open it later from the page bar.

**Testing a barrier:** close the lane first, so nobody and no car is under the
barrier. Press **Test this barrier**, tick that the lane is closed, and open
it. Zirp then asks whether you saw it open; only a "Yes" makes it ready. The
test is recorded as a manual opening with your name. Check that the barrier is
down again before you open the lane. After a change of camera or controller,
the barrier has to be tested again.

If setup is interrupted (power cut, window closed), open Zirp again: the
wizard says the previous setup did not finish and resumes safely. Existing
site data and administrators are never deleted, and a database that already
holds data is backed up to `backups\pre-setup` before it is upgraded.

Changing the name, site code, country or currency of a site that already has
them needs the **I am authorized to change this site's identity** box; without
it setup stops before writing anything.

## Deployment report: is it really working?

After every successful installation or update, and whenever you run

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1" report
```

Zirp writes `C:\ProgramData\SmartParkEdge\logs\install\deployment-report-latest.md`
(and a `.json` copy, plus a dated pair). It checks only what applies to this
computer's role and gives one overall result:

| Result | Meaning |
|---|---|
| Installation Failed | Program files or services are missing, or the last installation was interrupted. Run the installer again or roll back. |
| Configuration Incomplete | Installed, but setup is not finished or something it needs does not answer (database, Site Server, a stopped service). Each failed check says what to do. |
| Installation Successful | Installed, configured and connected, but not yet **proven** in daily operation. |
| Operationally Verified | Also proven by recorded operation: on a Site Server every gate is in production with barrier commands accepted in the last 7 days and every camera has read plates; on an Operator Workstation the paired Site Server answers and is the right one. |

Hardware is listed per device as Not configured, Configured, Connected,
Tested, Operational or Error, from what Zirp has recorded (camera contact
and plate reads, verified barrier control, accepted barrier commands). A
device is never "Operational" just because it is set up. Receipt printers,
QR scanners, RFID readers and cash devices are checked on the kiosk or
workstation they are attached to; a Windows Payment Kiosk therefore stops at
Installation Successful. Mobile money shows Simulated, Incomplete,
Configured or Live enabled; only a real payment and its callback prove it.

The report never contains passwords, API keys or other credentials.

## Updating or repairing

Run the newer installer on the PC. When Zirp is already installed it asks:

- **Update to Zirp x.y.z (keep role and settings)**: the normal choice.
- **Repair Zirp x.y.z**: shown when you run the same version again. It puts
  the program files back without touching your settings.
- **Change the role or options of this computer**: shows the role pages again
  before updating.

During an update the installer:

1. stops the Zirp services,
2. backs up the database (`C:\ProgramData\SmartParkEdge\backups\pre-upgrade`),
3. installs the new version next to the old one,
4. switches over and checks Zirp is healthy,
5. **switches back to the previous version automatically** if it isn't.

Your settings, database, photos and payment keys live in
`C:\ProgramData\SmartParkEdge` and are never replaced by an update.

### Silent install for IT

```powershell
.\Zirp-Setup-<version>.exe /VERYSILENT /ROLE=OPERATOR
```

Add `/RECONFIGURE=1` to show the role pages again on an update.

### Installing other PCs on the LAN

Once a Site Server is installed it keeps a copy of its installer and serves it
to the rest of the site, so you don't need a USB stick:

```
http://<site-server-ip>:8760/downloads/zirp-setup.exe
```

There's also a link on the web sign-in page.

## Where things go

```
C:\Program Files\Zirp\
    versions\<version>\     one complete release per folder
    current                 points at the active version (every service uses it)
    bin\zirpctl.ps1         the control tool
C:\ProgramData\SmartParkEdge\
    config\zirp.env         site settings (ClickPesa keys, camera options, ...)
    config\portal.env       portal settings
    backups\pre-upgrade\    database dump taken before every update
    backups\pre-setup\      database dump taken before setup upgrades an existing database
    deployment.json         this computer's role and database connection
    logs\                   service logs, install logs
    logs\install\           zirpctl logs, history.jsonl, deployment reports
```

## Rolling back

If something is wrong after an update, go back to the previous version from an
administrator PowerShell:

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1" rollback
```

That changes the program only. To also put the database back the way it was
before the update (this throws away visits and payments recorded since):

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1" rollback -RestoreDatabase
```

If an installation was interrupted part-way (the deployment report and
`zirpctl status` say so), running the same installer again repairs it, and a
healthy rollback also clears the warning.

More `zirpctl` commands are in [operations.md](operations.md).

## Troubleshooting installation

Start with the deployment report (`zirpctl report`, see above): every failed
check names the cause and the fix. Every message the installer and `zirpctl`
can show, with its cause and fix, is in
[installation/troubleshooting.md](installation/troubleshooting.md). On a site
with Edge Nodes, **upgrade the Site Server first, then the Edge Nodes**. The
files behind it:

| File | What it holds |
|---|---|
| `logs\install\last-error.txt` | The error the installer showed |
| `logs\install\zirpctl-<time>-<command>.log` | Everything one zirpctl run did |
| `logs\install\history.jsonl` | Activations, failures, rollbacks, interrupted installs |
| `logs\install\deployment-report-latest.md` | The latest deployment report |
| `logs\services\<service>*.log` | Why a service stopped |

| Symptom | Likely cause | What to do |
|---|---|---|
| Installer says the activation failed and it switched back | The new version did not pass its health check, or its services could not be registered | Read the first sentence of the reason and the activate log; the previous version is running, nothing was lost. |
| "Error creating service!" / "marked for deletion" | A window (Services, Task Manager, Event Viewer) holds the old service open | Close them and run the installer again; if it repeats, restart the PC first. |
| Edge Node: "requires the Site Server database schema to be current" | The Site Server is still on the older version | Upgrade the Site Server first, then the node. |
| "An earlier activation ... did not finish" | Power cut or the installer was closed mid-way | Run the same installer again; it repairs the activation. |
| Wizard: PostgreSQL not found | PostgreSQL is not installed on this PC, or its service is stopped | Run the installer again (**Repair**) for Zirp's own server, or start your `postgresql-x64-<version>` service; see [database.md](database.md). |
| Wizard: password authentication failed / no pg_hba entry | Wrong login, or PostgreSQL does not allow this computer | The wizard's "What to do" text says which; [database.md](database.md) has the failure table. |
| Edge Node: Site Server not reachable / timed out | Firewall on the Site Server, wrong address, or the Site Server is off | Check the [port table](#network) and that the Site Server has a fixed address. |
| Zirp starts with "role does not match the installation" | The saved setup is for another role than the one picked in the installer | Click **Run setup**: it is locked to the installed role. To change the role on purpose, run the installer and choose "Change the role or options of this computer". |
| Setup stopped: "the Microsoft VC++ x64 runtime does not work on this PC" | The runtime is missing or damaged; the installer tried to install it again and the plate recognition libraries still do not load | Install `vc_redist.x64.exe` from Microsoft, restart Windows if asked, run setup again. |
| Warning: "the camera vendor SDK does not load" | The VC++ 2005 x86 runtime is missing (its log is `logs\install\vc2005-x86-msi.log`) | Install the Microsoft Visual C++ 2005 SP1 x86 redistributable and run setup again. Cameras that do not use the vendor SDK are not affected. |
| Wizard refuses the network adapter | Disconnected, self-assigned (169.254.x.x) or loopback | Connect the LAN cable or fix the address, then Refresh. |
| Report: "Site LAN address ... is no longer on this computer" | DHCP gave the Site Server a new address | Create a DHCP reservation or set a static address; rerun setup. |
| Report: Installation Successful, not Operationally Verified | Hardware not proven yet | Expected until gates are in production, cameras have read plates and barriers have been opened by Zirp. The report lists each device's state. |

## Uninstalling

Use **Settings → Apps → Zirp → Uninstall**. Services, tasks, firewall rules and
program files are removed. Site data in `C:\ProgramData\SmartParkEdge` stays:

- On an Operator or Kiosk PC you're asked whether to delete it (default: no).
- On a Server or Edge Node it's never deleted automatically, because the site
  database references the photos stored there. For a full factory reset run
  `zirpctl purge-data -Force` before uninstalling.

## Next steps

- Connect the cameras: [cameras.md](cameras.md)
- Wire the barriers and ground loops: [gates-and-loops.md](gates-and-loops.md)
- Set up payments: [payments.md](payments.md)
