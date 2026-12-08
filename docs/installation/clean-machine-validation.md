# Validating a Zirp installer on clean Windows machines

Automated tests check the logic of the installer, the setup wizard and the
deployment report against fakes. They cannot prove that a real installer
works on a real PC. Run this procedure on clean machines for **every role**
before you call a release production-ready, and keep the filled-in results
table with the release.

Use virtual machines with snapshots where you can, so each run starts clean.
Never point these tests at a production database or at a developer's own
PostgreSQL.

## 1. What you need

| Item | Notes |
|---|---|
| `Zirp-Setup-<version>.exe` and its `.sha256` | From the build (`packaging/installer/build.ps1`) or the release. |
| Windows 10 22H2 64-bit and Windows 11 64-bit, freshly installed | Fully updated, no Python, Node, Git or PostgreSQL. Take a snapshot named `clean`. |
| One older Windows 10 (1809, build 17763) image, if available | The oldest supported build. |
| PostgreSQL installer (18 is the tested version) | Installed by you during the Site Server runs, not by Zirp. |
| An isolated test LAN | Addresses from a private range; for example a Site Server at 192.0.2.10 and an Edge Node at 192.0.2.20. No production cameras or barriers unless the step says so. |
| A second user account for the kiosk run | Standard (non-admin) user. |
| Previous release installer | For the upgrade and rollback runs. |

Record for every run: Windows edition and build, Zirp version, role, date,
who ran it, and the result of each step (Pass, Fail with note, or Not run).

## 2. Common checks after any installation

Run these after each install in the sections below.

1. `Get-FileHash .\Zirp-Setup-<version>.exe -Algorithm SHA256` matches the `.sha256` file.
2. `C:\Program Files\Zirp\versions\<version>\` exists and `C:\Program Files\Zirp\current` is a junction to it.
3. `C:\ProgramData\SmartParkEdge\install\role.json` names the role you picked.
4. `& "C:\Program Files\Zirp\bin\zirpctl.ps1" status` shows the version, role and the services expected for the role (table below), with no "did not finish" warning.
5. `& "C:\Program Files\Zirp\bin\zirpctl.ps1" report` writes `C:\ProgramData\SmartParkEdge\logs\install\deployment-report-latest.md`.
   Open it and check:
   - the overall result is the one the step expects;
   - every FAIL has a fix that makes sense;
   - searching the `.md` and `.json` for the database password, the ClickPesa keys and `password=` finds nothing.
6. `Get-NetFirewallRule -Group Zirp | Get-NetFirewallAddressFilter` shows `LocalSubnet` as the remote address for every Zirp rule, and Windows Firewall is still on for all profiles (`Get-NetFirewallProfile`).
7. Nothing was written outside `C:\Program Files\Zirp` and `C:\ProgramData\SmartParkEdge`, except services, scheduled tasks, firewall rules, `HKLM\SOFTWARE\Zirp` and Start menu shortcuts.

Services per role:

| Role | Windows services | Scheduled tasks |
|---|---|---|
| Site Server | SmartParkSiteService, SmartParkRecognitionWorker, SmartParkPortal, plus SmartParkMediaService and SmartParkCache when the release bundles them, plus SmartParkHvxHost if chosen | SmartPark HVX Host (if not a service) |
| Site Server (software only) | SmartParkSiteService, SmartParkPortal | none |
| Processing / Edge Node | SmartParkSiteService, SmartParkRecognitionWorker, plus media/cache when bundled, plus SmartParkHvxHost if chosen | SmartPark HVX Host (if not a service) |
| Operator Workstation | none | none |
| Windows Payment Kiosk | none | Zirp Kiosk |

## 3. Site Server, fresh PostgreSQL

Start from the `clean` snapshot.

1. Install PostgreSQL 18 with its defaults. Remember the `postgres` password.
2. Run the Zirp installer, choose **Site Server**. Expect: files copied, services registered, the message that services start after setup.
3. Report now: **Configuration Incomplete** (setup not finished).
4. Open **Zirp** from the Start menu. In the wizard:
   1. **Network:** the LAN adapter is listed and preselected. A DHCP address shows the reservation warning. Disconnect the cable, Refresh: the adapter is refused.
   2. **Site:** an empty site code is refused, as are `A` and `SITE 1`. `TST-01` is accepted. Picking a country suggests its currency and timezone.
   3. **Database:** PostgreSQL is preselected and **Detect PostgreSQL** finds version 18, running, on port 5432.
   4. Enter the `postgres` login and click **Create Zirp login and database**. Expect a generated Zirp password shown once; the `postgres` password field is cleared.
   5. Choose SQLite instead: it needs the acknowledgement box. Switch back to PostgreSQL.
   6. Finish with an administrator account.
5. In psql as `postgres`:
   - `\du zirp` shows no Superuser, Create role or Create DB;
   - `\l zirp` shows owner `zirp`.
6. Search `C:\ProgramData\SmartParkEdge` (including logs) and the PostgreSQL log folder for the generated password and the `postgres` password. Neither should be found.
7. Report: **Installation Successful**, with no cameras or gates configured, so it is not Operationally Verified. Run the common checks.

## 4. Site Server, existing PostgreSQL and existing Zirp database

1. Restore a snapshot that has PostgreSQL and a Zirp database with test data from the previous release (not production data).
2. Install the previous release, then the new one as an update.
3. Expect:
   - a dump in `backups\pre-upgrade\` taken before the switch;
   - the schema upgraded;
   - the visit and payment counts unchanged.
4. Run the wizard again: **Actions > Repair / reconfigure deployment** (Ctrl+Shift+D).
   1. The stored site values are shown and kept.
   2. Change the site name without ticking the authorization box. Setup refuses and nothing changes in the database.
   3. Tick the box, and the change is saved.
5. Reuse case: in the wizard, point at the existing database with its existing login. No new role or database is created and nothing is dropped.
6. Misconfiguration cases, one at a time, then revert. Each should show a specific "What to do":
   - stop the PostgreSQL service;
   - use a wrong password;
   - name a database that does not exist;
   - remove the `pg_hba.conf` line for the client.

## 5. Processing / Edge Node

Needs the Site Server from section 3 on the same LAN.

1. On the Site Server, follow [database.md](../database.md), "Letting Edge Nodes connect":
   - set `listen_addresses`;
   - add a `pg_hba.conf` line for the site subnet;
   - add a firewall rule for TCP 5432 limited to the subnet.
2. On a clean machine, install **Processing / Edge Node**. In the wizard:
   1. SQLite cannot be chosen.
   2. The connection test checks TCP 8760 and 5432 on the Site Server.
   3. Pair with the Site Server.
3. Failure cases, one at a time, then revert:
   - Site Server firewall rule removed: the test reports a timeout and names the firewall.
   - PostgreSQL stopped on the Site Server: the test reports "refused".
   - Wrong Site Server address: the test reports "no answer".
4. Edit `deployment.json` to an SQLite database while the state is CONFIGURED, then start Zirp. Expect RECOVERY_REQUIRED and the setup wizard, not a silent SQLite start. Restore the file afterwards.
5. Report: Edge Node identity PASS and database PASS. **Installation Successful** until a gate is assigned and proven.

## 6. Operator Workstation

1. Clean machine, install **Operator Workstation**. Expect no services and no local database.
2. Wizard: enter the Site Server address and pair.
3. Report: **Operationally Verified** while the Site Server answers and is the paired one.
4. Stop SmartParkSiteService on the Site Server. Report: **Configuration Incomplete**, "Site Server API ... not answering". Start it again.

## 7. Windows Payment Kiosk

1. Clean machine with the standard kiosk account. Install **Windows Payment Kiosk** and name that account.
2. Sign in as the kiosk account. Zirp starts full screen; close it and it comes back.
3. Report: **Installation Successful** at most. The report says printers, scanners and cash devices are checked at the kiosk. Test a receipt print and a QR scan by hand and record the result.
4. The Android cash kiosk is not part of this installer. Check that nothing in the installer or wizard offers it.

## 8. Upgrade, failed upgrade and rollback

On the Site Server from section 4.

1. Upgrade to the new version. Expect:
   - the health check passes;
   - `history.jsonl` has an `activated` entry;
   - a deployment report was written automatically.
2. **Failed upgrade.** Make the new version fail its health check, for example by giving the Site Service a wrong database password in the environment for the test. Expect:
   - an automatic switch back to the previous version;
   - an `activate-failed` entry in `history.jsonl`;
   - the database restored if it had been upgraded.
3. Run `zirpctl rollback`. The previous version is active and healthy.
4. Run `zirpctl rollback -RestoreDatabase`. It asks you to type RESTORE, and the database matches the pre-upgrade dump.

## 9. Interrupted installation

1. Start an update and, while it is in the "activating" stage, power off the VM (hard stop).
2. Boot. `zirpctl status` and the report both say the activation did not finish. The report shows **Installation Failed**.
3. Run the same installer again. It warns, records `interrupted-activation-detected` in `history.jsonl`, completes, and the warning is gone.
4. Close the setup wizard halfway through a first setup. Reopen Zirp: the welcome page says the previous setup did not finish, and completing it works.

## 10. Uninstall

1. On the Operator Workstation, uninstall. You are asked whether to delete site data, and the default is No. Data stays.
2. On the Site Server, uninstall. Services, tasks, firewall rules and program files are gone. `C:\ProgramData\SmartParkEdge` and the PostgreSQL database are untouched.
3. Reinstall the same version. Zirp finds its configuration and comes up without the wizard.

## 11. Results table

Copy this into the release notes or the test record.

| Section | Win 10 1809 | Win 10 22H2 | Win 11 | Notes |
|---|---|---|---|---|
| 3 Site Server, fresh PostgreSQL | | | | |
| 4 Existing PostgreSQL / upgrade | | | | |
| 5 Edge Node | | | | |
| 6 Operator Workstation | | | | |
| 7 Windows Payment Kiosk | | | | |
| 8 Upgrade, failure, rollback | | | | |
| 9 Interrupted installation | | | | |
| 10 Uninstall | | | | |

## 12. What still needs real hardware on site

These are outside a clean-machine lab and are proven only at a site:

- ALPR cameras reaching **Operational** in the report: real reads at a gate in production mode.
- Barriers opened by Zirp, not by a legacy system (accepted commands in the durable log).
- Receipt printers, QR scanners, RFID readers and cash devices on the kiosk.
- ClickPesa in live mode: one real payment and its callback.
- The 32-bit camera SDK host running as a service on the actual camera model.
- Live video (8889/8189) from an Edge Node to an Operator Workstation across the site switch.
