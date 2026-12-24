# Design: Manager and Owner view

Status: **approved in December 2026, with the recommendations below. Being built in the order at the end.**

Three questions, answered in under a minute on a phone: is the money right, what
needs me, and how is the business doing. The desk's Dashboard stays as it is,
apart from the corrected counts below.

## Decisions

| # | Question | Decision |
|---|---|---|
| 1 | The role was to get `sessions.view`, `payments.view`, `alerts.view` and `dashboard.view`. Today those also allow six write actions: correct a plate (two routes), print a receipt again, check pending payments again, snooze the backup reminder, answer a kiosk help call. | Give Manager only **new** permissions: `manager.view`, `manager.plates`, `reports.view`. Existing roles keep working unchanged. |
| 2 | Test payments count as money today. | Leave them out everywhere. Totals drop on a site that used them. |
| 3 | Cars that turned away at the entry (cancelled entries) count as entries today. | Leave them out everywhere. |
| 4 | A payment has no gate of its own, and a driver often pays before the exit is known. | Count money by the visit's **entry gate**. It is known when paying and never changes, so a closed day stays the same. |
| 5 | Who closes and approves a day? A Manager may not change anything. | The person who took the cash enters the count. A Supervisor or Admin approves it, never the same person. The Manager sees the result. |
| 6 | Back-office pages answer only the site's own network. An owner at home gets the e-mail, but its link will not open. | Keep it so. For use from outside, add a VPN's address range to the allowed networks. |
| 7 | PDF needs a program library on the server. | Add one, ReportLab (open source, BSD licence). |

## Screens

**Back-office home, phone first (360 px, no sideways scrolling).** Replaces the
Overview for everyone who may see it. From top to bottom:

1. One sentence: "All good at 14:05" or "2 things need you", with *data as of*.
2. **Needs your attention**: at most five lines, then "show all". Each line has
   its age, who should handle it, and one link. A Manager looks; the change
   itself is made by a Supervisor or Admin.
3. **Money today**, against yesterday at the same time and against the usual
   weekday. Then week, month, cash at risk and the last close.
4. **30-day line** of money collected.
5. **Site cards**: Good, Needs attention or Down, with one plain reason, and how
   full the site is.
6. **Where money could leak**: free exits, manual openings, unpaid exits, by
   person, gate, hour and reason.

Items 1 to 4 fit within two phone screens. Charts are SVG drawn on the server,
so no chart library is loaded.

**Details page**: the list behind any number, 50 rows at a time. Plates and
photos stay hidden until one item is opened, and each opening is audited.

**Trends** (30 or 90 days): money, entries, stay, money per entry, peak hour
and day, visitor mix, subscriptions. **Reports**: filters for period, site,
gate, person and method; CSV and PDF. **Daily close**: count, difference,
approve, correct.

**Desktop**: one "Manager" page with the same numbers, plus Reports. A Manager
does not see the operator pages. The daily close is added to the desk screen
for operators and supervisors.

**Settings → Owner digest**: recipients, time, daily and weekly on/off, and
"Send me a sample now". Admin only.

## Roles

| | Manager | Owner |
|---|---|---|
| Manager view, trends, reports, exports | Yes | Yes |
| Plates and photos, one item at a time | Yes, audited | No |
| Plates in reports and their files | Hidden | Hidden |
| Any change, settings, users, gates, payments | No | No |

Both still change their own password and two-step sign-in. A test calls **every**
write and settings route with both roles and expects 403, so a route added later
is covered too.

## Metrics

Each is defined once, in `app/services/figures.py`. The desk Dashboard, Manager
view, reports, CSV, PDF and digest all call it. Every period is in site time and
includes its start but not its end. Test visits and test payments never count.

| Metric | Exactly what it counts |
|---|---|
| **Collected** | Payments with status succeeded, by the time they were **confirmed**: all methods, subscriptions included, tax included. Money a provider later took back is not subtracted; it is shown beside it. |
| Reversed | Payments the provider reported as reversed or refunded, by the time of that report. |
| Method | Cash (desk, kiosk and office), mobile money, card, bank and other. Subscriptions are a separate split, so nothing is counted twice. |
| Taken by | The kiosk for kiosk cash, else the signed-in person, else "Phone or system". |
| Usual weekday | Average of the last four same weekdays, up to the same time of day. Shown only when all four have data. |
| Unusual day | More than 30% away from the usual weekday, on a finished day. |
| **Entries** | Visits by entry time, without cancelled entries. |
| **Exits** | Visits by exit time. Includes visits closed by a supervisor, also shown apart. |
| **Inside now** | Visits not closed at this moment. |
| Full | Inside now ÷ `capacity` (new site setting). Without it, only the count. |
| Average stay | Exit minus entry, for visits that left in the period, without supervisor closes. |
| Money per entry | Collected without subscriptions ÷ casual entries. |
| **Unpaid inside** | Casual visits inside and not fully paid. The fee may not be fixed yet. |
| **Free exit** | Casual exit with a fee of zero, including the free minutes. |
| **Unpaid exit** | Casual exit where the fee is higher than what was paid. Its value is the difference: a real figure, not an estimate. |
| Manual opening | Each recorded opening that Zirp did not authorise itself. |
| Estimated value | Manual openings with no known amount, and free exits past the free minutes × the site's typical fee. Always marked "estimate". |
| Typical fee | Middle value (median) of casual fees paid in the last 30 days; needs at least 20. |
| Often opened by hand | The same plate three or more times in 30 days. |
| Entry without exit | Inside longer than a limit you set (default 24 hours), casual only. |
| Cash at risk | Cash taken since that person's or kiosk's last approved close. |
| Expected cash | Attended desk: cash payments since the last close. Kiosk: face value of the notes, with the change owed by the attendant shown apart. |
| Cash difference | Counted minus expected. |
| Failed payments | Mobile prompts sent in the period that brought no money: refused, not answered in time, or a wrong amount. |
| Waiting payments | Mobile prompts still open after 15 minutes, amounts that did not match, and kiosk cash cases to solve. |
| Plate corrections | Reads corrected by a person ÷ all reads, by gate. Kept 180 days, like the reads. |
| QR exits | Exits opened by scanning the ticket. Counted from the day this is installed. |
| Subscriptions | Active now, new in the period, ending within 14 days, and ended without renewal in the last 30 days. |
| Site status | **Down**: no contact with the lane PC, or no entry or exit camera working. **Needs attention**: a camera, printer, backup, disk or payment problem. **Good**: neither. |

**Stale data.** If a lane PC has been silent for more than 5 minutes, the page
says so next to the numbers. Sites in one database can be filtered; two separate
Site Servers are **not** added together.

## Daily close

New table `cash_closes`. A close covers all cash since the same person's or
kiosk's previous close, so every payment falls into exactly one. It goes from
*counted* to *approved*. Approval stores the figures and locks the row, and the
database refuses later changes. A correction is a new row that names the old
one, with a reason. The site's day report adds up its closes and lists anyone
who took cash and has not closed. The kiosk cash-box count stays and becomes the
kiosk's part of this.

## New endpoints

| Endpoint | For | What |
|---|---|---|
| `GET /manager/summary?period=&site=` | `manager.view` | Everything on the home page. Periods: today, 7 days, 30 days, week, month |
| `GET /manager/trends?days=30\|90&site=` | `manager.view` | Lines, peaks, visitor mix |
| `GET /manager/items?kind=&period=&site=&page=` | `manager.view` | The list behind a number, without plates |
| `GET /manager/items/{kind}/{id}` | `manager.plates` | One item with plate and photo; audited |
| `GET /reports/daily-close`, `/reports/monthly` with `format=csv\|pdf` | `reports.view` | The two new reports |
| `GET /reports/summary`, `/reports/*.csv` | also `reports.view` | Existing, with gate, person and method filters; plates, and what people typed about a manual action, hidden for these two roles |
| `GET /cash-closes`, `POST /cash-closes` | `payments.create` (own) | See and enter a count |
| `POST /cash-closes/{id}/approve`, `/correct` | new `cash.approve` | Supervisor and Admin |
| `GET`, `PATCH /settings/digest`, `POST /settings/digest/sample` | `settings.manage` | New recipients need the password again |

No answer contains secrets, camera addresses or raw error text; a test looks for
them.

## Digest

Plain text with a small table: collected and change, cash difference, free and
manual exits, busiest hour, open items, status. No plates, no pictures. It uses
the existing retrying message queue. A unique key per site and day stops a
second e-mail after a restart. If the server was off at the chosen time, it goes
out later the same day.

## Speed

Counting is done by the database, in groups. There are no indexes today on entry
time, exit time or payment confirmation time; one migration adds them, together
with a column for reversals. Target with 1 million visits and payments: 0.3 s
warm, 2 s cold. Measured on a throwaway PostgreSQL, never on the site's.

## Order of work

Each step is usable alone and gets its own commits and tests.

1. **One definition of every number**, used by the desk Dashboard and reports; indexes; speed test.
2. **Roles** and the 403 test.
3. **Summary, items and trends** endpoints.
4. **Back-office** home, details and trends.
5. **Daily close**, on desk and back office.
6. **Reports** as CSV and PDF, with a test that all totals agree to the cent.
7. **Digest.**
8. **Desktop** Manager page.

**Step 8 is done:** `app/desktop/manager.py`, the page **Manager** in the desktop
app. It reads `GET /manager/summary`, `/manager/trends` and `/manager/items`,
the routes of the back office, so the numbers cannot differ. What the building
settled:

- **A Manager or Owner sees two pages**, Manager and Reports, and none of the
  operator's commands in the menu or on the keyboard. An Admin sees Manager as
  one more page; the operator's Dashboard is unchanged.
- **What each number counts** is one list of texts in `app/services/manager_items.py`.
  The desktop shows it as help on the number; the back office, where a phone has
  no hover text, under "What each number counts".
- **An item** is asked for once each time it is opened, so there is one line in
  the audit log for each look. Its plate and photo are cleared when it closes.
- **When the Site Server does not answer**, the old numbers stay with their time
  and a red line says that they were not updated.
- It reads again every minute while it is on the screen, and is in Kiswahili too.

**Step 7 is done:** `app/services/digest.py`, `app/api/digest.py`, migration
0032, and **Owner digest** under Integrations on the desktop and in the back
office. It is off until an administrator adds a recipient. What the building
settled:

- **It covers finished days:** the daily one the day before, the weekly one the
  seven days before. Its numbers come from the code of the daily-close report,
  and a test compares them. Open items and the state of the site are of the
  moment it is made.
- **Once:** `staff_notifications.dedupe_key` is unique in the database. A second
  server, a restart or another chosen time on the same day sends no second one.
- **Late:** a daily one is made up for on the same day, a weekly one until the
  next. While e-mail fails, Zirp keeps trying for 16 hours, longer than for alerts.
- **Switched on after the chosen time**, it begins at the next one.
- **Every change needs the password again**, not only new recipients, and the
  alert recipients are told. A sample goes only to a saved recipient.
- **Staff do not see it** in their list of notifications: it holds the site's money.
- The e-mail is plain text and, for programs that show it, the same words with
  tables. The text has lines and no columns, because phones do not keep them straight.
- **The link** uses the server's name, or the address typed in the settings.

**Step 6 is done:** `app/services/site_reports.py` (the tables), `report_pdf.py`
(the PDF, with ReportLab 5.2.0) and `app/api/report_routes.py` (all report
routes), with the page **Reports** on the desktop and in the back office. What
the building settled:

- **Who reads the two reports:** `reports.view` or `cash.approve`. They name what
  was expected of each person, so an operator does not get them.
- **Both hold:** a summary beside the week or month before, money by method,
  person and entry gate, the cash of the period and where it stands (approved,
  waiting, not counted), the counts, entries and exits per gate, who parked, and
  the ways a car left without the money. The month adds a row for every day and
  the subscriptions.
- **Every total row is added up from its own table**, and a test compares each
  with a sum made payment by payment, on SQLite and PostgreSQL. A report reads
  the database as it was at one moment, so a payment stored meanwhile is in all
  of its tables or in none.
- **Nothing typed and no plate** is in the two reports, also not a count's note.
- **Filters** on the lists: site, gate, person or kiosk, method. Person and
  method narrow the money only; lists that cannot be filtered say so.
- **Names are only letters** in a file: never a formula in a spreadsheet, never
  an instruction in the PDF.
- A PDF shows at most 1,000 rows of a list and says so. The CSV has them all.
- The back office used to cut off the last second of the last day and had the
  time zone of East Africa built in. It now sends plain dates, read as days of
  the site.
- The routes of the daily close and the Manager view did not follow the module
  switches. Now they do.

With 1 million visits, first call: a day 0.6 s, a month 2.6 to 3.3 s, its PDF 0.2 s more.

**Step 5 is done:** `app/services/cash_close.py` (the rules), `app/models/cash.py`
(two tables and their locks), `app/api/cash_close.py` (the routes), migration
0031, the page **Daily close** on the desktop and in the back office. What the
building settled:

- **One payment, one close.** A second table, `cash_close_payments`, names the
  close of every counted payment, with the payment as its key. A payment that is
  stored in the moment of a count is in that close or in the next, never in both
  or in none.
- **The locks are triggers** in the database: what was counted never changes, an
  approval happens once, and nothing is deleted. Undoing migration 0031 removes
  the tables and with them every close: make a backup before going back.
- **Nobody is told what is expected** of them before they have counted. The
  reports still show takings by person to everyone who could read them before.
- **Counting for somebody else.** A supervisor can count for a person who went
  home, for a kiosk, or for cash stored without a name, and says why. Then
  neither of the two may approve. Without this such cash would stay at risk for
  ever. A site with one supervisor needs the administrator for that approval.
- **A correction** waits for its own approval by somebody who did not enter it.
  Until then an approved count goes on counting. People cannot correct the count
  of their own cash.
- **The day of a close** is the site's day in which the cash was counted; a
  correction belongs to the day of the count it corrects.
- **The first close** of a person goes back 30 days, no further.
- **Several sites in one database** are counted apart, each with its own close.
- **Kiosk counts of before** are copied as approved, without a name for who
  approved them, so that cash at risk does not jump on the day of the update.

**Also done, asked for with step 5:** entries and exits per gate, and the same
breakdowns in both places. The desktop's Dashboard shows them from
`GET /dashboard/breakdown`, which uses the code of the back office's home page.
Names (who took money, who opened by hand) are there only for people with
`cash.approve` or `manager.view`. The back office got who parked and the gate
decisions, which only the desktop had.

With 1 million visits, first call: breakdown today 0.5 s, 30 days 1.3 s; the
day's closes 0.3 s; a first count over 30 days with 11,000 payments 1 s.

**Step 4 is done:** the back office has the home page, `/admin/details` (the list
behind a number, and one item) and `/admin/trends`. What the building settled:

- **Who sees what:** everyone with `manager.view` starts on the new home page.
  Others keep the old overview with lanes and latest payments.
- **The period filter** belongs to the lower half of the home page. The sentence,
  attention, money and site cards always show now.
- **Charts** are drawn on the server as planned. A small script of our own adds
  the reading under a finger, the mouse or the arrow keys, and every chart has its
  numbers in a table too.
- **Opening an item** is an ordinary link, never fetched ahead of a click, so the
  audit log names only items somebody really opened.
- **Reading again:** a button, and by itself when somebody comes back to a page
  left open for over a minute. Never in the background.
- **Not filtered:** a name in "by person" or "by reason" does not open its own list.
- The lists say whether they follow the period, and the numbers name every site,
  so that the page shows a filter only where it changes something.

Looked at with three months of invented traffic at 360 and 1,280 pixels wide, as
Manager, Owner, Admin and Operator. The first four parts end at 1,207 pixels on a
phone, within two screens, with five lines of attention.

**Step 3 is done:** `app/services/manager_view.py` (summary and trends),
`manager_items.py` (lists and single items), `site_health.py` (status in plain
words) and `app/api/manager.py` (the four routes). What the building settled:

- **Two new site settings**, on the desktop under Settings, Site: *Parking
  spaces* and *Long stay after* (24 hours unless changed). They belong to the
  site of that page; another site in the same database shows only its count.
- **Amounts that did not match** wait for 30 days and then leave the list,
  because nothing in Zirp closes them. They still count as failed payments.
- **Cash at risk** for a person who was never counted looks back 30 days. Until
  the daily close existed (step 5) that was every person; a kiosk already started
  at its last cash-box count.
- **Free minutes** for the estimate are the longer of the day's and the night's,
  so that no stay is suspected by mistake.
- **Typed reasons** are shown only when the same words were used three times or
  more and hold no digit, since a reason may name a car. The rest is "Other".
- **A lane PC that was never connected** is "Needs attention", not "Down".
- **One item** can be opened only while it is on its list, and is written in the
  audit log as `manager.item_view`, without the plate.
- The plate accuracy in the reports is now counted by the database too.

Measured like step 1, with 400,000 plate reads added (6 months), first call.
The site status checks are part of it. An answer is then kept for 20 seconds,
the trends for 5 minutes.

| | First call |
|---|---|
| Summary, today | 1.3 s |
| Summary, 30 days | 1.9 s |
| Trends, 30 days | 1.1 s |
| Trends, 90 days | 2.2 s |
| A list, 50 rows of 30 days | 0.5 s or less |
| One item | 0.2 s |
| Report, 30 days, plate reads included | 2.1 s |

Migration `0030_manager_view` adds the two indexes this needs.

**Step 2 is done:** `tests/test_view_only_roles.py` tries every route with both
roles. If a site already made its own role called Manager or Owner, that role
stays as the site made it.

**Step 1 is done.** These figures changed on the desk Dashboard and in the reports:

| Figure | Before | Now | Effect |
|---|---|---|---|
| Money collected | Test payments included | Left out | Lower on a site that used them |
| Entries | Cancelled entries and test visits included | Left out | Lower or the same |
| Exits, cars inside | Test visits included | Left out | Lower or the same |
| Unpaid inside, Dashboard | Casual cars not marked paid | Also those that paid and then stayed longer | Higher or the same |
| Unpaid inside, reports | Only cars whose fee was already fixed | Every casual car not fully paid | Higher; now equal to the Dashboard |
| Average stay | Visits closed by a supervisor included | Left out | Usually shorter |
| Failed payments | Always 0: it looked where failures are never written | Counts the failed prompts | Higher |
| Method | Office sales had their own names; reports used the raw codes | Cash, Mobile money, Card, Bank, Other | Same money, clearer names |
| Cash taken by a kiosk | Under the kiosk's service account | Under the kiosk's name | Same money |
| Payments list and CSV | Newest 500, silently cut | 500 on screen, 200,000 in a file; a cut list says so | The file adds up to the total |

Test payments made earlier in the mobile provider's own test mode were never
marked, so they cannot be recognised and still count. New ones are marked.

Measured with 1 million visits and 1 million payments over a year, first call,
without the cache. "Before" is the old code without the new indexes.

| | Before | Now |
|---|---|---|
| Dashboard, today | 3.7 s | 0.4 s |
| Dashboard, 30 days | 7.8 s | 1.4 s |
| Report, 1 day | 2.5 s | 0.2 s |
| Report, 30 days | 9.9 s | 1.0 s |

These reports had no plate reads in the test data; the plate accuracy part is
counted one read at a time then, and moved to the database in step 3.

## Not included

Refunding from the Manager view, assigning an open item to a named person,
adding up separate Site Servers, a phone app, and forecasts.
