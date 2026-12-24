"""zirpctl service-accounts: services without administrator rights, only when somebody asks for it.

The PowerShell functions run for real with sc.exe, icacls.exe and the account
commands replaced; no service, group or folder of this computer is touched.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from app.desktop import launch
from tests.test_zirpctl_service_handling import ZIRPCTL, _function, _text

SHELL = shutil.which("powershell.exe")
windows = pytest.mark.skipif(not SHELL, reason="needs Windows PowerShell")
AS_BEFORE = ("D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
             "(A;;CCLCSWRPWPLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)")
NAMES = ["Test-RestrictedServices", "Get-ServiceSid", "Get-TechnicianSid", "Get-ServiceSddl", "Set-ServiceIdentity",
         "Get-ServiceFolders", "Grant-ServiceFolders", "Revoke-ServiceFolders", "Test-ServicesRunning", "Switch-ServiceAccounts",
         "Invoke-ServiceAccounts"]
PRETEND = r"""
$ErrorActionPreference = "Stop"
$SiteService = "SmartParkSiteService"; $MediaService = "SmartParkMediaService"; $WorkerService = "SmartParkRecognitionWorker"
$HvxService = "SmartParkHvxHost"; $PortalService = "SmartParkPortal"; $CacheService = "SmartParkCache"
$AllServices = @($PortalService, $WorkerService, $MediaService, $HvxService, $SiteService, $CacheService)
$ConfigDir = Join-Path $DataDir "config"; $DailyBackupDir = Join-Path $DataDir "backups\daily"; $ServiceLogDir = Join-Path $DataDir "logs\services"
$Warnings = New-Object Collections.Generic.List[string]
$state = @{ Role = "COMBINED"; HvxAsService = "1"; ServiceAccounts = $Mode }
function Get-State { $state }
function Set-State($v) { foreach ($k in $v.Keys) { $state[$k] = $v[$k] }; "state $($v.ServiceAccounts)" | Out-Host }
function Get-RoleInfo($r) { @{ Services = $true } }
function Assert-Admin { }
function sc.exe { "sc $args" | Out-Host; $global:LASTEXITCODE = 0 }
function icacls.exe { "icacls $args" | Out-Host; $global:LASTEXITCODE = 0 }
function Get-LocalGroup { if ($script:made) { @{ SID = @{ Value = "S-1-5-21-1-2-3-1001" } } } }
function New-LocalGroup { $script:made = $true; "group" | Out-Host }
function Stop-ZirpServices([switch]$Hold) { "stop" | Out-Host }
function Start-ZirpServices { "start" | Out-Host }
function Install-RoleServices($r, $h) { "install $($state.ServiceAccounts)" | Out-Host; foreach ($n in $AllServices) { Set-ServiceIdentity $n } }
function Protect-SiteSecrets($r) { if (Test-RestrictedServices) { Grant-ServiceFolders } }
function Test-Health($r) { -not ($Broken -and $state.ServiceAccounts -eq "restricted") }
function Get-SiteServiceError { "access denied" }
function Get-ZirpServiceState($n) { @{ Exists = $true; State = "RUNNING" } }
function Add-History($e, $d) { "history $e" | Out-Host }
"""


def run(tmp_path, script, *, mode="", broken=False):
    data = tmp_path / "site"
    for folder in ("secrets", "config", "logs", "backups/daily", "kiosk-tls"):
        (data / folder).mkdir(parents=True, exist_ok=True)
    (data / "deployment.json").write_text("{}")
    file = tmp_path / "try.ps1"
    group = '$TechnicianGroup = "Zirp technicians"\n'
    head = f"$DataDir = '{data}'; $Mode = '{mode}'; $Broken = ${str(broken).lower()}\n"
    file.write_text(head + PRETEND + group + "\n".join(_function(n) for n in NAMES) + "\n" + script, encoding="ascii")
    done = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)], capture_output=True, text=True, timeout=60)
    return done.stdout + done.stderr


def test_nothing_changes_until_somebody_asks():
    assert 'ServiceAccounts = "" }' in _function("Get-State")
    assert "Set-ServiceIdentity $Name" in _function("Register-ZirpService")
    assert "ObjectName LocalSystem" in _function("Register-ZirpService")
    assert "if ($lock -and (Test-RestrictedServices)) { Grant-ServiceFolders }" in _function("Protect-SiteSecrets")
    assert '"service-accounts" { Invoke-ServiceAccounts }' in _text()


@windows
def test_as_installed_the_rights_are_the_same_as_before(tmp_path):
    out = run(tmp_path, "Set-ServiceIdentity $SiteService")
    assert out.split() == f"sc sdset SmartParkSiteService {AS_BEFORE}".split()


@windows
def test_a_service_sid_is_the_one_windows_makes(tmp_path):
    out = run(tmp_path, "Get-ServiceSid $SiteService; Get-ServiceSid TrustedInstaller").split()
    assert out[1] == "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"          # the well-known one
    said = subprocess.run(["sc.exe", "showsid", "SmartParkSiteService"], capture_output=True, text=True, timeout=20).stdout
    assert out[0] in said


@windows
def test_restricted(tmp_path):
    out = run(tmp_path, "$Action = 'restricted'; Invoke-ServiceAccounts").splitlines()
    assert out.index("stop") < out.index("state restricted") < out.index("group") < out.index("install restricted") < out.index("start")
    rights = {line.split()[2]: line.split()[3] for line in out if line.startswith("sc sdset")}
    assert len(rights) == 6
    for name, sddl in rights.items():
        assert f"sc config {name} obj= NT SERVICE\\{name}" in out
        assert "(A;;CCLCSWLOCRRC;;;IU)" in sddl                                             # may look, not start or stop
        assert "(A;;CCLCSWRPWPLOCRRC;;;S-1-5-21-1-2-3-1001)" in sddl
        assert ("S-1-5-80-" in sddl) == (name == "SmartParkHvxHost")                        # the watchdog restarts only that one
    writes = [line for line in out if line.startswith("icacls") and "secrets" in line]
    assert sum(":(OI)(CI)M" in line for line in writes) == 1 and len(writes) == 3
    assert not any("S-1-5-32-545" in line or "S-1-1-0" in line for line in out)             # nothing for Users or Everyone
    assert "history service-accounts" in out


@windows
def test_it_goes_back_when_zirp_does_not_run(tmp_path):
    out = run(tmp_path, "$Action = 'restricted'; try { Invoke-ServiceAccounts } catch { \"failed: $_\" }", broken=True)
    assert out.index("install restricted") < out.index("install standard")
    assert "failed: Service accounts are standard, as before" in " ".join(out.split())
    assert "history service-accounts-failed" in out and "/remove:g" in out


@windows
def test_and_back_to_standard(tmp_path):
    out = run(tmp_path, "$Action = 'standard'; Invoke-ServiceAccounts", mode="restricted")
    assert "/remove:g" in out and "/grant:r" not in out and "sc config" not in out and AS_BEFORE in out


@windows
def test_windows_accepts_the_rights(tmp_path):
    out = run(tmp_path, "foreach ($n in $AllServices) { foreach ($r in $true, $false) { $s = Get-ServiceSddl $n $r 'S-1-5-21-1-2-3-1001'; "
                        "[void](New-Object Security.AccessControl.RawSecurityDescriptor $s); 'ok' } }")
    assert out.split() == ["ok"] * 12


@windows
def test_the_control_tool_parses():
    script = f"$e = $null; [void][Management.Automation.Language.Parser]::ParseFile('{ZIRPCTL}', [ref]$null, [ref]$e); $e.Count"
    done = subprocess.run([SHELL, "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "0", done.stdout


def test_a_password_never_reaches_the_control_tools_log():
    body = _function("Invoke-LaneLogin {")
    assert body.index("Stop-Transcript") < body.index("Invoke-LaneLoginTool $py $what")
    assert "Password" not in _function("Invoke-LaneLoginTool")


def test_someone_who_may_not_start_services_can_open_the_desktop(monkeypatch):
    monkeypatch.setattr(launch, "_windows_service_state", lambda name: "RUNNING")
    monkeypatch.setattr(launch, "_start_windows_service", lambda name: False)              # access denied
    monkeypatch.setattr(launch, "wait_for_api", lambda **_k: None)
    monkeypatch.setattr(launch, "pipeline_needs", lambda _url: {})
    launch._ensure_windows_services(launch.install_root(), "http://127.0.0.1:1")
    monkeypatch.setattr(launch, "_windows_service_state", lambda name: "STOPPED")
    with pytest.raises(RuntimeError, match="Zirp technicians"):
        launch._ensure_windows_services(launch.install_root(), "http://127.0.0.1:1")

