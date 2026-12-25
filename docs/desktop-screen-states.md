# Desktop screen states

Status: December 2026. Every page, panel and dialog of the desktop is in exactly one state at a time, and says so in the same way everywhere. This page lists the states, which page has which, and what a new page must do.

Pictures: [ui-states/](ui-states/), one per page: first read, nothing there yet, failed with nothing to show, failed with the last good data kept. They hold made-up data and are drawn again with `python tools/desktop_state_pictures.py` (needs `pytest`).

## The states

| State | What the person sees | Where it lives |
|---|---|---|
| Loading | A moving bar and what is being read | `StatePanel.show_loading` |
| Updating | The old rows stay, "Updating..." | `StatePanel`, `FreshnessLabel` |
| Ready | The rows, "Updated hh:mm:ss" where data ages | `StatePanel.show_ready` |
| Nothing yet | Why it is empty and one button that starts it | `StatePanel.show_empty`, `show_rows` |
| No match | "Nothing matches these filters" and "Clear filters" | `StatePanel.show_no_match` |
| Not set up | What is missing and one button | `StatePanel.show_setup` |
| Failed | What failed, why, "Try again"; the last good rows stay, greyed | `StatePanel.show_error` |
| Not allowed | Said in place of the rows, before anything is pressed | `StatePanel.show_not_allowed`, `view_only` |
| Server away | One line at the top of the window; it tries again by itself | `ConnectionMonitor`, `ConnectionBanner` |
| Signed out | One prompt; the page and what was typed stay | `MainWindow` |
| Old | The time turns amber, then red | `FreshnessLabel` |
| Busy | The button waits and cannot be pressed twice | `common.run_task` |
| Not known | A command or a save that got no answer in time is never called failed or done | `ask_and_save`, `command_gate` |
| Result | A short line in the window, no pop-up | `say`, `warn`, `problem` |
| Question | Names the thing and what follows; the default is No | `confirm` |

## In every page

These belong to the window or to the shared parts, so they are not repeated below.

| State | Test (`tests/`) |
|---|---|
| The server away: said within 10 s, page timers rest, the open page is read once when it is back | `test_desktop_states.py`: `test_an_unplugged_cable_is_said_within_ten_seconds`, `test_page_timers_rest_while_the_line_is_down`, `test_the_open_page_is_read_once_when_the_server_is_back` |
| Signed out: one prompt, same page | `test_three_pages_find_the_session_ended_and_there_is_one_prompt` |
| Busy: no second press | `test_a_button_asked_twice_keeps_its_own_words` |
| No secret, program listing or Python words in a message | `test_messages_and_details_never_carry_a_secret`, `test_no_program_listing_and_no_python_words` |
| Every sentence of the states in Kiswahili | `test_every_word_of_the_states_exists_in_swahili` |
| No failure dropped without a word, no new pop-ups | `test_desktop_guards.py` |

## Page by page

"done" means shown and tested. "—" means not applicable. Letters point to the notes below. Tests are in `tests/test_desktop_page_states.py` unless said otherwise; the four that run for every list are `test_first_loading_then_the_rows`, `test_empty_is_explained`, `test_a_failure_keeps_the_old_rows_and_offers_to_try_again` and `test_no_permission_is_said_in_place_of_the_list`.

| Page or dialog | Loading | Nothing yet | No match | Failed, retry, old data kept | Not allowed, view only | Age of the data | Its own states |
|---|---|---|---|---|---|---|---|
| Sign in | done | — | — | done | — | — | wrong password, locked for how long, server away with another address, another release (a) |
| Dashboard | done | done (not set up) | — | done, per part | — | done | partly failed (`test_desktop_states.py`) |
| Live gates | done | done (not set up) | — | done | done | done | picture stopped, recognition, barrier opened / failed / not known (`test_desktop_states.py`) (b) |
| Sessions, kiosk lookup | done | done | done | done | done | done | phone payment waiting blocks cash, visit changed meanwhile |
| Payments | done | done | done | done | done | — | only the newest 1,000 said |
| Reports | done | done | done | done | done | — | export progress, stop, where it went |
| Gates | done | done | — | done | done | — | barrier not known |
| Vehicles | done | done | — | done | done | — | refused save keeps what was typed |
| Linked vehicles | done | done | — | done | done | — | — |
| Visitor passes | done | done | — | done | done | — | — |
| Exits waiting | done | done | done | done | done | — | — |
| Subscription plans | done | done | — | done | done | — | — |
| Applications | done | done | done | done | done | — | — |
| An account's subscription | done | done | — | done (c) | done (c) | — | — |
| Tariffs | done | — | — | done, form hidden until read | done | — | (d) |
| Simulation | — | — | — | done (c) | — | — | — |
| Users and roles | done | done | — | done | done | — | does not open without the roles list |
| Kiosk devices | done | done | — | done | done | — | waiting kiosks could not be read (c) |
| Cameras | done | done | — | done | done | — | does not open without the gates list |
| Detections | done | done | — | done | done | done | older reads on request (e) |
| System Health | done | — | — | done, "OFFLINE", last words called old | — | done | — |
| Hardware checks | done | — | — | done | — | — | — |
| Settings: Site, Parking rules, Tickets, Mobile money, Alerts, Recognition, Developer | done | — | — | done, form hidden until read | tab hidden without the permission | — | why a printer is missing (d) |
| Settings: Camera calibration | done | done (c) | — | done (c) | tab hidden | — | one camera that could not be read is "Not known" (c) |
| Settings: Integrations, Owner digest, Internet access, Kiosks, Advanced, Lane assignment, Modules, Test data, Provider | done | — | — | done, form hidden until read | tab hidden without the permission | — | "Not set up" said per card (`test_desktop_integrations.py`) (d) |
| Setup checklist | done | — | — | done | — | — | each step says done, missing or not known |
| Daily close | done | said under the table | — | done | done | — | — |
| Manager, Trends | done | done | — | done | — | "Data as of", silent site named | item and list windows with retry |
| My sign-in | done | — | — | done | — | — | — |

Notes:

- (a) "Setup not finished" is not a sign-in state: a computer that is not set up opens the setup wizard before the sign-in window.
- (b) **Gap:** the ticket printer of one lane is not shown per lane. The server reports one printer state for the site (`GET /printers/status`).
- (c) Uses the shared part, but has no test of its own.
- (d) **Gap:** a refused save says why above the form or in the window, not next to the field, because the server's answer does not name the field. **Gap:** two people changing the same settings, tariff, gate, user or vehicle at once are not warned: the server has no version of these rows to compare. The last save wins, as before.
- (e) The server answers with 100 reads at most. Older ones are under Reports.

## Adding a page

1. Put the rows or the form in a `StatePanel` (`framed(self, "What it is")` for a whole box). A form gets `form=True`, so it is never read again over what somebody typed and cannot be saved before it was read.
2. Read with `panel.read(self, work, done, again)`. End `done` with `panel.show_rows(rows, "Why it is empty, and what fills it.", ("Button", action))`.
3. Save from a dialog with `ask_and_save`, so a refused save comes back with what was typed.
4. Commands to hardware: a timeout is "not known", never "failed".
5. Repeat with `PageTimer`, not `QTimer`, so it rests while the server is away.
6. Buttons that need a permission: `view_only(row, allowed)`.
7. Times and money: `site_when`, `site_clock`, `site_day`, `money_label`.
8. Say results with `say`, `warn` or `problem`; ask with `confirm`. A new pop-up fails `test_desktop_guards.py`.
9. Add every sentence to `app/desktop/i18n_sw.py`.
10. Add the page to `LISTS` or `BOXES` in `tests/test_desktop_page_states.py`, and a row to the table above.
