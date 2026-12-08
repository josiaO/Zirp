# Installation baseline

Status: inspection only. Nothing described here was changed while writing it.
Branch inspected: `production-readiness` (the working branch; `main` is the PR
target). Every statement below was checked against the code, not only the
documentation; file references point at the code that does it.

## 1. Existing installation flow

Zirp ships as one Inno Setup installer, `Zirp-Setup-<version>.exe`
([packaging/installer/Zirp.iss](../../packaging/installer/Zirp.iss)), built by
[packaging/installer/build.ps1](../../packaging/installer/build.ps1). It carries
embedded 64-bit and 32-bit Python, the compiled app, models, camera SDK,
FFmpeg, MediaMTX, Redis and the portal. It does **not** carry PostgreSQL.

The flow has two separate halves:

**A. Installer (Inno Setup, runs as administrator)**

1. Refuses Windows older than 10.0.17763 and non-x64 machines.
2. Detects an existing install from `HKLM\SOFTWARE\Zirp\Role`. If found, shows a
   maintenance page: update/repair (keep role) or change role/options.
3. Role page (first install, or when reconfiguring): five installer roles
   (section 2).
4. Kiosk page (kiosk role only): the Windows account that runs the kiosk.
5. Camera SDK host page (roles with cameras): service or logon task.
6. Copies the release to `C:\Program Files\Zirp\versions\<version>\`.
7. Post-install runs `zirpctl activate -Version <v> -Role <R>`
   ([packaging/installer/bin/zirpctl.ps1](../../packaging/installer/bin/zirpctl.ps1)):
   - pre-checks before anything changes (disk ≥ 2 GB, `release_tool check`,
     ports 8760/3000 not held by a foreign process);
   - installs VC++ prerequisites;
   - if `deployment.json` exists (i.e. an upgrade): stops services and takes a
     database dump to `C:\ProgramData\SmartParkEdge\backups\pre-upgrade`;
   - switches the `current` junction, writes `install\role.json`, registers
     NSSM services / scheduled tasks and firewall rules for the role;
   - on an upgrade: starts services and polls `/health/live`; on failure it
     restores the pre-upgrade dump (only if the schema revision changed),
     switches back to the previous version and restarts it;
   - on a first install: registers services but does not start them
     ("services start after the setup wizard").
8. Offers "Start Zirp now" (not for kiosks).

**B. First-run deployment wizard (PySide6, inside the desktop app)**

[app/desktop/setup_parts/](../../app/desktop/setup_parts/) (`SetupWizard`). Opens
when `deployment.json` is missing/unconfigured. The installer role is passed
through `install\role.json` → `SMARTPARK_ROLE_LOCKED`, which locks the wizard to
that role. Pages: Welcome → Role → (Requirements) → Site Server connection →
Server network → Database → Administrator → Review. `accept()`:

1. Saves `deployment.json` with state `CONFIGURING` *before* touching the
   database, so a crash leaves a recoverable state.
2. Runs `preflight(initialize=True)` (Site Server) which applies Alembic
   migrations through the existing runner, or `preflight(required_tables=…)`
   (Edge Node) which only checks the shared schema is current.
3. Site Server: creates the first admin only if the database has no users;
   stores timezone and plate country in `site_settings` without overwriting
   values the technician did not change.
   Edge Node: provisions the node identity and a scoped Processing Node user
   in the central database (refuses to reuse a human account's username).
4. Stores the PostgreSQL password with DPAPI (`store_secret`) and re-runs the
   preflight through the **persisted** secret, as the Windows service will.
5. Saves `CONFIGURED`. On any exception saves `RECOVERY_REQUIRED`.

## 2. Existing deployment roles

Three layers name the roles differently:

| Installer label (`Zirp.iss`) | Installer key | `deployment.json` role / station | Wizard label | Docs label |
|---|---|---|---|---|
| Site Server with cameras and gates | `COMBINED` | `SITE_SERVER` / "" | Site Server | Site Server with cameras and gates |
| Site Server only | `SERVER` | `SITE_SERVER` / "" | Site Server | Site Server only |
| Edge Node | `EDGE` | `EDGE_NODE` / "" | **Processing Node** | Edge Node |
| Operator Workstation | `OPERATOR` | `OPERATOR_CLIENT` / "" | Operator Workstation | Operator Workstation |
| Payment Kiosk | `KIOSK` | `OPERATOR_CLIENT` / `KIOSK` | (no kiosk option) | Payment Kiosk |

Mapping lives in `Get-RoleInfo` (zirpctl) and
[app/deployment.py](../../app/deployment.py). Internal identifiers are stable
and used by services, tests and `deployment.json` on live sites; only labels
are inconsistent ("Processing Node" vs "Edge Node", "Payment Kiosk" vs
"Windows Payment Kiosk", "Site Server" without the software-only variant).

The **Android cash kiosk** is a separate Gradle project in
[android-kiosk/](../../android-kiosk/). It is not a proposal any more: per its
README it builds, its JVM tests pass and the driver flow has run on an Android
emulator against a dev Site Service with simulated hardware. It has **not**
been run on the kiosk board or real validator/printer. The Windows installer
does not install or mention it, which is correct.

## 3. Existing database behavior

- Config model: `DatabaseConfig` in
  [app/database_config.py](../../app/database_config.py). Engine `SQLITE` or
  `POSTGRESQL`; the PostgreSQL password is a secret reference, never stored in
  `deployment.json`.
- **Default is SQLite.** `DatabaseConfig()` defaults to `engine=SQLITE`, and
  `default_database_config()` returns SQLite unless `SMARTPARK_DATABASE_URL`
  names PostgreSQL. The wizard pre-selects SQLite on a fresh Site Server
  (comment: "A clean kit must be installable without an external database").
  The SQLite choice does require ticking an acknowledgement checkbox.
- `Settings.resolved_database_url` ([app/config.py:578](../../app/config.py))
  falls back to `sqlite:///<data_dir>/smartpark.db` when nothing is set.
- Edge Node in the wizard: SQLite radio hidden and disabled, PostgreSQL forced,
  host pre-filled from the Site Server URL, schema must be current
  (`NODE_SCHEMA_TABLES` + `up_to_date`), refuses `postgres`/`root` logins.
- Site Service ([app/site_service.py](../../app/site_service.py)) refuses to
  start unless `deployment.json` is `CONFIGURED`, applies that database before
  importing the ORM, and waits up to 90 s for it.
- Migrations: Alembic through `app.migrations.runner.upgrade_to_head`, run by
  the wizard (`preflight(initialize=True)`) and on Site Service start.
- PostgreSQL is **not** detected, installed, or provisioned. The wizard links
  to postgresql.org; `docs/database.md` gives manual `CREATE ROLE/DATABASE`
  SQL. A TCP connect is the only "detection".
- `connect_host()` rewrites a local LAN address to loopback (boot-order fix).

## 4. Existing network configuration behavior

- Wizard "Server network" page lists IPv4 addresses from
  `getaddrinfo(gethostname())` as plain text. No adapter names, status, subnet,
  gateway, DHCP detection or selection.
- API binds `0.0.0.0:8760` on Site Server and Edge Node; workstations bind
  loopback only.
- Edge/workstation pairing: TCP connect, `GET /health/live`,
  `GET /deployment/info`, checks application name, role and (on re-pair)
  site/server identity.
- Firewall rules are created per role by zirpctl (`Register-FirewallRules`,
  group "Zirp"). Port conflict detection exists for 8760 and 3000 only.
- No PostgreSQL remote-access diagnosis (`listen_addresses`, `pg_hba.conf`,
  firewall) beyond a generic hint text.
- No addresses are hardcoded in code paths; one wizard test uses a private
  example address.

## 5. Existing configuration storage

| What | Where | Secret? |
|---|---|---|
| Deployment identity, role, DB connection metadata | `C:\ProgramData\SmartParkEdge\deployment.json` (atomic write + fsync) | No |
| Installer role for the launcher | `...\install\role.json` | No |
| Install state, history | `...\install\state.json`, history log; `HKLM\SOFTWARE\Zirp` | No |
| Site settings, ClickPesa keys, camera options | `...\config\zirp.env`, `portal.env` | Partly |
| PostgreSQL password, node credential | DPAPI secret store (`app.infrastructure.secrets`) | Yes |
| Site policy (timezone, currency, plate country) | `site_settings` table | No |

Currency: `fee_currency` setting defaults to `TZS`, exposed through
`site_policy`. The wizard does not ask for currency or country of operation
(it asks for plate country). There is no explicit unique site identifier field
in the wizard; `site_id` is generated as a UUID on first save.

## 6. Existing recovery and upgrade mechanisms

Present and working by design (verified in zirpctl):

- Versioned directories + `current` junction; services point at `current`.
- Pre-upgrade dump (last 5 kept), automatic switch-back on failed health,
  database restore only when the schema revision moved.
- `zirpctl rollback [-RestoreDatabase]`, `backup`, `services …`, `status`.
- Repair of the running version holds services (`services stop -Hold`) and
  `DeinitializeSetup` restarts them if setup was cancelled.
- Uninstall removes services, tasks, firewall rules, program files; keeps
  `C:\ProgramData\SmartParkEdge`. Operator/Kiosk PCs are *asked* whether to
  delete data (default No); servers never are. `purge-data -Force` is the
  explicit factory reset, with a typed database name before a DB reset.
- Wizard `CONFIGURING` / `RECOVERY_REQUIRED` states.

## 7. Identified defects

| # | Defect | Evidence |
|---|---|---|
| D1 | Stale repository URLs. The GitHub repo is now `josiaO/Zirp` (old name redirects). | `docs/install.md:9`, `docs/development.md:9-10`, `docs-site/app.js:5`, `docs-site/index.html` (~25 links, incl. blob links to the `production-readiness` branch and a pinned `v1.0.0-rc4` download). The local `origin` remote also still uses the old name. README already uses the new name. |
| D2 | Fresh Site Server defaults to SQLite. | `DatabaseConfig.engine = SQLITE`; `default_database_config()`; wizard `_database_page`; test `test_fresh_site_server_defaults_to_sqlite_without_external_database` pins it. |
| D3 | Silent SQLite fallback paths outside the wizard. | `database_config_from_mapping(None)` → SQLite: a `deployment.json` for an `EDGE_NODE` with no `database` key loads as SQLite. `_legacy_config()` treats an existing `smartpark.db` as a configured Site Server. `resolved_database_url` falls back to SQLite. (The Site Service still requires `CONFIGURED`, which limits the blast radius.) |
| D4 | Role terminology differs across installer, wizard and docs. | Section 2 table. The wizard has no Windows Payment Kiosk wording and no Site Server software-only distinction. |
| D5 | PostgreSQL not detected, installed or provisioned; error says "Install PostgreSQL or select SQLite for testing", steering technicians to SQLite. | `database_config.py` `_tcp_preflight` / `preflight` error text. |
| D6 | Network page shows addresses only; no adapter choice, DHCP warning, or port checks beyond 8760/3000. | `20_pages.py:_network_page`, zirpctl `Invoke-Preflight`. |
| D7 | "Requirements" page prints fixed PASS text without running checks. | `40_navigation.py:initializePage` (`"64-bit Python runtime: PASS\nNetwork adapter: PASS…"`). Violates "never claim operational without verification". |
| D8 | No deployment report and no role-specific pre-launch verification beyond `/health/live`. | zirpctl `Test-Health`; no report writer exists. |
| D9 | No hardware commissioning status model (Not configured → Operational). Gate `mode` (`COMMISSIONING/SHADOW/PRODUCTION/MAINTENANCE`) is an operating mode, not a verification state. | `app/models/base.py:62`. |
| D10 | Wizard logs on preflight failure include `technical` exception text. psycopg messages do not include the password, and URLs are built only at connect time, so no password leak was found; worth a regression test. | `30_validation.py:144`. |

## 8. Proposed changes (phased, as in the brief)

**Phase 1 — defects, no new subsystems**
- D1: replace `josiaO/ParkSystem` with `josiaO/Zirp` in docs and docs-site;
  point blob links at `main`; make the pinned download link generic
  (`releases/latest`). Leave the `origin` remote for the owner to update.
- D2/D3: PostgreSQL becomes the default for `SITE_SERVER` (both variants) and
  `EDGE_NODE`. SQLite only through an explicit "Development / demo /
  evaluation" choice with the existing acknowledgement, reworded to state the
  consequences. `database_config_from_mapping(None)` for an Edge Node must not
  return SQLite; an Edge Node config containing SQLite is rejected at load
  (state `RECOVERY_REQUIRED`, wizard reopens). Existing SQLite sites
  (`deployment.json` says `SQLITE`, or legacy `smartpark.db`) keep working
  unchanged: the policy affects fresh installs only.
- D4: one label table used by the installer, wizard and docs, keeping the
  internal keys (`COMBINED/SERVER/EDGE/OPERATOR/KIOSK`,
  `SITE_SERVER/EDGE_NODE/OPERATOR_CLIENT`, station `KIOSK`).
- D7: replace the fixed PASS text with real checks or "not checked yet".
- Update `test_setup_wizard_validation` to the new policy and add tests for
  each rule.

**Phase 2** — PostgreSQL detection (services `postgresql-x64-*`, registry
`HKLM\SOFTWARE\PostgreSQL\Installations`, ports), version check against a
pinned supported list, guided provisioning of a least-privilege role/database
using a one-time superuser password that is never stored, existing-database
reuse with migration status and backup-before-migrate, Edge Node diagnosis
(TCP vs auth vs `pg_hba` vs schema). PostgreSQL *installation* by Zirp: only
download-and-verify of a pinned EDB installer with a pinned SHA-256, after
explicit approval; to be decided with the owner because the installer is
offline today. Network adapter enumeration (`Get-NetIPConfiguration` /
`psutil`), DHCP warning, port checks.

**Phase 3** — site identity page (name, site code, country, timezone,
currency, plate country, admin), role-specific checks, deployment report
(Markdown + JSON under `logs\install\`, secrets redacted), hardware status
reporting derived from existing health data (not a new device framework).

**Phase 4** — documentation and clean-machine test procedure.

## 9. Compatibility risks

- **Live sites run with `deployment.json` already written.** Any new default
  must apply only when no database has been chosen. Loading must never turn a
  saved SQLite config into PostgreSQL or vice versa.
- `_legacy_config()` exists for pre-deployment-file installs; changing it could
  send an old working site to the wizard. Keep it, add a test.
- `role.json` / `SMARTPARK_ROLE_LOCKED` and `HKLM\SOFTWARE\Zirp\Role` values are
  read by the installer of the *next* version: keys must not change.
- Many tests construct `DatabaseConfig()` expecting SQLite as a convenient
  in-memory/test default (`test_production_deployment`, `test_sqlite_durability`
  and others). Changing the dataclass default would ripple into dozens of
  tests and runtime callers. Safer: keep the dataclass default, change the
  *fresh-install selection* (`default_database_config()` for server/edge roles
  and the wizard) and make the edge loader strict.
- PostgreSQL provisioning needs superuser credentials once; holding them in
  memory only and never logging them must be tested.
- Bundling a PostgreSQL installer grows the installer by ~350 MB; downloading
  it breaks the "no internet during installation" promise. Owner decision.

## 10. Test baseline

Run on 2026-12-07 on the development PC (Windows 11, which also has a live Zirp
install with its Windows services), using the staged embedded Python 3.11.9
from `build\installer\stage\python64` with pytest added to `sys.path`:

**1657 passed, 19 failed, 6 skipped** (18 min). The installer, wizard,
deployment-role, database-config, release-tool and migration tests all pass,
including `test_setup_wizard_validation.py`,
`test_deployment_roles.py`, `test_production_deployment.py`,
`test_windows_installer.py` and `test_installer_download.py`.

The 19 failures, none caused by inspection (no code was changed):

| Test(s) | Apparent cause |
|---|---|
| `test_windows_pipeline_startup` (4), `test_windows_services_launch` (2), `test_windows_service_recovery` (1) | The real `SmartPark*` services installed on this PC are seen by the launcher, so the mocked start path is never taken. Environment, but these cover service startup, so they must be rerun on a clean machine before Phase 3 work on startup. |
| `test_desktop_video_recovery` (4), `test_production_stabilization` (2) | `@pytest.mark.asyncio` tests; `pytest-asyncio` is not installed in this harness. |
| `test_recognition_measure`, `test_recognition_worker_runtime`, `test_recognition_worker_startup`, `test_fastalpr_only_pipeline` | Recognition environment: no FFmpeg on `PATH` for the decoder test, model/worker subprocess environment. Already known on this PC. |
| `test_db_link_failure_simulation::test_slow_link_does_not_freeze_the_service` | Timing-sensitive. |
| `test_event_outcomes::test_counts_and_kept_images_are_bounded` | `4 == 5` count assertion; not installation-related, not investigated. |

These are recorded as the baseline: later phases must not add failures, and
must not "fix" these by changing production behavior.

## 11. Out of scope but noticed

- The local `origin` remote still points at the old repository name; GitHub
  redirects it. Updating it is the owner's call.
- The brief describes the Android kiosk as a proposal; the repository has a
  working (emulator-verified, not hardware-verified) app. Documentation will
  describe it as it is, and the Windows installer will not claim it.

## 12. Phase 1 results (2026-12-07)

Defects D1, D2, D3, D4, D5 (wording) and D7 are corrected. D6, D8, D9 and the
PostgreSQL assistant part of D5 are Phase 2 and 3.

| File | Why it changed |
|---|---|
| `app/deployment.py` | One `ROLE_PROFILES` table (installer key, label, saved role/station, database policy, responsibility); `database_policy()`, `deployment_role_label()`. An Edge Node `deployment.json` naming SQLite, or naming no database, loads as `RECOVERY_REQUIRED` with its role kept; saving an Edge Node on SQLite as `CONFIGURED`/`CONFIGURING` is refused. No key or identifier changed. |
| `app/database_config.py` | `unreachable_message()`: an unreachable PostgreSQL gives the checks to make (service, `listen_addresses`, firewall, port) for a local or remote server, and no longer suggests SQLite. Dataclass defaults unchanged (see risk in section 9). |
| `app/install_checks.py` (new) | Measured requirement checks (64-bit runtime, LAN IPv4, API port, free disk); anything verified later is `NOT CHECKED` with the step that verifies it. |
| `app/desktop/setup_parts/20_pages.py` | Shared role labels and responsibilities; fresh Site Server pre-selects PostgreSQL; a database already chosen (configured, interrupted, legacy) is kept; SQLite text states the consequences and needs acknowledgement. |
| `app/desktop/setup_parts/30_validation.py` | Wording aligned. Fixed a latent bug: the Edge Node guard tried `setChecked(False)` on an auto-exclusive radio, which Qt ignores; it now selects PostgreSQL. The RBAC role name `Processing Node` in the database is unchanged. |
| `app/desktop/setup_parts/40_navigation.py` | Requirements page shows real checks instead of fixed `PASS` text; review page uses the shared labels. |
| `app/desktop/setup_parts/00_context.py` | Imports `role_profile`. |
| `packaging/installer/Zirp.iss` | Role page labels and descriptions from the shared table; notes that a Site Server needs PostgreSQL and that the Android kiosk is not installed here. Keys unchanged. |
| `docs/install.md`, `docs/database.md` | Role table with database per role; SQLite policy; Android vs Windows kiosk; version-neutral examples. |
| `docs/development.md`, `docs-site/index.html`, `docs-site/app.js` | `josiaO/ParkSystem` → `josiaO/Zirp`, blob links → `main`, stale `1.0.0-rc4` download/hash replaced with the latest-release page. |
| `tests/test_setup_wizard_validation.py` | The test that pinned SQLite as the fresh default now pins PostgreSQL; SQLite still needs explicit choice + acknowledgement. |
| `tests/test_installation_policy.py` (new) | 30 tests: role keys vs zirpctl, installer and guide labels, database policy, Edge Node SQLite rejection (load and save), existing SQLite/legacy sites preserved, wizard selection rules, honest requirement checks, unreachable-PostgreSQL message, URL check. |

Full suite after Phase 1: **1687 passed, 17 failed, 6 skipped**. All 17 are
baseline failures except `test_stability::test_ttl_cache` (50 ms TTL timing),
which passed 3 of 3 times when rerun alone. Two baseline failures did not
recur this run (timing). The Inno Setup script was not compiled in this phase;
the next installer build compiles it.

## 13. Phase 2 results (2026-12-07)

Decision recorded: Zirp **detects and prepares** PostgreSQL but does not
install it (the installer stays offline and does not bundle PostgreSQL).
Tested version: 18; 14 to 17 accepted with a warning; 13 and older refused.

| File | Why it changed |
|---|---|
| `app/postgres_assistant.py` (new) | Detection (registry, Windows service state, port and `listen_addresses` from `postgresql.conf`); version policy; error classification (timeout, refused, name, `pg_hba`, auth, missing role/database, permission) with remediation; `provision()` creates a NOSUPERUSER/NOCREATEDB/NOCREATEROLE login and an owned database only if missing, never alters or drops existing ones, sends a SCRAM verifier instead of the password, uses the administrator password once; reads live `listen_addresses`/`pg_hba` rules and says what Edge Nodes need; `backup_before_migration()` reuses `services.backup.dump_sql`. |
| `app/network_discovery.py` (new) | Read-only adapter list via one `Get-NetIPConfiguration` call (name, status, IPv4, prefix, gateway, DHCP); suitability (disconnected, loopback, link-local, virtual/VPN, DHCP, public); preferred adapter; per-role port table; TCP reachability with cause. |
| `app/database_config.py` | `preflight()` adds server version, superuser warning, `diagnosis`/`remediation`; fails on missing CREATE only when the schema must be created or upgraded, so a working current site is not blocked. |
| `app/deployment.py` | Optional `lan_interface`/`lan_address` (informational; the API still binds 0.0.0.0; older versions ignore the keys). |
| `app/desktop/setup_parts/*` | Network page: adapter picker with warnings and ports, refuses unusable adapters. Database page: Detect PostgreSQL, Create Zirp login and database (Site Server only, local server only), richer result text. Apply backs up a database with data before upgrading it; a failed backup stops setup without marking the deployment `RECOVERY_REQUIRED`. Edge Node connection test also probes the PostgreSQL port. |
| `app/desktop/launch.py` | Exports the installer role key (`SMARTPARK_INSTALLER_ROLE`) so the wizard knows whether cameras run on this Site Server. |
| `docs/database.md`, `docs/install.md` | Version table, assistant steps, manual SQL, Edge Node access (listen_addresses, pg_hba, firewall), failure table, existing-database backup; network section and port table. |
| `tests/test_postgres_assistant.py`, `tests/test_network_discovery.py` (new) | 60 tests, all against fakes or temporary SQLite: provisioning (fresh, reuse, superuser/NOLOGIN refusal, weak admin, old/untested versions, pre-15 grant, no DROP/ALTER, password never in SQL or report), detection, diagnosis, backup success/failure, wizard backup/provisioning/detection, adapter parsing and assessment, ports, wizard adapter selection. |

Smoke-checked on the development PC (read-only): PostgreSQL 18 detected as
running on 5432 with its `listen_addresses`; adapters listed with status and
DHCP flags.

Full suite after Phase 2: **1753 passed, 16 failed, 6 skipped**. All 16 are
baseline failures; none new.

Not covered yet (needs a real Windows machine and PostgreSQL, see Phase 4):
provisioning against a real server, `pg_dump` discovery under the service
account, adapter listing on Windows 10, and an Edge Node joining across a
real firewall.

## 14. Phase 3 results (2026-12-07)

| File | Why it changed |
|---|---|
| `app/desktop/setup_parts/*`, `app/domain/site.py` | New **Site** page: name, site code (validated, required on a new site), country, currency, language, timezone, plate format. Country suggests currency and timezone only on a new site. Stored values are kept unless the field was changed; an empty field never clears one. Replacing a stored name, code, country or currency needs explicit authorization and is checked read-only before anything is written. The welcome page says when a previous setup did not finish. `site_code` and `country` added to the site policy defaults. |
| `app/deployment_report.py` (new) | Role-specific checks (installation, configuration, connectivity, operation), hardware commissioning state per camera, barrier and kiosk from recorded evidence, read-only payment status, overall status in the order Installation Failed, Configuration Incomplete, Installation Successful, Operationally Verified. Markdown and JSON written atomically; recursive redaction of secret keys and URL credentials. |
| `packaging/installer/bin/zirpctl.ps1` | `zirpctl report`; the report runs after every successful activation (never fatal); an activation-in-progress marker is written at the start and removed on success, on a recorded failure and after a healthy rollback. A leftover marker is reported by `status`, the next `activate` (history event `interrupted-activation-detected`) and the report. |
| `docs/install.md` | Site page, interrupted setup, identity authorization, deployment report and its statuses, file locations. |
| `tests/test_deployment_report.py`, `tests/test_setup_site_identity.py` (new) | 35 tests: gate and camera state derivation (dry runs and stale contact are not evidence), edge node sees only its assigned gates, payments, status order, per-role evidence, redaction, full collection for Site Server / Operator / Kiosk against fakes and temporary SQLite, interrupted activation, zirpctl parse and marker; site code validation, keep-unless-changed, authorization guard (nothing written without it), interrupted-setup notice. |

Smoke-checked on the development PC (read-only): the report found the Site
Server services running, PostgreSQL 18, the schema current, and reported
**Installation Successful** with gates "Tested" (production mode, but no
barrier command accepted by Zirp in 7 days, which matches a site where
another system still moves the barriers). Optional services (shared cache,
media) absent from a release are not failures.

Full suite after Phase 3: **1787 passed, 17 failed, 6 skipped**. 16 are
baseline failures. The 17th, `test_slow_link_does_not_freeze_the_service`,
is a timing race between the 1 s pool timeout and the 1 s connect timeout
in code no phase touched; it passes intermittently when run alone.

Not covered yet (needs a real Windows installation, see Phase 4): the report
running under the installer after activation, DPAPI secret access from the
elevated zirpctl session, the activation marker across a real power cut, and
the site page on a high-DPI screen.


## 15. Phase 4 results and final deliverables (2026-12-08)

Phase 4 changed documentation only:

| File | Why it changed |
|---|---|
| `docs/installation/clean-machine-validation.md` (new) | Step-by-step validation of the installer on clean Windows 10/11 machines for every role. It covers fresh and existing PostgreSQL, Edge Node join and failure cases, upgrade, failed upgrade, rollback, interrupted installation and uninstall, and ends with a results table and the checks only a real site can do. |
| `docs/install.md` | First-install step corrected: on a first install the services start after setup, not at the end of the installer. Adds a troubleshooting section (log files, symptoms, causes, fixes). |
| `docs/operations.md` | `zirpctl report` added to the command list. |
| `docs/README.md` | Links to the validation procedure and this baseline. |

The installer script (`packaging/installer/Zirp.iss`, changed in Phase 1)
was compiled with Inno Setup 6 against the existing staged build and the
Phase 3 `zirpctl.ps1`: it compiled without errors (exit 0). That build was
a compile check only, not a release, never installed, and deleted afterwards.

Full suite after Phase 4: **1788 passed, 16 failed, 6 skipped**. 15 are
baseline failures (installed SmartPark services on the development PC, no
pytest-asyncio, FFmpeg/recognition environment, timing). The 16th,
`test_circuit_opens_and_half_opens`, is a timing test that passed 3 of 3
runs on its own; Phase 4 changed no code. Two baseline failures passed this
run, including the Phase 3 timing race.

### Where each deliverable is

| # | Deliverable | Where |
|---|---|---|
| 1 | Installation baseline | This document, sections 1 to 11 |
| 2 | Guided installation wizard | `app/desktop/setup_parts/*`: network, site, database pages, review, interrupted-setup notice |
| 3 | Safe PostgreSQL setup assistant | `app/postgres_assistant.py`; wizard database page; `docs/database.md` |
| 4 | Network discovery and validation | `app/network_discovery.py`, `app/install_checks.py`; wizard network page |
| 5 | Role definitions and documentation | `app/deployment.py` (`ROLE_PROFILES`), `Zirp.iss` labels, `docs/install.md` |
| 6 | Site configuration | Wizard Site page; `app/domain/site.py` (`site_code`, `country`) |
| 7 | Deployment verification and report | `app/deployment_report.py`, `zirpctl report` |
| 8 | Recovery and upgrade safeguards | Pre-setup backup, activation marker, Edge Node SQLite refusal, RECOVERY_REQUIRED handling; existing versioned activation, pre-upgrade backup and health rollback kept unchanged |
| 9 | Automated tests | `tests/test_installation_policy.py`, `test_postgres_assistant.py`, `test_network_discovery.py`, `test_deployment_report.py`, `test_setup_site_identity.py`, updated `test_setup_wizard_validation.py` |
| 10 | Installation and troubleshooting docs | `docs/install.md`, `docs/database.md`, `docs/operations.md` |
| 11 | Modified files and why | Sections 12 to 15 |
| 12 | Test results | Below, and per phase in sections 12 to 14 |
| 13 | Limitations and hardware tests | Below, and `clean-machine-validation.md` section 12 |
| 14 | Clean-machine procedure | `docs/installation/clean-machine-validation.md` |

### Test requirements of the brief and what covers them

| Requirement | Automated (fakes, temporary SQLite) | Needs a real Windows machine |
|---|---|---|
| Role selection, database default, SQLite restrictions | `test_installation_policy.py`, `test_setup_wizard_validation.py` | Installer role pages (procedure 3 to 7) |
| PostgreSQL detection, reuse, missing/misconfigured, auth and connection failure | `test_postgres_assistant.py` | Real server, `pg_dump` under the service account (procedure 3, 4) |
| Edge Node connectivity failure | `test_network_discovery.py`, `test_postgres_assistant.py` | Real firewall and `pg_hba` (procedure 5) |
| Adapter selection, required ports | `test_network_discovery.py` | `Get-NetIPConfiguration` on Windows 10 1809 |
| Existing configuration preservation, site identity | `test_setup_site_identity.py`, `test_installation_policy.py` | Procedure 4 |
| Deployment report | `test_deployment_report.py` | Report under the installer and DPAPI access (procedure 2) |
| Interrupted installation | `test_deployment_report.py` (marker), `test_setup_site_identity.py` (wizard notice) | Hard power-off during activation (procedure 9) |
| Upgrade and rollback | `test_windows_installer.py` (static checks of `zirpctl.ps1`), PowerShell parse test | Procedure 8; the activation logic itself only runs on Windows with services |

### Outstanding limitations

- No clean-machine installation has been run yet. **Zirp is not
  production-ready for any role until `clean-machine-validation.md` has been
  completed and recorded.**
- Zirp detects and prepares PostgreSQL but does not install it (decision
  recorded in section 13).
- The deployment report cannot see receipt printers, QR scanners, RFID
  readers or cash devices, so a Windows Payment Kiosk stops at Installation
  Successful.
- "Operationally Verified" relies on recorded evidence (plate reads, accepted
  barrier commands in the last 7 days). A site where another system still
  moves the barriers correctly stays at Installation Successful.
- PostgreSQL remote access for Edge Nodes (`listen_addresses`, `pg_hba.conf`,
  the 5432 firewall rule) is explained but left to the technician on purpose.
- The `origin` remote of the development checkout still points at the old
  repository name; GitHub redirects it.
- The Android cash kiosk has been tested on an emulator only, not on the
  kiosk hardware.
