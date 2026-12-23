"""zirpctl stops and replaces Windows services without racing Windows.

An upgrade failed with nssm's "Error creating service!": every service was
sent ``sc stop`` at once, Windows refused to stop the Site Service while its
dependents still ran, the script killed it after 45 s, Windows restarted it 5 s
later (failure action), and the script deleted and re-created the still-running
service 0.5 s apart - "marked for deletion". The restarted Site Service also
crashed loading a half-switched release. The failure message then quoted
camera WARNING lines as the reason.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ZIRPCTL = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "bin" / "zirpctl.ps1"


def _text() -> str:
    return ZIRPCTL.read_text(encoding="ascii")


def _function(name: str) -> str:
    text = _text()
    start = text.index(f"function {name}")
    following = text.find("\nfunction ", start + 1)
    return text[start: following if following != -1 else len(text)]


def test_services_are_stopped_one_at_a_time_dependents_first():
    stop_all = _function("Stop-ZirpServices")
    assert "foreach ($name in $StopOrder) { Stop-ZirpService $name }" in stop_all
    assert "sc.exe stop" not in stop_all                 # no fire-and-forget stops
    order = re.search(r"\$StopOrder = @\(([^)]*)\)", _text()).group(1)
    names = [n.strip() for n in order.split(",")]
    # Everything that depends on the Site Service stops before it.
    for dependent in ("$PortalService", "$WorkerService", "$MediaService"):
        assert names.index(dependent) < names.index("$SiteService")


def test_a_forced_stop_cannot_be_undone_by_windows_restart():
    body = _function("Stop-ZirpService")
    assert "$ServiceStopSeconds" in body
    disable = body.index("start= disabled")
    kill = body.index("Stop-ZirpProcessTree")
    assert disable < kill                                # disabled before the kill


def test_upgrade_and_rollback_hold_the_services_while_files_switch():
    activate, rollback = _function("Invoke-Activate"), _function("Invoke-Rollback")
    assert activate.count("Stop-ZirpServices -Hold") == 3
    assert "Stop-ZirpServices -Hold" in rollback
    assert activate.index("Stop-ZirpServices -Hold") < activate.index("Set-ActiveVersion $Version")


def test_a_service_is_recreated_only_after_windows_removed_it():
    body = _function("Remove-ZirpService")
    assert body.index("sc.exe delete") < body.index("(Get-ZirpServiceState $Name).Exists", body.index("sc.exe delete"))
    assert "marked for deletion" in body and "Repair" in body
    assert "Get-Service" not in body                     # no handle kept open by this process


def test_nssm_errors_keep_their_text():
    body = _function("Invoke-Nssm")
    assert '$ErrorActionPreference = "Continue"' in body
    assert "failed (exit $code): $text" in body


def test_failure_message_names_the_site_service_only_when_it_is_the_reason():
    activate = _function("Invoke-Activate")
    assert 'if ($err -like "*did not become healthy*")' in activate


def _powershell() -> str:
    shell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell not available")
    return shell


def _run_functions(names: list[str], script: str) -> str:
    loader = (
        "$src = Get-Content -Raw -LiteralPath '{path}'; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$null, [ref]$null); "
        "foreach ($n in @({names})) {{ "
        "$f = $ast.FindAll({{ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $n }}, $true)[0]; "
        ". ([scriptblock]::Create($f.Extent.Text)) }}; "
    ).format(path=ZIRPCTL, names=", ".join(f"'{n}'" for n in names))
    result = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", loader + script],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_service_state_reports_a_missing_service():
    out = _run_functions(["Get-ZirpServiceState"],
                         "$ErrorActionPreference='Stop'; $s = Get-ZirpServiceState 'ZirpTestNoSuchService'; "
                         "\"$($s.Exists)|$($s.ProcessId)\"")
    assert out == "False|0"


def test_site_service_error_ignores_camera_warnings(tmp_path):
    log = tmp_path / "SmartParkSiteService.log"
    log.write_text(
        "2026-01-01 10:00:00,000 WARNING camera=3 media reconnect=1 error=video supplied no fresh JPEG\n"
        "2026-01-01 10:00:01,000 INFO 1 lane ready\n",
        encoding="utf-8",
    )
    script = (f"$ServiceLogDir = '{tmp_path}'; $SiteService = 'SmartParkSiteService'; "
              "\"[\" + (Get-SiteServiceError) + \"]\"")
    assert _run_functions(["Get-SiteServiceError"], script) == "[]"
    with log.open("a", encoding="utf-8") as handle:
        handle.write("ModuleNotFoundError: No module named 'example'\n")
    assert "ModuleNotFoundError" in _run_functions(["Get-SiteServiceError"], script)
