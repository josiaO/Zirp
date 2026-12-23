# Installing a cash kiosk

How to put the Zirp Kiosk app on an Android kiosk board, connect it to the
Zirp PC over the network, and take a first test payment. No code or QR has to
be copied: the kiosk asks to join, and you approve it on the Zirp PC.

The kiosk only ever talks to the Zirp Site Service on the PC (`/kiosk/v1`).
It never connects to the database or to ClickPesa, and holds no keys for them.

## What you need

- The kiosk board or tablet (Android 7.1 or later). A note reader, receipt
  printer and QR scanner are optional: setup lets you choose what this kiosk
  has (a camera can scan tickets).
- The kiosk and the Zirp PC on the **same network**: cable, switch or Wi-Fi,
  distance does not matter. The kiosk must be able to reach the PC's address.
- The app file `app-debug.apk` (or a signed release APK) on a USB stick or
  on a laptop with `adb`.
- On the Zirp PC: Zirp **1.0.0-rc19 or later** (rc18 pairs kiosks but has no help calls; older versions cannot pair
  kiosks; the kiosk then says so), and the desktop app signed in as someone
  allowed to manage users (Admin).

## 1. On the Zirp PC: check it can be reached

1. Open the desktop app → **Users**. Under **Kiosk devices** a line says
   *type this PC's address (…)*. Write that address down, for example
   `192.168.1.10`.
2. The Zirp Site Service must be running (the desktop app works).
3. The firewall rule **Zirp Site API** (made by the installer) lets in devices
   on the same subnet as the PC. If the kiosk is on a **different subnet**
   (its address starts differently, for example `192.168.10.x` while the PC is
   `192.168.1.x`), allow it once, in PowerShell as administrator:

   ```powershell
   New-NetFirewallRule -DisplayName "Zirp Site API from kiosks" -Direction Inbound -Protocol TCP -LocalPort 8760 -RemoteAddress 192.168.10.0/24 -Action Allow -Profile Any
   ```

   (Use the kiosk's own subnet.) Test from any phone or laptop on the
   kiosk's network: `http://<PC address>:8760/health` must open.

## 2. On the kiosk: install the app

Either way works:

- **With a USB stick:** copy the APK, open it in the board's file manager,
  allow "install from unknown sources" when asked, and install.
- **With a laptop and adb** (USB cable to the board's OTG/debug port, or
  `adb connect <board address>:5555`):

  ```sh
  adb install -r app-debug.apk
  ```

  If it says the signatures do not match (an older build signed differently),
  remove the old one first: `adb uninstall com.zirp.kiosk`.

Open **Zirp Kiosk**. On a new install, setup opens by itself.
Later, open it by **long-pressing the top bar**; it asks for the setup PIN.

## 3. Connect the kiosk (pairing)

1. In **1. Connect to the Zirp PC**, type the PC's address (just
   `192.168.1.10`; the port 8760 is added for you) and a name such as
   `Exit kiosk`. Press **Connect**.
2. The kiosk shows a large **4-digit number** and waits.
3. On the Zirp PC, **Users → Kiosk devices**: the kiosk appears under
   *Kiosks waiting for approval* within a few seconds. Check that the number
   matches the kiosk screen, select it and press **Approve**.
4. The kiosk says *Connected as "Exit kiosk"*. Its key is now saved on the
   kiosk (encrypted); nobody had to see or type it.

If nobody approves within 15 minutes, or you press **Reject**, the kiosk
says so; press **Connect** again. If the kiosk cannot reach the PC, it says
what to check (same network, the address, the service, the firewall).

## 4. Set up the kiosk

Setup has eight sections. Everything is chosen per kiosk, so the same app runs
a full cash kiosk, a fee-check screen without a note reader, or anything in
between, with whatever printer and scanner the site has.

**2. What this kiosk does**

| Choice | Use it for |
| --- | --- |
| Takes cash | A kiosk with a note reader: drivers pay here |
| Checks the fee only | A screen (tablet, wall unit) that shows what is owed; drivers pay elsewhere. Type *where drivers pay*, for example `Please pay at the exit booth.` |

You can also change the start screen text, let drivers type their plate or
not, and show or hide the entry photo.

**Hardware in one step.** On the payment kiosk itself, press **Use this
kiosk's hardware**. It sets the note reader (eSSP on its USB cable), the
receipt printer (USB, found by its make, half cut, 58 mm paper) and the QR
scanner (read directly over USB), all with the ports blank so each is found by
itself. Press **Save**, then **Hardware check** to see each one answer.
Android asks once for each device: tick *Use by default* and press **OK**.
The sections below are for other hardware, or to change one setting.

**3. Note reader**

| Choice | Fields |
| --- | --- |
| No note reader | — |
| Simulated | Note buttons appear on screen and nothing is charged for real; for testing |
| ITL eSSP (NV9, NV10, NV11, NV200, BV…) | Port: `usb` for the reader's USB cable (allow the USB permission once) or its `/dev/ttyS…` port. Key: leave `0123456701234567` unless the reader was set otherwise. Channels: which channel is which note, e.g. `1=1000,2=2000,3=5000,4=10000`; check with one test note of each kind before taking real money |

**4. Receipt printer.** Any ESC/POS receipt printer works:

| Choice | Port field |
| --- | --- |
| No printer | — (the receipt is shown on screen) |
| To a file | — (testing; `adb shell run-as com.zirp.kiosk cat files/printed-receipts.txt`) |
| Serial | A `/dev/ttyS…` board port, or `usb:VVVV:PPPP` for a USB-serial cable; set the baud (usually `9600`) |
| USB printer | Blank to find it, or `VVVV:PPPP`. Works with USB printer-class printers, printers with their own USB interface, and printers behind a USB-serial chip (CH34x, CP21xx, PL2303): for those, set the baud too (usually `9600`, some `115200`) |
| Network printer | Its address, e.g. `192.168.1.50` (port 9100 is added) |

**List USB devices** shows every USB device Android sees, with its id and
what it looks like (printer, serial chip, keyboard, HID, vendor-specific). Then choose the
paper (58 mm = 32 characters, 80 mm = 42 or 48), the cutter (full, partial
or none), blank lines before the cut, and your own lines above and below
every receipt (a welcome, a phone number). **Test print** prints a sample
with what is on the form, before you save.

**5. Ticket scanner**

| Choice | Notes |
| --- | --- |
| Keyboard mode | A USB or built-in scanner that types the code (most scanners). Works with or without an Enter after the code |
| USB scanner read directly | The app reads the scanner over USB itself, whatever mode it is in (HID-POS, keyboard, or its own protocol, like the VGuang heads in many kiosks). Port: blank to find it, or `VVVV:PPPP` |
| Serial mode | Port `usb`, `usb:VVVV:PPPP` or a `/dev/tty…` port, and its baud |
| The kiosk's own camera | The start screen shows the camera; the driver holds the ticket's QR up to it. Pick front or back camera |
| No scanner | Drivers type the plate |

A scanner cable with a network-style (RJ45) plug is usually not Ethernet:
many kiosk scanners carry USB or RS-232 on that plug. If it reaches the board
as USB it shows in **List USB devices**; if it is RS-232 it is a board port
(`/dev/ttyS…`, needs a rooted board) in serial mode.

**Hardware check** (under section 5) shows everything at once: USB devices
with their interfaces, input devices, the board's serial ports, root and
kiosk-lock state. Its *Keyboard test* and *Direct test* show what the scanner
sends when you scan, and which choice to make. The report is saved on the
kiosk: `adb pull /sdcard/Android/data/com.zirp.kiosk/files/hardware-check.txt`.

When you do not know where a device is plugged in, let the kiosk find it:

- **Find scanner** listens on every port at once (the board's serial ports,
  each USB serial chip, a USB scanner) and tries the common speeds. Scan a QR
  two or three times. The first port a code comes from is **saved in setup**
  (type, port and speed): go back to the kiosk screen and scan. A scan that
  arrives as noise is the wrong speed; the next one is tried by itself.
- **Find printer** asks every port for a printer status at 9600, 115200,
  19200, 38400, 57600 and 4800 baud, and prints a line on the port that
  answers, and **saves it in setup**. The note reader's port is skipped.

Kiosks often have several identical USB serial cables (scanner, card reader,
barrier). They share one id, so setup names one by the USB socket it is
plugged into: `usb:067b:23a3@1-1.3` (List USB devices shows each device's name
in brackets). Keep each cable in its socket. If setup names only the id and
the board has several, the kiosk listens on all of them, keeps the one the
first scan comes from and saves its socket and speed by itself.

Serial printers and scanners also find their speed by themselves in use: a
printer is asked for its status when it opens, and a scanner moves on to the
next speed after a scan that came as noise.

**6. Voice and sounds**, **7. Help button**: see below.

**8. Language and setup PIN.** Pick the language drivers see first, choose a
**setup PIN** (6–12 digits; the first time it is required) and press
**Save**. If the camera or microphone are needed and not yet allowed, the
kiosk asks now (press **Allow**). The kiosk then restarts into the driver
screen.

**Test connection** (before Save) signs in and reads the kiosk's record from
the PC: a good check after changing anything.

To try everything before the hardware is wired, choose **Simulated** note
reader and **To a file** printer. Switch to the real ones when that works.

## Voice and sounds

**For every kiosk at once, from the PC.** In the desktop app open
**Settings → Kiosks** (needs permission to manage settings):

1. Choose **English voice**, **Kiswahili voice** or **Alert sounds**.
2. Select a line and press **Upload…**, or **Upload a folder…** to add many
   files named as in the table below. MP3, M4A/AAC, OGG, WAV, 3GP and AMR,
   up to 3 MB each. **Play** lets you hear it, **Remove** goes back.
3. Choose the look (Cyber, or Light for a screen in direct sun), the volume,
   the texts and what drivers may do, then **Save kiosk options**. An option
   left on *Each kiosk's own setup* is decided by the kiosk itself.

Kiosks collect changes by themselves within about a minute, only while no
driver is using them, and keep them when the PC is off. The page shows which
kiosks are up to date; kiosk app 0.3.0 or newer is needed.
A recording made on a kiosk itself (below) is used before the one from the PC.

**On one kiosk only**, in its setup:

The kiosk talks drivers through each step in their language ("Please insert
your notes", "Paid. Please take your receipt", the amounts) and plays short
sounds: a tap, a note taken, paid, a problem, help.

- **Your own voice.** In setup, **Record or import voice…** lists every
  sentence in English and Kiswahili. Press **Record**, speak, press
  **Stop**; **Play** to hear it. **Remove my recording** goes back.
  Or put recordings on a USB stick and press **Import from a folder…**:

  ```text
  en/welcome.mp3   en/paid.mp3   …
  sw/welcome.mp3   sw/paid.mp3   …
  sounds/tap.wav   sounds/success.wav   …
  ```

  (mp3, m4a, aac, ogg or wav; the names are shown on that screen.) A
  recording replaces the whole sentence, so record sentences with an amount
  without the amount ("Please insert your notes"), or leave them to the
  device voice, which says the amount.
- **Device voice.** Sentences you do not record are spoken by Android's
  text-to-speech. Setup shows whether a voice is installed for each
  language. Kiswahili is never read with an English voice: if the board has
  no Kiswahili voice, install one (Android settings → Text-to-speech, e.g.
  Google Speech Services → Install voice data → Kiswahili) or record the
  Kiswahili sentences. Install voices while the board has internet; the
  kiosk then speaks offline.
- **Volume and speed** are set in section 6; the volume also sets the
  board's media volume. **Test voice and sounds** plays a sample.

## Help button

With **7. Help button** on, drivers see **Help** at the top of every screen.
They can **Call the attendant**, or **Record a message** (up to 30 seconds).
The kiosk sends the call to the Zirp PC with a photo from its camera (if
allowed in setup), the plate and screen they were on.

On the Zirp PC the desktop app shows an amber bar *Kiosk help: Exit kiosk
needs help* and rings (again every 20 seconds while nobody answers). Click
it to see the photo, play the voice message, and answer **On my way** or
**Resolved**, with an optional short reply. The kiosk shows the reply and
reads it out. Anyone who can see alerts, confirm exits or handle cash
exceptions gets the bar.

The camera and microphone need Android's permission. A kiosk that is
device owner (see *Kiosk lock* below) grants them itself; otherwise setup
asks once.

## App icon

The kiosk shows the **Zirp Kiosk** icon (the Zirp mark over a receipt) in
the launcher. The icon and a logo for stickers and documents are in
`android-kiosk/branding/`; regenerate them with
`python android-kiosk/tools/make_icons.py`.

## 5. First test payment

1. Park a test car through the entry gate (or use a real ticket).
2. At the kiosk scan the ticket's QR, or type the plate and press **Find**.
3. Check the photo and the amount, press **Pay with cash**, and insert notes.
4. When it is paid, the receipt prints. On the Zirp PC the visit shows as
   paid.

## When something goes wrong

| What you see | What to do |
| --- | --- |
| *Cannot reach the Zirp PC* during Connect | Check the kiosk's network, the address, that the Site Service runs, and the firewall (step 1.3) |
| The kiosk never appears under *waiting for approval* | Same as above: its request is not arriving. Open `http://<PC address>:8760/health` from the kiosk's network |
| *Too many kiosks are waiting* | Approve or reject the waiting ones on the PC |
| Main screen says *Not configured* | Long-press the top bar and Connect |
| Notes are rejected or the reader is not found | Validator port and key; see the log with `adb logcat -s ZirpKiosk` |
| *Receipt not printed* | Printer type, port and baud (Test print in setup shows the reason); the driver can ask the attendant to reprint |
| Test print says *no USB printer found* | The printer is off, or not on a USB host port: it must appear in **List USB devices**. If it does, type its `VVVV:PPPP` in the port field |
| Test print says *waiting for permission* | Press OK on Android's dialog (tick *Use by default*) and press Test print again. No dialog: leave the kiosk lock in setup first, then try again |
| Test print says *sent* but nothing comes out | Wrong port or baud. **Hardware check → Find printer** asks every port and prints a line on the right one. A blank USB port now takes only a device that answers like a printer, never the scanner's serial chip |
| Paper sensor says *paper out* or *no reply* with paper in | *No reply* is normal for printers without status replies. Since 0.2.2 noise on the line is no longer read as paper out; if it still says so, check the paper roll sits on the sensor |
| Scanning does nothing, the scanner beeps | The status line at the bottom of the kiosk screen says what the scanner is doing. **Hardware check → Find scanner** and scan two or three times: it saves the port the code came from. With several identical USB serial cables, the port needs its `@socket`; Find scanner adds it |
| A short code scans but a receipt's QR does not | Long codes come from the scanner in several USB reports. Since this version the app joins them; update the kiosk app |
| The kiosk is silent | Voice and sounds on in setup, the volume, and a text-to-speech voice for that language (setup shows it) |
| Help calls do not ring on the PC | Zirp on the PC is older than the kiosk, or the person signed in cannot see alerts |
| Camera scanner or help photo shows nothing | Camera allowed (setup section 7), and the right camera (front/back) in section 5 |
| A kiosk is lost or replaced | Users → Kiosk devices → select it → **Revoke**. It is signed out at once |
| A kiosk is gone for good, or was a test | Users → Kiosk devices → select it → **Delete**. It is signed out and leaves the list. Cash it took stays in the reports. A kiosk with a payment still open cannot be deleted: resolve it under Kiosk exceptions first |

**Kiosk lock** (only on a freshly reset board with no accounts): make the
app device owner once so it pins itself on screen and starts on boot:
`adb shell dpm set-device-owner com.zirp.kiosk/.system.KioskAdminReceiver`.
Setup has *Leave kiosk lock until restart* for maintenance.
