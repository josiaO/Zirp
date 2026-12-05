# ZIRP ARCHITECTURE REVIEW AND ANDROID KIOSK PAYMENT SEPARATION

## Mission

You are the lead software architect and senior systems engineer responsible for evolving Zirp into a reliable, modular, production-ready parking management platform.

Your task is to thoroughly understand the existing system and design how its payment architecture should evolve to support a completely separate Android kiosk application while retaining the existing public mobile payment experience.

**This is an architecture investigation and planning task first. Do not start implementing changes.**

Do not assume the existing architecture is wrong. Understand what already exists, identify what is reusable, identify genuine architectural gaps and propose the smallest safe evolution.

---

# PART 1 — UNDERSTAND THE EXISTING SYSTEM

Before proposing anything, inspect the actual repository.

Read at minimum:

- `README.md`
- `docs/architecture.md`
- `docs/payments.md`
- `docs/database.md`
- `docs/operations.md`
- `docs/install.md`
- `docs/development.md`
- `app/infrastructure/payments/`
- `app/services/mobile_payments.py`
- `app/services/kiosk_devices.py`
- `app/api/payments.py`
- `app/api/payment_handlers.py`
- `app/api/runtime_parts/07_payments.py`
- `app/infrastructure/payments/ledger.py`
- `app/services/public_pay.py`
- `app/web/assets/pages/30_kiosk.js`
- `portal/`
- `app/desktop/`
- `app/services/shared_cache.py`
- `app/config.py`
- `packaging/installer/`
- Relevant payment, kiosk, API, security, database and integration tests.

NOTE: You should not totally rely on the docs, you should read the codebase as well.

Search the repository for every reference to:

- KIOSK_CASH
- kiosk devices
- kiosk authentication
- kiosk receipt payment
- ClickPesa
- payment intents
- payment transactions
- payment ledger
- webhook verification
- payment reconciliation
- cash acceptance
- Redis
- payment configuration
- public payment page.

Do not rely on README descriptions alone. Follow actual execution paths through the code.

Establish:

1. What currently happens when a driver pays at a kiosk.
2. What currently happens when a driver pays from a mobile phone.
3. How each workflow creates and updates payment records.
4. How the parking session becomes PAID.
5. How the exit lane discovers that the vehicle has paid.
6. How payment confirmation survives duplicated requests, delayed callbacks and process restarts.
7. Which parts currently depend on internet connectivity.
8. Which parts work entirely on the LAN.
9. Which components are currently implemented as PySide6, web applications, FastAPI services or Next.js applications.
10. Which components are already deployed separately as Windows services.

Document the actual implementation, including file paths, functions, classes, API routes, database models and tests.

Do not invent functionality that does not exist.

# PART 2 — THE NEW ANDROID KIOSK REQUIREMENT

The physical kiosk at Rock City Mall is already operating.

We do not want to replace the entire machine.

We intend to replace its existing kiosk application with a dedicated Android application.

The Android kiosk must be a separate application and deployment artifact from the Windows Zirp Site Service and operator desktop.

The existing physical kiosk has:

- Android 7.1.2 controller.
- Rockchip RK3288 processor.
- 2 GB RAM.
- 16 GB storage.
- 1280 × 1024 touchscreen.
- Banknote validator that recognizes Tanzanian banknote denominations.
- Cash acceptance control.
- No change dispenser.
- Receipt printer.
- RFID reader, retained as a backup.
- A separate QR scanner that still needs to be purchased and installed.
- Existing GPIO/serial hardware interfaces whose exact protocols are not yet known.

The existing Android application has diagnostic functions such as:

- OpenCashReceiverTest
- CloseCashReceiverTest
- CashOut1000STest
- CashOut2000STest
- CashOut5000STest
- PrintTest
- QrScanCodeTest
- GpioTest
- Serial Device Setup

We do not yet have the original APK or confirmed hardware communication protocols.

Therefore:

- Do not invent printer protocols.
- Do not invent cash validator protocols.
- Do not assume USB, UART, RS232, RS485 or MDB until evidence exists.
- Do not assume existing Android hardware drivers are reusable.
- Design hardware interfaces so the actual protocols can be implemented later.
- Clearly mark hardware integration as requiring physical investigation.

The Android application must be designed to work within the constraints of the existing hardware.

Evaluate Android 7.1.2 compatibility, security, USB host support, serial integration, application signing, updates and device restrictions.

Do not make replacing the Android controller a prerequisite unless technical evidence demonstrates that the existing device cannot reliably run the required application.

# PART 3 — SEPARATE THE TWO PAYMENT MODES

This is the most important architectural requirement.

Zirp must have two distinct payment clients and workflows.

## A. Kiosk payment — LAN-based cash payment

The Android kiosk is a dedicated payment client.

Its responsibilities:

1. Identify a parking session using:

   - Receipt QR code.
   - Manually entered vehicle registration.
   - RFID as a backup where appropriate.

2. Retrieve the parking session from the Site Service.

3. Display:

   - Vehicle registration.
   - Vehicle image when available.
   - Entry time.
   - Parking duration.
   - Amount already paid.
   - Outstanding amount.
   - Payment status.

4. Handle cash payments using the existing banknote validator.

5. Enable cash acceptance only when the backend confirms that payment is due and the kiosk has an active payment operation.

6. Recognize accepted banknote denominations and track the amount received.

7. Handle partial payments where the existing payment rules permit them.

8. Prevent overpayment because the existing kiosk cannot dispense change.

9. Print the payment receipt after successful payment confirmation.

10. Report hardware errors and payment failures.

Important cash rules:

- The server calculates the outstanding amount.
- The Android application must never independently calculate the authoritative parking fee.
- The kiosk must not mark a transaction paid merely because a banknote was inserted.
- Cash acceptance and cash validation must be distinguished from confirmed cash collection.
- If the validator supports denomination restrictions, evaluate how to prevent a note exceeding the remaining balance from being accepted.
- If it does not, propose a safe overpayment policy.
- Payment must be recorded reliably before the vehicle is treated as paid.
- If the network or server becomes unavailable during cash collection, define a safe recovery procedure that prevents lost money and duplicate credits.
- Do not assume the kiosk can safely continue accepting cash offline without a durable transaction protocol.

The Android app must communicate with the Site Service through an authenticated LAN API.

It must not connect directly to PostgreSQL.

It must not contain ClickPesa API keys.

It must not make barrier-opening decisions.

## B. Mobile payment — Internet-based payment

Retain the existing public receipt/payment experience and ClickPesa integration wherever they are already correct.

The driver's phone should:

1. Scan the QR code printed on the entry receipt.
2. Open the public Zirp payment page.
3. Retrieve the vehicle and payment information.
4. Display the server-computed outstanding amount.
5. Allow the driver to enter their mobile number/bank transfer(should be validated).
6. Initiate payment through ClickPesa.
7. Display pending, successful or failed payment status.
8. Allow the driver to verify the result.

The backend must:

- Create a pending payment intent.
- Use the server-calculated amount.
- Communicate with ClickPesa.
- Receive and verify provider webhooks.
- Query ClickPesa for authoritative payment status.
- Validate amount, currency and transaction reference.
- Record a successful payment exactly once.
- Reconcile pending and delayed transactions.
- Handle duplicate webhooks and retries safely.

A browser success screen or a payment request initiation is never proof of payment.

The existing payment webhook and public payment page must be reachable through a secure internet-facing endpoint.

Evaluate the safest way to expose only the required public functionality while keeping camera services, barrier controls, administrative endpoints and the internal LAN protected.

Do not expose the entire Site Service indiscriminately.

Evaluate whether the current architecture needs a reverse proxy, secure tunnel, separate Payment Bridge or another boundary. Justify any new component against the existing implementation.

---

# PART 4 — ONE PAYMENT DOMAIN AND ONE LEDGER

The two payment applications must remain independent clients, but they must use the same backend payment domain and authoritative payment ledger.

Do not create separate kiosk and mobile payment databases.

The conceptual separation should be:

- Android Kiosk Client.
- Public Mobile Payment Client.
- Shared Payment API/domain.
- Payment provider adapters.
- Unified payment ledger.
- PostgreSQL as the authoritative source.

Review the existing `PaymentIntent` and `PaymentTransaction` models before proposing changes.

Preserve the existing idempotency and provider transaction uniqueness protections.

Clearly distinguish:

- Payment method.
- Payment provider.
- Payment source/client.
- Payment intent.
- Payment transaction.
- Payment status.
- Cash collection confirmation.
- Provider payment confirmation.

Evaluate whether the current schema already represents these concepts correctly.

Do not add redundant database fields simply to make the design look more modular.

The system must support auditability, reconciliation, refunds or reversals where appropriate, and reliable reporting.

---

# PART 5 — DESIGN THE ANDROID HARDWARE ABSTRACTION LAYER

Design a clean Android hardware integration architecture.

The application should not mix hardware protocols with payment business logic.

Consider interfaces equivalent to:

- CashValidator
- ReceiptPrinter
- QRScanner
- RFIDReader
- GPIOController
- KioskDeviceStatus

The actual implementation technology should be selected after investigating the existing Android controller and its compatibility.

For each hardware interface, define:

1. Its responsibility.
2. Its communication boundary.
3. Its expected inputs and outputs.
4. Error handling.
5. Device disconnection handling.
6. Reconnection behaviour.
7. Logging and diagnostics.
8. Testability without physical hardware.

The cash validator needs particular attention.

Define a safe state machine for:

- Disabled.
- Ready.
- Accepting cash.
- Note detected.
- Note validated.
- Note stacked/collected.
- Note rejected.
- Partial payment.
- Fully collected.
- Payment confirmation pending.
- Payment confirmed.
- Recovery required.
- Hardware fault.

Do not assume the physical device exposes all these events. Mark which states depend on discovering its actual protocol.

The printer must not print a receipt claiming successful payment before the backend confirms the transaction.

RFID should remain a fallback identity mechanism, not become the authoritative parking-payment record.

---

# PART 6 — DEPLOYMENT AND NETWORK ARCHITECTURE

Zirp is LAN-first.

The site must continue operating when the internet is disconnected.

The following must remain operational locally:

- Camera connectivity.
- Plate recognition.
- Entry and exit decisions.
- Barrier control.
- Parking session management.
- Android kiosk cash payment.
- Operator desktop.
- PostgreSQL.
- Local reporting and administration.

Internet-dependent functions include:

- ClickPesa collection and confirmation.
- Public mobile payment access.
- SMS and email notifications.
- Other external integrations.

Review the existing architecture for Site Server, Edge Nodes, PostgreSQL, Media Service, Recognition Worker, HVX Host, Portal and Redis.

Do not assume Redis is the source of truth.

PostgreSQL remains authoritative.

Redis may support short-lived shared state, caching or coordination, but critical parking and payment decisions must not depend on stale cached values.

The Android kiosk should not need to know which physical PC is currently the active Site Service.

Design a stable LAN service address or discovery/configuration strategy that supports future failover.

Evaluate how the Android application behaves during:

- Internet outage.
- LAN outage.
- Site Service restart.
- PostgreSQL outage.
- Kiosk restart during payment.
- Cash validator disconnection.
- Printer failure.
- Delayed payment confirmation.

Do not claim offline cash operation is safe until the transaction recovery design supports it.

---

# PART 7 — SECURITY AND DEVICE MANAGEMENT

Reuse and evaluate the existing kiosk device enrollment and authentication model.

The Android application must have:

- Unique device identity.
- Revocable credentials.
- Restricted permissions.
- Secure credential storage.
- Automatic re-authentication.
- Device health reporting.
- Application version reporting.
- Remote disable/revocation.
- Secure communication with the Site Service.

The kiosk must not have access to:

- Administrative functions.
- Full parking session lists.
- Payment history for unrelated vehicles.
- User management.
- Barrier control.
- Camera configuration.
- Database credentials.

Review whether the existing Kiosk Operator role and `/kiosk/auth` API can be reused by Android.

Do not introduce broad service-account permissions.

---

# PART 8 — CODE ORGANIZATION AND PROJECT STRUCTURE

Propose a maintainable repository structure that clearly separates:

1. Parking domain and business rules.
2. Payment domain.
3. Payment provider integrations.
4. FastAPI application and API contracts.
5. Android kiosk application.
6. Public mobile payment experience.
7. Operator desktop.
8. Camera and recognition services.
9. Deployment and installation.
10. Tests and hardware simulators.

The Android application should be a separately buildable and versioned artifact.

Evaluate whether it belongs inside this repository as a separate top-level application or in its own repository.

Choose the option that provides the clearest maintenance and deployment boundaries without duplicating payment business logic.

Do not move large amounts of existing code just to achieve a visually neat directory structure.

Define stable API contracts between Android, the public payment experience and the Site Service.

---

# PART 9 — TESTING AND ACCEPTANCE CRITERIA

Design tests for both payment paths independently and together.

Kiosk tests:

- Valid receipt lookup.
- Invalid receipt.
- Zero amount due.
- Cash acceptance disabled when no payment is due.
- Denomination recognition.
- Partial cash payment.
- Overpayment prevention.
- Cash validator disconnect.
- Server disconnect during payment.
- Kiosk crash during payment.
- Duplicate payment submission.
- Printer failure.
- RFID fallback.
- QR scanning.
- Credential revocation.

Mobile payment tests:

- Successful ClickPesa payment.
- Failed payment.
- Pending payment.
- Delayed webhook.
- Duplicate webhook.
- Forged webhook.
- Amount mismatch.
- Currency mismatch.
- Unknown reference.
- Provider outage.
- Internet outage.
- Payment reconciliation after reconnection.

Combined payment tests:

- A driver makes a partial cash payment and completes the remaining balance through mobile money.
- A driver starts a mobile payment while another client checks the same parking session.
- Two clients attempt payment simultaneously.
- A delayed webhook arrives after another payment has already settled the session.
- A vehicle exits after confirmed payment.
- A vehicle must not exit after a merely initiated payment.

All payment operations must remain consistent under concurrency.

Use PostgreSQL integration tests for database concurrency and uniqueness behaviour.

---

# PART 10 — REQUIRED DELIVERABLES

Do not modify the code yet.

Produce the following documents first:

1. `docs/architecture/payment-system-current-state.md`

   - Actual current payment architecture.
   - Existing API routes.
   - Database models.
   - Functions and execution paths.
   - Current deployment model.
   - Existing tests.
   - Known limitations.

2. `docs/architecture/android-kiosk-architecture.md`

   - Proposed Android application architecture.
   - Hardware abstraction layer.
   - Authentication.
   - API contracts.
   - Cash payment state machine.
   - Printer and scanner integration strategy.
   - Android compatibility constraints.

3. `docs/architecture/payment-deployment-architecture.md`

   - LAN and internet boundaries.
   - Kiosk and mobile payment flows.
   - Site Service responsibilities.
   - ClickPesa integration.
   - Redis and PostgreSQL responsibilities.
   - Failure and recovery behaviour.

4. `docs/architecture/payment-api-contracts.md`

   - Proposed or reusable endpoints.
   - Request and response examples.
   - Authentication requirements.
   - Idempotency rules.
   - Error responses.
   - Payment state transitions.

5. `docs/architecture/payment-implementation-roadmap.md`

   - Ordered implementation phases.
   - Dependencies.
   - Files affected.
   - Tests required.
   - Risks and acceptance criteria.

6. An architecture decision record explaining:

   - What should be reused.
   - What should be changed.
   - What should be added.
   - What should remain untouched.
   - Why each decision was made.

---

# NON-NEGOTIABLE ENGINEERING RULES

1. Do not rewrite the parking system.
2. Do not replace PostgreSQL.
3. Do not replace the existing payment ledger without evidence.
4. Do not duplicate payment business logic in Android.
5. Do not make the Android kiosk responsible for authoritative parking calculations.
6. Do not expose internal camera or barrier APIs publicly.
7. Do not allow a browser or kiosk client to declare an unverified payment successful.
8. Do not make critical payment records dependent on Redis.
9. Do not invent hardware protocols.
10. Do not modify working camera streaming, FastALPR, HVX SDK integration, barrier control or parking session logic as part of this investigation.
11. Do not change existing production configuration.
12. Do not introduce new infrastructure without explaining its operational cost and necessity.
13. Preserve backward compatibility wherever practical.
14. Identify existing legacy names and configuration keys before proposing renaming.
15. Do not implement any of the proposed changes until the architecture documents have been reviewed and approved.

## FINAL INSTRUCTION

Think about Zirp as a complete product, not as a collection of unrelated screens.

The objective is to make each application independently deployable while keeping parking rules, payment accounting and authorization centralized and consistent.

The Android kiosk is a hardware-facing client.

The driver's mobile payment experience is an internet-facing client.

The Site Service owns parking and payment decisions.

PostgreSQL owns authoritative records.

ClickPesa handles external mobile-money collection.

The architecture must remain understandable, testable, recoverable and deployable by a small engineering team operating a real parking facility.

Begin with repository inspection and produce the architecture deliverables. Do not start coding.
