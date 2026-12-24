# Installing a cash kiosk

How to put the Zirp Kiosk app on an Android kiosk board, connect it to the
Zirp PC over the network, lock it, and take a first test payment. Everything
is done on screens: nothing has to be typed in a command window. The kiosk asks
to join, and you approve it on the Zirp PC.

The kiosk only ever talks to the Zirp Site Service on the PC (`/kiosk/v1`).
It never connects to the database or to ClickPesa, and holds no keys for them.

## What you need

- The kiosk board or tablet (Android 7.1 or later). A note reader, receipt
  printer and QR scanner are optional: setup lets you choose what this kiosk
  has (a camera can scan tickets).
- The kiosk and the Zirp PC on the **same site network**: cable, switch or
  Wi-Fi. No internet is needed.
- A USB stick with the app file, `Zirp-Kiosk-<version>.apk`, from the Zirp
  release page. (`app-debug.apk` is a developers' test build. Do not use it on
  a site: Android never lets it update to the real app.)
- On the Zirp PC: the same Zirp version as the kiosk app or newer, and the
  desktop app signed in as someone allowed to manage users (Admin).
- To lock the kiosk (step 6): a USB cable from the kiosk to a Windows PC.

## 1. On the Zirp PC: show the setup code

1. Open the desktop app → **Users & Roles**. Under **Kiosk devices** press
   **Show setup code…**. Leave it open, or press **Save as a picture…** and
   take a photo of it with your phone.
2. Only if the kiosk is on **another network** than the PC (its address starts
   differently, for example `10.20.30.x` while the PC is `10.20.10.x`): on the
   Site Server, press **Allow another network…** next to it, type the kiosk's
   address and press **Allow**. Windows asks for an administrator. Only private
   networks are accepted, and the choice survives Zirp updates.

To check the network from the kiosk's side, open `http://<PC address>:8760/health`
in a browser there: it must answer. (Not from another network when the secure
kiosk port is on: then only that port is open.)

## 2. On the kiosk: install the app from the USB stick

1. Plug the USB stick into the kiosk and open Android's file manager
   (*Files*, *Explorer* or *File Manager*).
2. Tap `Zirp-Kiosk-<version>.apk`. When Android asks, allow the file manager to
   install apps ("unknown sources"), go back, and tap the file again.
3. Press **Install**, then **Open**. On a new kiosk, setup opens by itself.
   Later, open it by **long-pressing the top bar**; it asks for the setup PIN.

**To update** a kiosk, first *Leave kiosk lock until restart* in setup if it is
locked, then install the newer file the same way. Settings, pairing and the
cash journal stay. If Android says *App not installed* or *signatures do not
match*, the kiosk has the old test build: see
[Kiosks that still have the test build](#kiosks-that-still-have-the-test-build).

## 3. Connect the kiosk (pairing)

1. In **1. Connect to the Zirp PC** press **Scan the code on the Zirp PC** and
   hold the code, or the phone photo of it, in front of the kiosk:
   - a kiosk with a camera shows the picture: allow the camera once;
   - a scanner that types reads it straight into the address field;
   - for the payment kiosk's own USB scanner, first press **Use this kiosk's
     hardware** further down in setup, then scan.

   Without a camera or scanner, type the PC's address instead; the code window
   on the PC shows it. The port is added for you.
2. Type a name such as `Exit kiosk` and press **Connect**. (With a name already
   there, the kiosk connects as soon as it has read the code.)
3. The kiosk shows a large **4-digit number** and waits. On the Zirp PC it
   appears under *Kiosks waiting for approval* within a few seconds. Check that
   the number is the same on both screens, select it and press **Approve**.
4. The kiosk says *Connected as "Exit kiosk"*. Its key is now saved on the
   kiosk (encrypted); nobody had to see or type it.

The connection is encrypted. The code holds the PC's address and the
fingerprint of its certificate, so the kiosk refuses any other computer. It is
not a password.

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
| To a file | — (for testing: nothing is printed) |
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
kiosk as `Android/data/com.zirp.kiosk/files/hardware-check.txt`; copy it to a
USB stick with the file manager.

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
locked (step 6) grants them itself; otherwise setup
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
| *Cannot reach the Zirp PC* during Connect | Check the kiosk's network, the address, that the Site Service runs, and *Allow another network* (step 1.2) |
| The kiosk never appears under *waiting for approval* | Same as above: its request is not arriving. Open `http://<PC address>:8760/health` from the kiosk's network |
| *Too many kiosks are waiting* | Approve or reject the waiting ones on the PC |
| *This code is from a newer Zirp* | Update the kiosk app |
| Setup shows *Not encrypted* | The kiosk was connected before encryption was on, or the site switched it off. Update Zirp on the PC, then scan the setup code and approve the kiosk again; **Revoke** its old entry |
| *not on its secure kiosk port* | On the Site Server: Kiosk devices → *Allow another network…* → *Open the secure kiosk port* |
| *The encrypted connection for kiosks is not working on the Zirp PC* | Another program uses port 8761, or the certificate is damaged. The Site Service log says which (*KIOSK TLS*) |
| *The PC … is not the one this code came from* | The certificate changed, or it is another computer. Show the setup code again and scan it |
| The kiosk cannot connect after the secure kiosk port was switched on | On the Site Server: Kiosk devices → *Allow another network…* → *Open the secure kiosk port*, then scan the code again |
| Main screen says *Not configured* | Long-press the top bar and Connect |
| Notes are rejected or the reader is not found | Validator port and key; *Hardware check* in setup shows what answers |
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

## 6. Lock the kiosk

A locked kiosk shows only Zirp Kiosk: no Home button, no other apps, and it
starts by itself after a power cut. While a kiosk is **not** locked, a yellow
line at the bottom of its screen and a box at the top of setup say so. It works,
but never leave it alone in public like that.

Do this once per kiosk, best before anything else is added to the board:

1. On a Windows PC with Zirp, open **Start menu → Zirp → Lock a payment kiosk**.
   (For a laptop without Zirp, copy `Zirp-KioskLock.cmd` and
   `Zirp-KioskLock.ps1` from `C:\Program Files\Zirp\bin` and double-click the
   first.)
2. Follow it. The first time it needs Google's free *Platform-Tools* and opens
   their page for you. It then says how to switch on USB debugging on the kiosk,
   checks that the kiosk is ready, asks once, and locks it.
3. Let it switch USB debugging off again at the end.

It changes nothing on a kiosk that is not ready, and says why:

| It says | What to do |
| --- | --- |
| *has not allowed this computer yet* | Press OK on the kiosk's own question, start again |
| *account(s) on it* | Android Settings → Accounts: remove them, also Google |
| *a test build of the app* | See the next section |
| *already managed by another app* | Only a factory reset of the board frees it |

**Without a USB cable for now:** in setup switch on **Home button comes back to
the kiosk** and choose *Zirp Kiosk*, *Always*. It keeps honest drivers in the
app and starts it after a power cut, but it is not a lock.

**For maintenance:** setup → *Leave kiosk lock until restart*. **For good**
(before uninstalling, or another job for the board): setup → *Remove the kiosk
lock for good…*.

### Kiosks that still have the test build

Kiosks installed before with `app-debug.apk` must change once to the released
app. Android removes the app's data with it, so do it when no driver is paying
and nothing is waiting under *Kiosk exceptions*:

1. Write down the choices in setup (ports, channels, printer).
2. A kiosk that is locked: the test build has no button to remove the lock if
   it is older than this guide. Install the newest test build over it first, or
   reset the board to factory settings.
3. Uninstall *Zirp Kiosk*, install the released file, and connect it again
   (steps 2 to 4). On the Zirp PC, **Revoke** the kiosk's old entry.
