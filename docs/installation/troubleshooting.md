# Installation and upgrade problems: causes and fixes

This is the full list of what can go wrong while Zirp is installed, updated,
repaired, rolled back or removed, with the message you see, why it happens and
what to do. The short version is in [install.md](../install.md#troubleshooting-installation).

Every command below runs in an **administrator PowerShell**. `zirpctl` means:

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1"
```

## First, where to look

| File (under `C:\ProgramData\SmartParkEdge\logs`) | What it tells you |
|---|---|
| `install\last-error.txt` | The exact error the installer showed |
| `install\zirpctl-<time>-activate.log` | Every step of that installation, in order |
| `install\history.jsonl` | One line per activation, failure, rollback |
| `install\deployment-report-latest.md` | What is installed, running and connected now |
| `services\SmartParkSiteService*.log` | Why the Site Service stopped or would not start |
| `crash-SmartParkSiteService.log` | The last crash, with its traceback |
| Windows **Event Viewer → Windows Logs → System**, source *Service Control Manager* | Services installed, crashed, restarted (events 7045, 7031, 7000) |

`zirpctl status` shows the active version, the role and each service.

## How an installation runs

Knowing the order tells you how far it got and what was changed:

1. **Copy**: the new version goes into `C:\Program Files\Zirp\versions\<version>`
   next to the running one. Nothing running is touched yet.
2. **Pre-checks**: the database is reachable, `pg_dump` exists (Site Server).
   A failure here stops with *"Setup stopped before changing anything"*.
3. **Prerequisites**: the Microsoft VC++ runtimes are checked and installed.
4. **Stop and hold**: the services stop one at a time, dependents first, and
   are held off so nothing can start them again during the switch.
5. **Backup**: the database is dumped to `backups\pre-upgrade`.
6. **Switch**: `C:\Program Files\Zirp\current` is pointed at the new version.
7. **Register services**: the old services are removed and registered again.
8. **Start and health check**: up to 180 s for the Site Service to answer.
9. **On failure**: switch back to the previous version, restore the database if
   the new version had already upgraded it, start the previous version again.
10. **Deployment report**: written whether or not everything passed.

## Upgrade order on a site with more than one PC

The Site Server owns the database tables. An Edge Node never upgrades them: it
refuses to start unless the database is at exactly the version it expects.

1. **Upgrade the Site Server first.**
2. **Then every Edge Node, straight away.** A node still on the old version
   keeps running, but if it restarts for any reason (power cut, Windows update,
   reboot) before it is upgraded, its Site Service will not start and its gates
   stop deciding.
3. Operator workstations and kiosks in any order after that.

An Edge Node upgraded *before* its Site Server fails its health check with
*"Processing Node requires the Site Server database schema to be current; run
the upgrade on the Site Server first"* and switches back by itself. Upgrade the
Site Server, then run the node's installer again.

## Before anything changes

| Message | Cause | Fix |
|---|---|---|
| *Run zirpctl from an elevated (Administrator) PowerShell* | Not run as administrator | Right-click PowerShell → Run as administrator. The installer asks for this itself. |
| *Version x is not installed in ...\versions* | `activate` was run by hand for a version whose files are not there | Run that version's installer instead. |
| *...\current exists and is not a junction; refusing to replace it* | Someone replaced the `current` link with a real folder | Rename that folder, then run the installer again (Repair). |
| *A kiosk needs the Windows account that runs it* | Kiosk role chosen without an account | Enter the Windows account the kiosk signs in with. |
| *The site database (host:port) cannot be reached* | PostgreSQL stopped, wrong address or password in `deployment.json`, firewall (Edge Node) | Start `postgresql-x64-<n>` on the Site Server; check the Site Server is on and reachable; see [database.md](../database.md). |
| *pg_dump (PostgreSQL client tools) was not found* | Site Server without the PostgreSQL command-line tools | Install them with PostgreSQL, or set `SMARTPARK_PG_DUMP` to `pg_dump.exe`. |
| *The Microsoft VC++ x64 runtime could not be installed / does not work on this PC* | Runtime missing or damaged; a Windows update is half-installed | Install `vc_redist.x64.exe` from Microsoft, restart Windows, run setup again. |
| Warning: *Camera SDK does not load* | VC++ 2005 SP1 x86 runtime missing (log: `install\vc2005-x86-msi.log`) | Install the Visual C++ 2005 SP1 x86 redistributable. Only vendor-SDK cameras need it. |
| *Database backup failed; nothing was changed* | Disk full, database unreachable mid-way, no write access to `backups` | Free disk space, check the database, run setup again. The running version was not touched. |

Pre-checks plus the backup can take several minutes on a large database or a
slow link to the Site Server. The installer window shows *"Configuring Zirp
services and checking health"* throughout; let it finish.

## Stopping the running version

| Message | Cause | Fix |
|---|---|---|
| *X did not stop within 45 s; stopping it by force* | A service did not answer its stop request (busy camera SDK, a database call that hangs) | Nothing: it is held off and stopped. If it happens every upgrade, read that service's log. |
| *X could not be stopped (state ..., process ...)* | Even a forced stop failed (a driver or antivirus is holding the process) | Restart the PC and run the installer again (Repair). |
| *Still running from Zirp: ...* | A Zirp program outside the services (the desktop, a stray worker) | Close Zirp on this PC. The installer stops what it can. |
| *Stopped by force and held off: X. 'zirpctl services start' turns them back on.* | You ran `zirpctl services stop` and a service had to be forced | Run `zirpctl services start` when you want them back. |
| Repair fails with *DeleteFile failed; code 5* | A file of the version being replaced is still in use | Close Zirp, run the installer again. It holds the services during a repair; if it still happens, restart the PC first. |

## Registering the services

| Message | Cause | Fix |
|---|---|---|
| *Windows has not finished removing the service X (it is marked for deletion ...)* | A program has the old service open: the **Services** window, **Task Manager**'s Services tab, **Event Viewer**, a monitoring tool | Close those windows, run the installer again (Repair). If it repeats, restart the PC and run it again. |
| *nssm install X failed (exit n): Error creating service!* | Same as above on releases before this fix, or a service with that name is left over | Close those windows and run the installer again; if it repeats, restart the PC. `sc queryex X` shows whether the service still exists. |
| *nssm ... failed* with *Access is denied* | Not elevated, or security software blocking `vendor\nssm\nssm.exe` | Run elevated; allow `C:\Program Files\Zirp\` in the antivirus. |

**What happened on an Edge Node upgrade (December 2026):** the services were
sent their stop requests all at once. Windows refuses to stop the Site Service
while the Media Service and Recognition Worker (which depend on it) are still
running, so it never stopped. After 45 s zirpctl killed it; Windows counted
that as a crash and started it again 5 s later. The restarted Site Service
loaded files while `current` switched versions and crashed with
`ModuleNotFoundError: No module named 'sqlalchemy.sql._orm_types'`, and the
old service was deleted and created again 0.5 s apart, still running:
*"Error creating service!"*. The installer switched back to the previous
version, which kept running. Since then services stop one at a time, are held
off during the switch, and are only registered again once Windows has really
removed them.

## Starting and the health check

| Message | Cause | Fix |
|---|---|---|
| *The Site Service failed to start: ...* | The text after it is the Site Service's own error | Read `services\SmartParkSiteService*.log` and `crash-SmartParkSiteService.log`. |
| *Processing Node requires the Site Server database schema to be current* | Edge Node upgraded before the Site Server, or the Site Server's upgrade failed | Upgrade the Site Server, then this node. See [Upgrade order](#upgrade-order-on-a-site-with-more-than-one-pc). |
| *No healthy answer from http://127.0.0.1:8760/health/live within 180 s* | Very slow first start (long database upgrade), port 8760 taken by another program, a proxy | `netstat -ano \| findstr :8760` shows who holds the port. Run the installer again once the cause is gone. |
| *The Site Service is Stopped/Paused* | It starts and dies in a loop | Its log says why: database login, a missing file, a damaged installation (run Repair). |
| `ModuleNotFoundError` / `ImportError` in the Site Service log right after an upgrade | Files from two versions were mixed (a service restarted during the switch) or the version folder is incomplete | Run the installer again (Repair). |
| The installer said "activation failed" but camera lines were quoted as the reason | Releases before this fix quoted the last log lines, including camera warnings | Ignore those lines; the reason is the first sentence and the activate log. |

## When it switches back

| Message | Meaning | Fix |
|---|---|---|
| *Zirp x was copied, but it could not be activated ... switched back and is running* | The new version failed; the previous one runs again | Fix the cause above, then run the same installer again. Nothing is lost. |
| *The database was upgraded (a -> b); restoring backup for the previous version* | The new version had already upgraded the tables, so the dump taken just before the switch is put back | Expected; no action. Zirp on this PC was stopped meanwhile, but anything an Edge Node wrote to the site database in those minutes is gone. |
| *Database restore failed: ...* | The previous version cannot use the upgraded database | Do not run the old version: fix the cause and run the new installer again, or `zirpctl rollback -RestoreDatabase`. |
| *Rolled back to x but it is not healthy* | Even the previous version does not start | Something outside Zirp changed (database, disk, Windows). Read the Site Service log; `zirpctl report`. |
| *An earlier activation of x ... did not finish* | Power cut or the installer was closed during activation | Run the same installer again; it repairs. Or `zirpctl rollback`. |

## The deployment report after installing

| Report line | Meaning | Fix |
|---|---|---|
| *Installation files: missing app/__init__.py* (releases up to rc31) | False alarm: installed releases ship compiled files (`__init__.pyc`) | Fixed in the report; ignore on older releases. |
| *Service X: start_pending* marked FAIL (releases up to rc31) | The report ran seconds after the services started | Now a warning, "still starting". Run `zirpctl report` again a minute later. |
| *Service X: stopped* | It is not running | `zirpctl services start`, then read its log if it stops again. |
| *Service X: not registered* | Registration failed or someone removed it | Run the installer again (Repair). |

## Rolling back, uninstalling, resetting

| Message | Cause | Fix |
|---|---|---|
| *No previous version is recorded* | First installation, or old versions were cleaned up | `zirpctl rollback -To <version>` with a version from `zirpctl status`. |
| *No pre-upgrade backup for x was found* | `-RestoreDatabase` without a backup from that upgrade | Roll back without `-RestoreDatabase`, or restore a daily backup by hand. |
| *Administrator accounts live on the Site Server* | `reset-admin` run on a node or workstation | Run it on the Site Server. |
| *This server can't check phone codes for your account* | The database was moved to another server, whose secret store has no key for this phone | Use a recovery code, or `zirpctl reset-second-factor -User NAME` on the Site Server. |
| *purge-data deletes every Zirp database ... Add -Force* | Safety check | Add `-Force` only for a deliberate factory reset. |
| *The site database still references the photos on this PC* | `purge-data` on an Edge Node whose photos the site still uses | Reset the site from its Site Server first. |

### Keys after a rollback

The keys for ClickPesa, e-mail, SMS, webhooks and the AI are kept in the secret
store (`%ProgramData%\SmartParkEdge\secrets`), not in `zirp.env`. A version from
before that change looks only in `zirp.env`, so after rolling back to one it
finds no keys: mobile money and alerts stop until the keys are typed in again
under Settings. Parking, cash and the barriers are not affected. Upgrading again
moves the re-typed keys back to the secret store.

## Alerts to a system on your own network

Webhook alerts and custom SMS go to the internet only. An address on this
computer is always refused, and one on the local network is refused until its
name or number is listed under **Settings → Integrations → Delivery → Devices on
this network**. A site that already sent alerts to a LAN system must add it there
after upgrading; until then those alerts fail with a message that says so.

## Recovering by hand

```powershell
zirpctl status                    # active version, role, services
zirpctl services start            # start them (also undoes a held stop)
zirpctl report                    # write a fresh deployment report
zirpctl rollback                  # back to the previous version
sc.exe queryex SmartParkSiteService   # does the service exist, state, process id
```

If a service stays "marked for deletion" and no window is holding it open,
only a restart of Windows clears it; then run the installer again.
