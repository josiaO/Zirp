# Zirp documentation

Start with the question you have:

| I want to... | Read |
|---|---|
| Install Zirp, update it, or roll back | [install.md](install.md) |
| Validate a new installer on a clean Windows PC before release | [installation/clean-machine-validation.md](installation/clean-machine-validation.md) |
| Connect a camera, fix a black picture, calibrate where cars are read | [cameras.md](cameras.md) |
| Wire barriers and ground loops, open a barrier by hand, set up owner alerts | [gates-and-loops.md](gates-and-loops.md) |
| Look up how QY / HVX cameras and their SDK behave | [camera-sdk-facts.md](camera-sdk-facts.md) |
| Look up the loop board UDP protocol | [loop-boards.md](loop-boards.md) |
| Take cash, mobile money (ClickPesa) or kiosk payments | [payments.md](payments.md) |
| Set up private cars, company fleets or visitor passes | [vehicle-groups.md](vehicle-groups.md) |
| Let VIP, VVIP and season drivers apply and pay online | [subscriptions.md](subscriptions.md) |
| See what the desktop app covers versus the web console and portal | [desktop-admin-parity.md](desktop-admin-parity.md) |
| See which states each desktop page shows, or add a page | [desktop-screen-states.md](desktop-screen-states.md) |
| Set up PostgreSQL, back up and restore | [database.md](database.md) |
| Check services, read logs, recover from a failure | [operations.md](operations.md) |
| Understand how the system is built | [architecture.md](architecture.md) |
| Work on the code, run tests, build and release the installer | [development.md](development.md) |

Reports:

- [audit-2026-11.md](audit-2026-11.md): the November 2026 production audit:
  what we tested, what we fixed, and what still needs on-site hardware checks.
- [installation/installation-baseline.md](installation/installation-baseline.md):
  the guided-installation work: baseline, defects, what changed per phase,
  test results and what still needs a real Windows machine.

Component READMEs:

- [tools/hvx_sdk_host](../tools/hvx_sdk_host/README.md): the 32-bit camera SDK host
- [portal](../portal/README.md): the Next.js back office and pay page
