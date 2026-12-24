# Plan: real modules instead of `runtime_parts`

Status: a plan, not started. December 2026.

## Why

`app/api/runtime.py` runs 14 numbered files (about 8,500 lines) in one shared
namespace. It works, but:

- a part cannot be imported or tested on its own;
- the linter has to ignore undefined names there (`F821`), so a misspelled name
  fails when the line runs, not in CI;
- nothing shows which part uses which: everything can use everything;
- the build needs its own loader for compiled parts (`app/core/parts.py`).

## What was measured

- The parts define about 370 names and no name twice.
- They need each other in circles. `01_bootstrap` uses `05_background_tasks`,
  which uses `01_bootstrap` again; the four `02_camera_*` files and `04_media`
  use one another. Turning files into modules as they are would give circular
  imports.
- Two parts change shared variables with `global`: `_manual_alpr_pending`
  (`02_camera_connections`), and `_board_cameras` with `_board_cameras_at`
  (`05_recognition_ingest`).
- Tests reach 65 different names through `app.api_main`, 157 times. After a
  move, replacing `app.api_main.X` no longer changes what the moved code calls,
  and such a test would pass without checking anything. That is the main risk.
- One part is done already: `07_payments.py` only re-exports
  `app/api/payment_handlers.py`. It looks shared helpers up on the runtime when
  called, so replaced names still work. The steps below follow it.

## Steps

One part per commit. The app works after every one, so the work can stop at any
point.

| Step | Move | Why in this order |
|---|---|---|
| 0 | A test that records every route (path, method, permission, order) and every name `app.api_main` offers | A move that loses a route or a permission check fails at once |
| 1 | Helpers used everywhere (`short_session`, audit, node scope, settings access) out of `01_bootstrap` into `app/api/shared.py` | Breaks most of the circles |
| 2 | `08_admin`, then `05_lane_runtime` and `05_scope` | They need little from the others |
| 3 | `06_parking`, split into tariffs, sessions, gates, settings and simulation | Largest number of routes with `01_bootstrap`, few outside names |
| 4 | The route halves of `02_camera_registry`, `02_camera_routes` and `03_recognition`; their logic to `app/services` | Leaves the camera helpers without routes |
| 5 | `04_media`, `02_camera_connections`, `02_camera_recognition` | They use one another: moved together, circles removed first |
| 6 | `05_recognition_ingest` and `05_background_tasks` | **The lane's path: last, alone, and tried on a real gate** |
| 7 | What is left of `01_bootstrap` becomes `app/api/lifespan.py` and small route files; `runtime.py` and the linter exceptions go | Nothing uses the shared namespace any more |

## Rules for every step

1. Move only; change no behaviour in the same commit.
2. `app.api_main.<name>` keeps working until the last step.
3. Tests that replace a moved name are changed in the same commit to replace it
   where it is now used. Prove one of them can still fail.
4. Variables changed with `global` move together with every function that
   changes them.
5. Remove the part's `F821` exception as soon as it is a module.
6. Run the whole suite, and `tests/test_compiled_release.py` for the installer.
7. Ship steps 5 and 6 in a release of their own, with a car in and out at a real
   gate before other sites get it.

The desktop (`app/desktop/main`, `setup_parts`) and some services use the same
loader. They are not part of this plan; `app/core/parts.py` stays until they
move too.
