# Zirp Android cash kiosk

The Android app for the cash kiosk: it scans a ticket QR (or takes a typed
plate), asks the Zirp Site Service what is due, takes banknotes through the
validator, and prints the receipt the server renders. The server is the only
source of amounts; the app keeps a durable journal of every note so nothing
is lost to a crash, a power cut or a network outage.

Design: [`docs/architecture/android-kiosk-architecture.md`](../docs/architecture/android-kiosk-architecture.md).
API: [`docs/architecture/payment-api-contracts.md`](../docs/architecture/payment-api-contracts.md).

> **Status.** Builds with `./gradlew test :app:assembleDebug`; the JVM tests pass. The
> whole driver path (enrol, look up a plate, pay cash with change,
> server-rendered receipt, spoken prompts, a help call answered from the desk
> with its camera photo) has run on an Android 7.1 emulator against
> `tools/dev_site_service.py`, with simulated hardware. Not yet run on the kiosk
> board or against the real validator, a USB or network printer, or a recorded
> voice: see the end of this file.

## Modules

| Module | Kind | What it holds |
| --- | --- | --- |
| `api` | JVM | `/kiosk/v1` DTOs, the OkHttp client (sign-in, re-sign-in on 401), pinned TLS |
| `hal` | JVM | Hardware interfaces (validator, printer, scanner, RFID) and simulators |
| `flow` | JVM | The cash state machine, note reporting, recovery, the kiosk controller |
| `journal` | Android lib | Room note journal (WAL, `synchronous=FULL`) |
| `hal-vendor` | Android lib | ITL SSP/eSSP validator driver, USB-serial, root serial, USB printer and network transports, ESC/POS printer, serial QR scanner |
| `app` | Android app | Screens, setup (behind a PIN), voice and sounds, help calls, camera scanner, boot start, lock task |
| `contract-tests` | JVM | Decodes the JSON examples in the contract doc |

## Build

You need JDK 17 and the Android SDK (platform 34, build-tools 34.0.0,
platform-tools). The Gradle wrapper is committed.

**Windows** (this repository's dev PC has them in `C:\Users\<you>\AndroidDev`):

```powershell
$env:JAVA_HOME = "$env:USERPROFILE\AndroidDev\jdk17"
Set-Content local.properties "sdk.dir=$($env:USERPROFILE -replace '\\','/')/AndroidDev/sdk"
.\gradlew.bat test :app:assembleDebug
```

**Ubuntu:**

```sh
sudo apt install openjdk-17-jdk unzip
# Android command-line tools: https://developer.android.com/studio#command-line-tools-only
export ANDROID_HOME=$HOME/Android/Sdk
sdkmanager --licenses
sdkmanager "platform-tools" "platforms;android-34" "build-tools;34.0.0"
echo "sdk.dir=$ANDROID_HOME" > local.properties
./gradlew test :app:assembleDebug   # APK: app/build/outputs/apk/debug/app-debug.apk
```

`./gradlew test` runs the JVM tests: the cash flow, the HTTP client and pinned
TLS, eSSP framing and encryption (against a simulated encrypted validator),
and the contract doc examples.

## Try it without the kiosk

`tools/dev_site_service.py` runs the real Site Service from this repository
on a throwaway SQLite database (isolated from any installed Zirp), enrols a
kiosk, parks a test car `T000TEST`, and prints an enrolment code:

```sh
python android-kiosk/tools/dev_site_service.py --port 18760 --tls-port 18761
```

It needs a Python with Zirp's runtime packages (`requirements-runtime.txt`).
Then, on an emulator (it reaches the PC as `10.0.2.2`) or any Android 7.1+
device:

```sh
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

1. Setup opens by itself on a new install (later: long-press the top bar;
   it asks for the setup PIN). Type `10.0.2.2:18760` (the dev server) and a
   name, and press *Connect*: the dev server approves the pairing by itself.
2. Pick *Simulated hardware*, choose a setup PIN, and press *Save*.
3. Type `T000TEST` (or the ticket code `tok-devkiosk0001`): the screen shows the
   entry photo and plate crop the server stored for that visit (the dev server
   draws a synthetic one). Photos are cleared when the kiosk returns to idle.
   Press *Pay with cash*, and use the on-screen note buttons.
   Receipts go to `files/printed-receipts.txt`
   (`adb shell run-as com.zirp.kiosk cat files/printed-receipts.txt`).

## Languages

Driver screens are in English and Kiswahili (`res/values/strings.xml`,
`res/values-sw/strings.xml`; keep the two in step). The button at the top
right switches language at any moment, even mid-payment, without restarting
the screen. Each new driver starts in the kiosk's default: the site's
language from Settings → Site, unless setup picks English or Kiswahili for
this kiosk. Setup itself stays English.

Times come from the server in the site's timezone and are shown as sent, so a
board left on UTC still shows drivers their own clock time.

## Hardware, voice and help

Setup chooses per kiosk what it does (take cash or only check the fee) and
which note reader, printer (serial, USB, network) and scanner (keyboard,
serial, camera) it has: see [`docs/kiosk-install.md`](../docs/kiosk-install.md).
The same page covers recording or importing the voice, alert sounds and the
Help button.

Sounds are generated by `tools/make_sounds.py`; the launcher icon, the header
mark and `branding/` by `tools/make_icons.py` (from `app/assets/zirp-logo.png`).

## Connect a real kiosk

Step by step, for whoever installs it: [`docs/kiosk-install.md`](../docs/kiosk-install.md).

In short: on the PC, desktop app → Users → Kiosk devices → *Show setup code…*;
on the kiosk, setup → *Scan the code on the Zirp PC* (or type its address), a
name, *Connect*; on the PC, desktop app → Users → Kiosk devices → the kiosk is
under *Kiosks waiting for approval* → check the 4-digit number matches →
*Approve*. The kiosk collects its device id and credential by itself
(`/kiosk/v1/pairing`, `app/services/kiosk_pairing.py`). The code
(`setup_code` in `app/services/kiosk_enrolment.py`, read by `SetupCode.kt`)
holds addresses and the certificate pin, no secret.
*Enrol kiosk…* on the PC still gives a device id and credential for the
kiosk's *Advanced* fields, for when pairing is not possible.

### Kiosk TLS

On by default, on port 8761 of the Site Server; 0 in Settings → Integrations
switches it off. The plain port stays for the desktop app and gates. The
self-signed certificate is made once under `%ProgramData%\SmartParkEdge\kiosk-tls`
(or your own pair via `SMARTPARK_KIOSK_TLS_CERT` / `SMARTPARK_KIOSK_TLS_KEY`).
Kiosks trust only that certificate's key (the pin, from the setup code or from
pairing), so keep that folder when the server moves to another PC: with a new
key every kiosk must be connected again. The installer opens the port; after
changing it, use Kiosk devices → *Allow another network…* → *Open the secure
kiosk port*, or `zirpctl kiosk-network apply -TlsPort <port>` as administrator.
Kiosks on other networks reach only this port.

Where it is off, setup shows *Not encrypted* and the app talks only to private
addresses.

## Bring up the kiosk board

Connect the board to the PC with USB (OTG/debug port) or over Ethernet
(`adb connect <board-ip>:5555` once ADB over TCP is on).

```sh
adb devices
adb shell getprop ro.build.version.release      # expect 7.1.x
adb shell ls -l /dev/ttyS* /dev/ttyUSB* 2>/dev/null
adb shell su -c id                               # root? (only board UARTs need it)
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb logcat -s ZirpKiosk                          # the app's log
```

In setup choose *Kiosk board hardware*:

- **Validator port** `usb`: the validator's FTDI USB chip (no root; allow the
  USB permission once). Or `usb:VVVV[:PPPP]` (hex ids, see *List USB devices*),
  or a `/dev/ttyS…` path (needs root).
- **Validator key**: the eSSP fixed key, `0123456701234567` by default (the
  ITL default, which the vendor app uses). The driver does the key exchange
  and encrypts every command. Blank means plain SSP, for units not set to
  encrypted mode.
- **Channels**: which channel is which note. The default
  `1=1000,2=2000,3=5000,4=10000` is a guess: the driver logs the
  `SETUP_REQUEST` (0x05) reply at start-up (`adb logcat -s ZirpKiosk`); set the
  channels from it before taking real money.
- **Printer**: *USB printer* with a blank port finds a printer-class device,
  a printer with its own USB interface, or one behind a USB-serial chip (then
  set its baud); `VVVV:PPPP` picks one. Serial: a `/dev/tty…` path (root) or
  `usb:VVVV[:PPPP]`. *Test print* gives the reason when it fails.
- **QR scanner**: keyboard mode (with or without an Enter suffix), *USB
  scanner read directly* (the app claims the device and decodes keyboard
  reports, HID-POS reports or a vendor byte stream, as the vendor app does with
  its VGuang head), serial mode, or the camera.
- **Hardware check** (setup) lists USB devices with interfaces and endpoints,
  input devices, serial ports and root, and shows raw scanner bytes live. It
  saves `/sdcard/Android/data/com.zirp.kiosk/files/hardware-check.txt`.
  *Find scanner* listens on every port at once; *Find printer* asks every port
  for a printer status (DLE EOT) at the common speeds and prints on the one that
  answers. Both save what they find in setup.
- Identical USB devices are told apart by socket: `usb:VVVV:PPPP@1-1.3`
  (`UsbAccess.location`, from `/sys/bus/usb/devices`). A serial scanner named
  by id alone, with several such devices on the board, listens on all of them
  (`ScannerGroup`) and saves the socket and speed of the first that scans.
- Serial speed is found by itself: printers by a status request when the port
  opens (`EscPosPrinter.findBaud`), scanners by dropping a scan that arrives as
  noise and trying the next speed (`BaudHunt`). A USB serial chip in *USB
  scanner* mode is driven through its serial driver, since it sends nothing raw.

```sh
adb shell dumpsys usb | grep -iE "device|class|vendor|product"   # what the board's USB host sees
adb shell getevent -l                                           # scan a QR: key events = keyboard mode
adb pull /sdcard/Android/data/com.zirp.kiosk/files/hardware-check.txt
```

**Kiosk lock.** `packaging/installer/bin/Zirp-KioskLock.cmd` (Start menu →
Zirp → Lock a payment kiosk) makes the app device owner step by step; the app
then locks itself with lock task and starts on boot. It refuses a debug build,
because a device owner cannot be uninstalled and a debug build cannot update to
the release one. On an emulator, for a debug build:

```sh
adb shell dpm set-device-owner com.zirp.kiosk/.system.KioskAdminReceiver
```

While the app is not device owner it says so on the start screen and in setup
(`KioskLock.kt`). Setup has *Leave kiosk lock until restart* for bench work and
*Remove the kiosk lock for good…*.

## Release signing

Create the one release key once, back it up offline, and never lose it (a
kiosk only accepts updates signed with the same key):

```powershell
powershell -ExecutionPolicy Bypass -File tools\make-release-key.ps1 -KeyStore C:\keys\zirp-kiosk.jks
```

(`sh tools/make-release-key.sh ~/keys/zirp-kiosk.jks` on Ubuntu.) The script
asks for a password and writes the git-ignored `keystore.properties`, which
says where the key is. The password is in no file: keep it in a password
manager, and a copy of the key and the password offline in two places.

For every release, raise `versionCode` and `versionName` in
`app/build.gradle.kts`, set `JAVA_HOME` to the JDK 17 folder, and run:

```powershell
powershell -ExecutionPolicy Bypass -File tools\build-release.ps1
```

It runs the tests, builds, and refuses anything unsigned, signed with a debug
key or built for debugging. The result is `release/Zirp-Kiosk-<version>.apk`
with its `.sha256`: the files to put on the release page. It prints the key's
fingerprint, which must be the same every time. Without the key,
`gradlew :app:assembleRelease` stops and says so.

## What only the bench can confirm

The validator protocol is implemented from the vendor library in the existing
app and tested against a simulated validator, not yet against the real unit.
On the bench, confirm: the key exchange succeeds (log line "eSSP key exchange
done"), the channel map, that a note goes escrow → credit, and the printer
path and baud.

Also confirm on the board: a USB or network printer prints the sample from
**Test print** and cuts where expected; the camera scanner reads a printed
ticket QR in the kiosk's light; the board has a Kiswahili text-to-speech voice
(setup shows it) or the Kiswahili prompts are recorded; the speaker volume
is loud enough at the exit lane; and a help call rings on the Zirp PC.
