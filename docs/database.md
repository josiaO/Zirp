# Database

PostgreSQL on the Site Server is the single source of truth for a site:
visits, payments, barrier commands, cameras, users and settings. Every PC on
the site talks to that one database over the LAN, and nothing important lives
only on a lane PC.

| Role | Database |
|---|---|
| Site Server, Site Server (software only) | PostgreSQL on this PC (selected by default) |
| Processing / Edge Node | The Site Server's PostgreSQL database over the LAN |
| Operator Workstation, Windows Payment Kiosk | None: they talk to the Site Server's API |

SQLite is only for development, demos and evaluation on one PC. The setup
wizard offers it on a Site Server as an explicit choice, explains what you
give up (no other computer can join, no Edge Nodes, no move to PostgreSQL
without a manual migration) and asks you to confirm. It is never chosen for
you when PostgreSQL is missing or unreachable: the wizard tells you what to
fix instead. An Edge Node cannot use SQLite at all; if its saved settings ever
name SQLite, Zirp refuses to start its services and reopens the setup wizard.

An existing installation keeps the database it was set up with. Reconfiguring
or updating never switches the engine.

## Setting up PostgreSQL

The Zirp installer brings PostgreSQL 18 for a Site Server and sets it up
without questions, unless this PC already has a site database or another
PostgreSQL. On the **Database** page of the setup wizard, leave the password
empty and press **Next**: Zirp creates the database and its login, and shows
the login's password **once**, for the Edge Nodes. Store it in the site's
password manager.

| Zirp's own server | |
|---|---|
| Windows service | `postgresql-zirp-18`, runs as Network Service, starts with Windows |
| Port | 5432, or the next free one up to 5442 |
| Program files | `C:\Program Files\Zirp\postgresql\<version>` |
| Data | `C:\ProgramData\SmartParkEdge\postgresql\18\data` (SYSTEM, Administrators and the service only) |
| `postgres` password | Generated, in Zirp's encrypted secret store, never shown |
| Reachable from | This computer only, until you run "Allow Edge Nodes to reach the database" |

- A Zirp update brings newer 18.x versions too. If the newer one doesn't start,
  the earlier one is put back. Moving to another major version needs a planned
  step with a backup, so the installer refuses it.
- Uninstalling Zirp removes the service and keeps the data. The next
  installation on this PC uses that data again.
- `zirpctl postgres-setup` sets it up later or repairs it. Zirp pauses while it
  runs. It doesn't move an existing site to the new server.

### Using your own PostgreSQL

Install it on the Site Server before Zirp, from the official Windows installer
on postgresql.org, as a Windows service, and keep the `postgres` superuser
password it asks for.

| PostgreSQL | Status |
|---|---|
| 18 | Tested with Zirp on site |
| 14 to 17 | Accepted; the wizard warns that it is not field-tested |
| 13 or older | Refused: upgrade PostgreSQL first |

Then open Zirp. On the **Database** page of the setup wizard (Site Server):

1. **Detect PostgreSQL** lists the PostgreSQL installations on this PC, their
   version, Windows service state, port and `listen_addresses`. It runs by
   itself when the page opens.
2. Enter the database name and the Zirp login name (lowercase, for example
   `zirp`), and the **administrator** login (`postgres`) and its password.
3. **Create Zirp login and database** connects once as the administrator and:
   - creates the login without superuser, database-creation or role-creation
     rights, unless it already exists;
   - creates the database owned by that login, and stops other logins
     connecting to it, unless it already exists;
   - on PostgreSQL 14 only, grants the login `CREATE` on schema `public`.

   An existing login keeps its password and an existing database keeps its
   owner and permissions: nothing is dropped, reset or altered. If you leave
   the Zirp password empty, a random one is generated and shown **once**:
   store it in the site's password manager, because Edge Nodes need it. The
   administrator password is used for that one connection and is not saved
   or logged.
4. **Test Database** checks the connection, the version, the privileges and
   the schema state, and says what Apply will do.

You can also prepare PostgreSQL by hand and only fill in the fields:

```sql
CREATE ROLE zirp LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD 'choose-a-strong-password';
CREATE DATABASE zirp OWNER zirp;
REVOKE CONNECT, TEMPORARY ON DATABASE zirp FROM PUBLIC;
```

The wizard refuses the `postgres` login for Zirp itself, and warns when the
login you enter is a superuser.

### Letting Edge Nodes connect

Edge Nodes use the Site Server's database over the LAN. On the Site Server open
**Start menu > Zirp > Allow Edge Nodes to reach the database**: it makes the
three changes below for the site's own network and restarts the database.
The setup wizard itself never edits these files; it reads the server's live
settings and says what is missing. By hand:

- `postgresql.conf`: `listen_addresses` must include the Site Server's LAN
  address (or `'*'`). Restart the PostgreSQL service after changing it.
- `pg_hba.conf`: allow only the site subnet, never `0.0.0.0/0`:

  ```
  host  zirp  zirp  <site-subnet>/24  scram-sha-256
  ```

  then reload (`SELECT pg_reload_conf();`).
- Windows Firewall: allow inbound TCP 5432 from the site subnet only.

### A login for each lane PC

As installed, an Edge Node uses the site's own database login, which owns every
table: whoever breaks into one lane PC can change every visit, payment and user.
A lane PC can have its own login instead. It reads what a lane needs, writes
visits, photos, decisions and barrier commands, and changes only the cameras of
its own gates. It can't change users, prices or payments, delete visits or audit
rows, change tables, or read passwords. Do one lane first:

1. Update the Site Server and the lane PC to this version. Pair the lane PC with
   the setup wizard as usual, and give it its gates.
2. On the Site Server, as administrator (a PostgreSQL that Zirp didn't install asks
   for its administrator's password):

   ```powershell
   & "C:\Program Files\Zirp\bin\zirpctl.ps1" lane-login list
   & "C:\Program Files\Zirp\bin\zirpctl.ps1" lane-login add -Node LANE-NAME
   ```

   It shows the login and its password once, and adds a line for lane logins to
   `pg_hba.conf`. PostgreSQL doesn't restart.
3. On the lane PC, as administrator, with that login:

   ```powershell
   & "C:\Program Files\Zirp\bin\zirpctl.ps1" lane-login use -User LOGIN
   ```

   It tries the login first, restarts Zirp, and goes back by itself if Zirp doesn't run.
4. Take a car in and out. If something doesn't work, run `lane-login undo` on the
   lane PC. If all is well, run `lane-login keep`: it removes the site login's
   password from that computer.

When every lane PC has its own login, change the site login's password, because
the lane PCs knew it, and delete its `samenet` line from `pg_hba.conf`. If a lane PC is lost or
stolen, `lane-login remove -Node LANE-NAME` on the Site Server ends its access at
once; `lane-login add` again gives a new password. The Site Service gives the
logins their rights again at every start, so also after an update or a restore.

Lane PCs still share some things: any of them can write visits and photos for
the whole site, and end or prolong a sign-in. Setting up a new lane PC still needs
the site login once.

When an Edge Node can't connect, its wizard tells you which of these it is:

| What the wizard says | Cause |
|---|---|
| No answer (timed out) | Site Server off, wrong address, firewall or routing |
| Answered but nothing accepts connections | PostgreSQL stopped, or `listen_addresses` is local only |
| `pg_hba.conf` has no rule | Add the `host` line above for this node's address or subnet |
| Login rejected | Wrong password for the Zirp login |
| Database does not exist | Wrong database name, or it was never created on the Site Server |

### Existing databases

Pointing the wizard at a database that already holds Zirp data keeps that
data. If its schema is older than this version, **Apply first writes a full
backup** to `C:\ProgramData\SmartParkEdge\backups\pre-setup` (with `pg_dump`
from the PostgreSQL installation) and only then upgrades it. If the backup
can't be written, setup stops and nothing changes, including the saved
configuration.

The wizard stores the Zirp password encrypted with Windows DPAPI, never in a
plain settings file.

## Schema updates (migrations)

You don't run migrations by hand. When the Site Service starts it brings the
database to the newest schema:

- an empty database gets all tables created and is marked current,
- an older database is upgraded step by step with Alembic.

Installer updates take a database backup before this happens, and switch back
to the previous version if the new one doesn't come up healthy.

## Backups

| Backup | When | Where |
|---|---|---|
| Pre-update dump | Automatically before every update | `C:\ProgramData\SmartParkEdge\backups\pre-upgrade` (last 5 kept) |
| Nightly backup | Every night at 02:30, by the Windows task *Zirp Nightly Backup* | `C:\ProgramData\SmartParkEdge\backups\daily` (last 7 kept) |
| Nightly copy | Optional: after each nightly backup, **Backup** page | Another disk or a network folder you choose (last 14 kept) |
| Manual dump | `zirpctl backup` | same folder as the pre-update dumps |
| Offline copy | Desktop **Backup** page: save to a USB drive; Zirp reminds you when it's overdue | where you save it |
| Cloud copy | Optional, scheduled (24 h by default), **Backup** page | your backup URL |

PostgreSQL backups are `.dump` files (`pg_dump` custom format: compressed, and
written straight to the disk whatever the size of the database). SQLite
backups, and every backup of an earlier Zirp version, are `.sql` files; both
kinds restore the same way.

Manual backup from an administrator PowerShell:

```powershell
& "C:\Program Files\Zirp\bin\zirpctl.ps1" backup -Label before-maintenance
```

### Copies in another place

A broken disk or a stolen computer takes the nightly backups with it. Under
**Reports → Backup** set a folder on another disk (`E:\Zirp`) or another
computer (`\\computer\share\Zirp`). For a network folder also give the user
name and password of an account that may write there: the Site Service has no
Windows user of its own that another computer would know. Use an account that
can do nothing else. The password is kept with the site's other secrets, never
in the database.

Each copy is read back before it counts. If the other computer is off, Zirp
tries again every hour. It removes only its own oldest copies
(`zirp-<date>-<time>-…`); other files in the folder are left alone. A backup
holds everything in the site database: let only the owner read the folder.

### Is there a good backup?

The dashboard says so when the last good backup is older than 36 hours, when
the nightly copy has not worked for as long, and when a restore test failed.
"Remind me tomorrow" does not hide these.

Once a month the nightly task restores the new backup in a test: into a
PostgreSQL server that exists only for that test, with its own folder and port,
and not into the site's server. It needs the PostgreSQL programs on the Site
Server and free disk space of about 12 times the backup's size; the Backup page
says when it could not be tried. A test that did not pass is repeated the next
night. To run it by hand (administrator PowerShell):

```powershell
cd "C:\Program Files\Zirp\current"
.\python64\python.exe -m app.release_tool restore-test --in "C:\ProgramData\SmartParkEdge\backups\daily\<file>.dump"
```

### Restoring

Restore runs as **one transaction**: either the whole backup goes in, or the
database is left exactly as it was. A damaged or truncated backup file can't
leave you with half a database. Before restoring, Zirp also saves the current
database next to the backup.

```powershell
cd "C:\Program Files\Zirp\current"
.\python64\python.exe -m app.release_tool restore --in "C:\ProgramData\SmartParkEdge\backups\pre-upgrade\<file>.dump" --yes
```

Stop the Zirp services first (`zirpctl services stop`) and start them again
afterwards. To go back to the database from before the last update in one step,
use `zirpctl rollback -RestoreDatabase` instead.

## How long records are kept

| What | Kept |
|---|---|
| Visits, payments, receipts, manual openings, audit log | For good; Zirp never deletes them |
| Plate reads, decisions and automatic barrier commands, with their photos | 180 days (`record_retention_days`, at least 30) |
| Photos that no plate read uses | 14 days (`media_retention_days`) |

Both are under **Settings → Advanced**. Reads, decisions and commands of a visit
are kept longer than that while the visit is open or not fully paid, when one of
its payments is open, blocked or did not match, when a barrier was opened by hand
for it, or when its exit was in doubt. Old records are removed in small steps
every six hours, by the Site Server only.

The dashboard warns when the fullest disk Zirp uses on the Site Server has less
than 20% free, and again below 10% (or 2 GB): with a full disk PostgreSQL stops.
An Edge Node's own disk is not in that warning; look at its health page.

## When the database link drops

Connections are set to fail fast, so a dead link is noticed in seconds instead
of hanging a lane, and they reconnect when the link is back. Work that has to
reach the database later, such as plate events, payment confirmations and
alerts, sits in durable outboxes and is retried. Check the link from any PC:

```
http://<site-server-ip>:8760/health/database
```
