# Hardening report, December 2026

What was asked for in six phases, what was done, what was left and why, and what
only a real site can show. Everything is on the branch `production-readiness`.

## Fixed

| Point | What it does now | Code | Test |
|---|---|---|---|
| 1.1 Secrets | Payment, e-mail, SMS and webhook keys are in the protected store. Old values move there at the first start and leave no `.bak` | `app/env_tool.py`, `app/services/secrets_migration.py` | `test_integration_secrets.py`, `test_env_tool.py` |
| 1.2 Password again | Payment, alert, user, role and kiosk changes ask for the password | `app/services/step_up.py`, `app/desktop/common.py` | `test_step_up.py` |
| 1.3 Owner is told | A message for each change of money, alerts, users and kiosks | `app/services/staff_notifications.py` | `test_owner_alerts.py` |
| 1.4 Audit log | Address and computer, key fingerprints, and seals that show tampering | `app/services/audit.py` | `test_audit_trail.py` |
| 1.5 Outgoing calls | Typed addresses cannot reach this server or the LAN | `app/services/outbound.py` | `test_outbound_guard.py` |
| 1.6 Sign-in | Phone codes, one-time first password, password rule | `app/desktop/sign_in.py` | `test_sign_in_strength.py` |
| 1.7 Exposure | Staff pages only on the site's own networks, https-only cookie | `app/services/public_ingress.py`, `app/api/public_access.py` | `test_admin_lan_only.py`, `test_public_access.py` |
| 2.1 Integrations | One page with cards, tests and a table of recipients. Flutterwave is gone | `app/desktop/integrations.py`, `portal/components/admin/Integrations.tsx` | `test_control_center.py`, `test_alert_recipients.py` |
| 2.2 Callback | A guide and a check through the public address | `app/api/public_access.py` | `test_public_access.py` |
| 2.3 Installer | PostgreSQL 18 comes with it, signing is prepared, setup checklist | `packaging/installer/`, `app/desktop/checklist.py` | `test_postgres_bundle.py`, `test_setup_checklist.py` |
| 2.4 Kiosk setup | Setup code, lock helper, other networks, signed release build | `android-kiosk/`, `docs/kiosk-install.md` | `test_kiosk_lock_helper.py`, `test_kiosk_networks.py`, `SetupCodeTest.kt` |
| 3 Kiosk security | Encrypted and pinned by default, no credential in a log, R8 | `android-kiosk/`, `app/http_tls.py` | `test_kiosk_tls.py`, `PairingTest.kt`, `PlainTextTest.kt`, `SecretsStaySecretTest.kt` |
| 4 Backups | Written straight to the disk, copied elsewhere, restored as a test each month | `app/services/database_dump.py`, `backup_copy.py`, `backup_check.py` | `test_backup_files.py`, `test_backup_care.py` |
| 4 Disk | Old reads and photos are deleted; warnings at 20% and 10% free | `app/services/retention.py` | `test_retention.py` |
| 4 Event loop | No database work of the cameras on the main loop; `/metrics` | `app/services/` | `test_loop_database_free.py`, `test_metrics.py` |
| 4 Gates | A database break never opens a barrier and never loses a paid exit | `app/services/` | `test_outage_during_decision.py` |
| 4 Lane PCs | A login for each lane PC, services without administrator rights: both off by default | `app/lane_login.py` | `test_lane_login.py`, `test_service_accounts.py` |
| 5 Tests | The whole suite runs on Windows in four parts; gitleaks in CI | `.github/workflows/` | the suite itself |
| 6 One definition | Every number is counted in one place | `app/services/figures.py` | `test_figures.py` |
| 6 Manager view | Back office and desktop: attention, money, sites, traffic, leaks, trends | `app/services/manager_view.py`, `app/desktop/manager.py` | `test_manager_view.py`, `test_manager_pages.py`, `test_desktop_manager.py` |
| 6 Only looking | Manager and Owner change nothing: every route is tried with both | `app/api/runtime_parts/01_bootstrap.py` | `test_view_only_roles.py` |
| 6 Daily close | Count, approve, correct; an approved close is locked | `app/services/cash_close.py` | `test_cash_close.py` |
| 6 Reports | Daily close and month as screen, CSV and PDF, equal to the cent | `app/services/site_reports.py`, `report_pdf.py` | `test_site_reports.py` |
| 6 Digest | Daily and weekly e-mail for the owner | `app/services/digest.py` | `test_digest.py` |

## Speed with 1 million visits

First call, throwaway PostgreSQL on a development PC, nothing cached.

| Answer | Before | Now |
|---|---|---|
| Dashboard, today | 3.7 s | 0.4 s |
| Dashboard, 30 days | 7.8 s | 1.4 s |
| Manager view, today / 30 days | none | 1.3 s / 1.9 s |
| Trends, 30 / 90 days | none | 1.1 s / 2.2 s |
| A list, 50 rows / one item | none | 0.5 s / 0.2 s |
| Report of a day / a month | none | 0.6 s / 2.6 to 3.3 s |

The target was 0.3 s warm and 2 s cold. Trends over 90 days and the monthly
report are slower than 2 s. The Manager view is kept for 20 seconds and trends for
5 minutes, so a second look is quick.

## Left, and why

- **Lane PC logins and restricted services** stay off until a site has tried them.
- **`runtime_parts`** only has a plan, as asked (`docs/architecture/`).
- **The sign-in throttle** stays in memory: one Site Server runs one process. The limit is written down.
- **Research folders** are out of the current files, still in the git history.
- **Two Site Servers are not added together.** Sites in one database can be filtered.
- **Audit points M2, M3, M4 and M6** (barrier drivers, an API for others, finding the server, one connection) were not part of the order.

## Needs a real site

1. Installing and updating on a clean Site Server and a lane PC. Back up first, Site Server before lane PCs.
2. The encrypted kiosk port, the printer, the cash box and the lock on the real kiosk.
3. A real ClickPesa payment with its callback from the internet.
4. The digest and alerts through the site's own e-mail and SMS account.
5. The nightly copy to the site's own network folder.
6. Lane PC logins and restricted services, before they are switched on.
7. A day of real cash: count, approve, and compare with the drawer.
8. The Kiswahili wording, read by a fluent operator.
