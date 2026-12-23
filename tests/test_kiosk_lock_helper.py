"""The kiosk lock helper: it stops, in plain words, before changing a kiosk that is not ready.

The real script with a stand-in for adb that answers from a file and writes down what it was asked.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "bin" / "Zirp-KioskLock.ps1"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")

FAKE = r"""
$here = Split-Path $MyInvocation.MyCommand.Path
$line = $args -join ' '
[IO.File]::AppendAllText("$here\asked.txt", "$line`n")
$answers = Get-Content "$here\answers.json" -Raw | ConvertFrom-Json
foreach ($p in $answers.PSObject.Properties) { if ($line -like "*$($p.Name)*") { $p.Value; break } }
"""
READY = {
    "devices -l": "List of devices attached\nKIOSK1    device product:board model:Kiosk_Board device:x",
    "pm path": "package:/data/app/com.zirp.kiosk-1/base.apk",
    "dumpsys device_policy": "Current Device Policy Manager state:\n",
    "dumpsys package": "    flags=[ HAS_CODE ALLOW_CLEAR_USER_DATA ]",
    "dumpsys account": "  Accounts: 0\n",
    "set-device-owner": "Success: Device owner set to package ComponentInfo{com.zirp.kiosk/com.zirp.kiosk.system.KioskAdminReceiver}",
    "dumpsys activity": "  mLockTaskModeState=LOCKED mLockTaskPackages (userId:packages)=",
}


def run(tmp_path, changes=None):
    (tmp_path / "answers.json").write_text(json.dumps({**READY, **(changes or {})}), encoding="utf-8")
    (tmp_path / "adb.ps1").write_text(FAKE, encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                           "-Adb", str(tmp_path / "adb.ps1"), "-Yes"], capture_output=True, text=True, timeout=60, check=False)
    asked = (tmp_path / "asked.txt").read_text(encoding="utf-8").splitlines()
    return done.returncode, " ".join(done.stdout.split()), asked


def test_a_ready_kiosk_is_locked_and_debugging_switched_off(tmp_path):
    code, said, asked = run(tmp_path)
    assert code == 0 and "The kiosk is locked." in said, said
    assert "-s KIOSK1 shell dpm set-device-owner com.zirp.kiosk/.system.KioskAdminReceiver" in asked
    assert "-s KIOSK1 shell settings put global adb_enabled 0" in asked


def test_a_kiosk_that_is_managed_already_is_only_started(tmp_path):
    owner = "  Device Owner: \n    admin=ComponentInfo{com.zirp.kiosk/com.zirp.kiosk.system.KioskAdminReceiver}\n"
    code, said, asked = run(tmp_path, {"dumpsys device_policy": owner})
    assert code == 0 and "already manages" in said
    assert not any("set-device-owner" in line for line in asked)


@pytest.mark.parametrize("changes, says", [
    ({"devices -l": "List of devices attached\n"}, "No kiosk found"),
    ({"devices -l": "KIOSK1    unauthorized usb:1"}, "has not allowed this computer"),
    ({"devices -l": "KIOSK1    device model:A\nPHONE    device model:B"}, "2 Android devices"),
    ({"pm path": ""}, "app is not on this device"),
    ({"dumpsys device_policy": "Device Owner: \n admin=ComponentInfo{com.example.mdm/x}"}, "managed by another app (com.example.mdm)"),
    ({"dumpsys package": "    flags=[ DEBUGGABLE HAS_CODE ]"}, "test build of the app"),
    ({"dumpsys account": "  Accounts: 2\n"}, "2 account(s)"),
])
def test_a_kiosk_that_is_not_ready_is_left_alone(tmp_path, changes, says):
    code, said, asked = run(tmp_path, changes)
    assert code == 1 and says in said and "Nothing was changed" in said, said
    assert not any(word in line for line in asked for word in ("set-device-owner", "am start", "settings put", "keyevent"))


@pytest.mark.parametrize("answer, says", [
    ("java.lang.IllegalStateException: Not allowed to set the device owner because there are already some accounts on the device", "Remove every account"),
    ("java.lang.IllegalStateException: Not allowed to set the device owner because there are already several users on the device", "more than one user"),
    ("Error: made up", "Android refused: Error: made up"),
])
def test_androids_refusal_is_explained(tmp_path, answer, says):
    code, said, asked = run(tmp_path, {"set-device-owner": answer})
    assert code == 1 and says in said, said
    assert not any("settings put" in line for line in asked)


def test_the_payment_screen_is_never_the_home_app_itself():
    """Android opens the Home app a second time: two payment screens would share one note reader."""
    import xml.etree.ElementTree as ET

    root = Path(__file__).resolve().parents[1] / "android-kiosk" / "app" / "src" / "main" / "AndroidManifest.xml"
    name = "{http://schemas.android.com/apk/res/android}"
    app = ET.parse(root).getroot().find("application")
    assert app.findall("activity-alias") == []
    home = [a for a in app.findall("activity") if any(c.get(name + "name").endswith(".HOME") for c in a.iter("category"))]
    assert [a.get(name + "name") for a in home] == [".ui.HomeScreen"]
    assert home[0].get(name + "enabled") == "false"      # only when an attendant asks for it
