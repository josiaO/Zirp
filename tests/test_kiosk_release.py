"""The kiosk app's release key and release check: no password on a command line or in a file.

The real scripts of android-kiosk/tools, with a throwaway key in a temporary folder.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "android-kiosk" / "tools"
PASSWORD = "made-up $pw \\ 123"
windows = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
java = os.environ.get("JAVA_HOME")
keytool = Path(java, "bin", "keytool.exe") if java else shutil.which("keytool")
needs_java = pytest.mark.skipif(not keytool or not Path(keytool).is_file(), reason="no JDK here")


def powershell(*arguments, password=PASSWORD):
    env = {**os.environ, "ZIRP_KIOSK_KEY_PASSWORD": password}
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", *arguments],
                          capture_output=True, text=True, timeout=90, check=False, env=env)


def make_key(folder, password=PASSWORD):
    """Run as documented, from a copy: the script writes beside its own folder."""
    shutil.copytree(TOOLS, folder / "tools", dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    return powershell("-File", str(folder / "tools" / "make-release-key.ps1"), "-KeyStore", str(folder / "k.jks"),
                      password=password)


@windows
@needs_java
def test_the_key_is_made_once_and_its_password_is_written_nowhere(tmp_path):
    done = make_key(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    store = tmp_path / "k.jks"
    text = (tmp_path / "keystore.properties").read_bytes()
    assert text == f"storeFile={store.as_posix()}\r\nkeyAlias=zirp-kiosk\r\n".encode()
    assert PASSWORD not in done.stdout + done.stderr
    # The password given is the one that opens it.
    listed = subprocess.run([str(keytool), "-list", "-keystore", str(store), "-storepass:env", "PW"],
                            capture_output=True, text=True, timeout=60, check=False, env={**os.environ, "PW": PASSWORD})
    assert listed.returncode == 0 and "zirp-kiosk" in listed.stdout

    before = store.read_bytes()
    again = make_key(tmp_path)
    assert again.returncode != 0 and "refusing to overwrite" in " ".join(again.stderr.split())
    store.rename(tmp_path / "moved.jks")
    again = make_key(tmp_path)      # the key was moved: still not a reason for a second one
    assert again.returncode != 0 and "Only one key" in " ".join(again.stderr.split())
    assert (tmp_path / "moved.jks").read_bytes() == before and not store.exists()


@windows
@needs_java
def test_a_short_password_makes_nothing(tmp_path):
    done = make_key(tmp_path, "short")
    assert done.returncode != 0 and "too short" in done.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["tools"]


@windows
@pytest.mark.parametrize("change, says", [
    ("", "fine"),
    ("$f.Signed = $false", "not signed"),
    ("$f.Debuggable = $true", "debug build"),
    ("$f.Subject = 'C=US, O=Android, CN=Android Debug'", "debug key"),
    ("$f.Package = 'com.example.other'", "not the kiosk app"),
])
def test_only_a_signed_release_build_is_handed_out(tmp_path, change, says):
    script = tmp_path / "t.ps1"
    script.write_text(f"""
. '{TOOLS / "release-key.ps1"}'
$f = @{{ Package = 'com.zirp.kiosk'; Signed = $true; Debuggable = $false; Subject = 'CN=Zirp Kiosk, O=Zirp' }}
{change}
try {{ Assert-ReleaseApk $f; "fine" }} catch {{ $_.Exception.Message }}
""", encoding="utf-8-sig")
    assert says in powershell("-File", str(script)).stdout


def test_no_script_puts_the_password_on_a_command_line_or_in_a_file():
    for name in ("make-release-key.ps1", "make-release-key.sh", "build-release.ps1", "release-key.ps1"):
        text = (TOOLS / name).read_text(encoding="utf-8")
        assert "-storepass " not in text and "-keypass" not in text and "storePassword=" not in text, name
