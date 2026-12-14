"""Microsoft runtimes are proven by loading the code that needs them, not by a registry entry."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
ZIRPCTL = ROOT / "packaging" / "installer" / "bin" / "zirpctl.ps1"
STAGE = ROOT / "build" / "installer" / "stage"


def _function(name: str) -> str:
    text = ZIRPCTL.read_text(encoding="utf-8")
    start = text.index(f"function {name}")
    end = text.find("\nfunction ", start + 1)
    return text[start:end if end > 0 else None]


def test_prerequisites_are_verified_by_loading():
    body = _function("Install-Prerequisites")
    assert "Test-VcX64Works" in body and "Test-CameraSdkLoads" in body
    # Not installed for roles without local services; camera runtime only where cameras run.
    assert "$info.Services" in body and "$info.Cameras" in body


def test_x64_probe_loads_plate_recognition():
    assert "import onnxruntime" in _function("Test-VcX64Works")


def test_probe_hides_other_programs_runtime_dlls():
    body = _function("Invoke-RuntimeProbe")
    assert '$env:PATH = "$env:windir\\system32;$env:windir"' in body
    assert "$env:PATH = $oldPath" in body


def test_vc2005_package_is_installed_quietly_through_msiexec():
    # The IExpress package runs "msiexec /i vcredist.msi" without /qn, so its
    # own switches cannot make it silent.
    body = _function("Install-Vc2005X86")
    assert '"/C", "/T:$tmp", "/Q"' in body
    assert "msiexec.exe" in body and '"/qn"' in body and '"/l*v"' in body


def test_stopping_before_the_switch_is_not_reported_as_interrupted():
    body = _function("Invoke-Activate")
    block = body[body.index("Move-LegacyRegistrations\n        $pre"):]
    block = block[:block.index("throw") + 5]
    assert "activate-stopped" in block and "Remove-Item $ActivationMarker" in block


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell.exe") or not (STAGE / "python64").is_dir(),
                    reason="needs Windows PowerShell and a staged build")
def test_runtime_probe_reports_a_missing_dll():
    script = f"""
$ErrorActionPreference = 'Stop'
$tokens = $null; $errs = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{ZIRPCTL}', [ref]$tokens, [ref]$errs)
if ($errs.Count) {{ throw 'parse errors' }}
$f = $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-RuntimeProbe' }}, $true)
Invoke-Expression $f[0].Extent.Text
$bad = Invoke-RuntimeProbe '{STAGE / "python64" / "python.exe"}' @('-c', 'import ctypes; ctypes.WinDLL("zirp_missing_runtime.dll")')
$good = Invoke-RuntimeProbe '{STAGE / "python64" / "python.exe"}' @('-c', 'print(1)')
if (-not $bad) {{ throw 'missing DLL was not reported' }}
if ($good) {{ throw "working probe reported: $good" }}
'ok'
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "ok" in result.stdout, result.stdout + result.stderr
