"""Signing the installer: no password on a command line, nothing left in the certificate store.

The real functions of packaging/installer/signing.ps1, with a certificate made
for the test. It is trusted nowhere, and is in the user's store for a moment.
"""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "signing.ps1"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")

MAKE = r"""
function New-Pfx([string]$Usage, [int]$Days, [string]$Path) {
    $rsa = [Security.Cryptography.RSA]::Create(2048)
    $req = New-Object Security.Cryptography.X509Certificates.CertificateRequest -ArgumentList "CN=Zirp test only", $rsa,
        ([Security.Cryptography.HashAlgorithmName]::SHA256), ([Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $oids = New-Object Security.Cryptography.OidCollection
    [void]$oids.Add((New-Object Security.Cryptography.Oid -ArgumentList $Usage))
    $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension -ArgumentList $oids, $true))
    $now = [DateTimeOffset]::Now
    $cert = $req.CreateSelfSigned($now.AddDays(-30), $now.AddDays($Days))
    [IO.File]::WriteAllBytes($Path, $cert.Export("Pfx", "made-up-pw"))
    return $cert.Thumbprint
}
function Show($t) { [Console]::Out.WriteLine("R " + $t) }
function Attempt([scriptblock]$Do) { try { & $Do; "fine" } catch { $_.Exception.Message } }
$ErrorActionPreference = "Stop"
"""


def run(tmp_path, body):
    script = tmp_path / "t.ps1"
    script.write_text(f". '{SCRIPT}'\n{MAKE}\n$tmp = '{tmp_path}'\n{body}", encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=90, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("R ")]


def test_a_certificate_file_signs_and_leaves_the_store(tmp_path):
    rows = run(tmp_path, r"""
$thumb = New-Pfx "1.3.6.1.5.5.7.3.3" 30 "$tmp\a.pfx"
$s = Open-SigningCertificate "" "$tmp\a.pfx" "made-up-pw"
try {
    Show "in store $(Test-Path "Cert:\CurrentUser\My\$thumb") $($s.Imported)"
    # Found again by the thumbprint as Windows shows it, and then not removed by that second user.
    $again = Open-SigningCertificate ([char]0x200E + ($thumb.ToLower() -replace '(..)', '$1 ')) "" ""
    Close-SigningCertificate $again
    Show "still there $(Test-Path "Cert:\CurrentUser\My\$thumb")"
    Set-Content "$tmp\tool.ps1" "Write-Host hi"
    $sig = Set-AuthenticodeSignature "$tmp\tool.ps1" -Certificate $s.Certificate -HashAlgorithm SHA256
    Show "signed $($sig.SignerCertificate.Thumbprint -eq $thumb)"
    Show (Attempt { Assert-Signed "$tmp\tool.ps1" })      # trusted nowhere
} finally { Close-SigningCertificate $s }
Show "left $(Test-Path "Cert:\CurrentUser\My\$thumb")"
""")
    assert rows[:3] == ["in store True True", "still there True", "signed True"]
    assert "not validly signed" in rows[3] and rows[4] == "left False"


def test_a_certificate_that_cannot_sign_is_refused_at_once(tmp_path):
    rows = run(tmp_path, r"""
$old = New-Pfx "1.3.6.1.5.5.7.3.3" -1 "$tmp\old.pfx"
$web = New-Pfx "1.3.6.1.5.5.7.3.1" 30 "$tmp\web.pfx"
Show (Attempt { Open-SigningCertificate "" "$tmp\old.pfx" "made-up-pw" })
Show (Attempt { Open-SigningCertificate "" "$tmp\web.pfx" "made-up-pw" })
Show (Attempt { Open-SigningCertificate "" "$tmp\web.pfx" "wrong-pw" })
Show (Attempt { Open-SigningCertificate "" "$tmp\none.pfx" "" })
Show (Attempt { Open-SigningCertificate "00112233" "" "" })
Show "none $($null -eq (Open-SigningCertificate '' '' ''))"
Show "left $(Test-Path "Cert:\CurrentUser\My\$old") $(Test-Path "Cert:\CurrentUser\My\$web")"
""")
    assert "expired on" in rows[0] and "not made for code signing" in rows[1]
    assert "could not be opened" in rows[2] and "wrong-pw" not in rows[2]
    assert "not found" in rows[3] and "token" in rows[4]
    assert rows[5:] == ["none True", "left False False"]


def test_the_command_for_inno_setup_survives_windows_powershell(tmp_path):
    """The path of signtool.exe has spaces; what the called program receives is what counts."""
    import sys

    echo = tmp_path / "echo.py"
    echo.write_text("import sys; print('R ' + '|'.join(sys.argv[1:]))", encoding="utf-8")
    rows = run(tmp_path, rf"""
$a = Get-InnoSignArgument "C:\Program Files (x86)\Kits\signtool.exe" "ABCD" "http://time.example"
& "{sys.executable}" "{echo}" "/Q" $a "Zirp.iss"
""")
    assert rows == ["/Q|/Szirpsign=$qC:\\Program Files (x86)\\Kits\\signtool.exe$q sign /fd sha256 /tr http://time.example "
                    "/td sha256 /sha1 ABCD $f|Zirp.iss"]
