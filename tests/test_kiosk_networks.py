"""Letting payment kiosks in from another network: only private ones, and no port wider than needed.

zirpctl's real functions with the firewall commands replaced: no rule on this PC is touched.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "installer" / "bin" / "zirpctl.ps1"
windows = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
NAMES = "ConvertTo-KioskNetwork,Get-KioskNetworks,Register-KioskNetworkRule,Invoke-KioskNetwork,Write-TextFile,Update-KioskTlsPort"

STAGE = r"""
$ErrorActionPreference = "Stop"
$names = '%s' -split ','
$ast = [Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$null)
$ast.FindAll({ param($a) $a -is [Management.Automation.Language.FunctionDefinitionAst] -and $names -contains $a.Name }, $true) |
    ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
$KioskNetworksFile = '%s'; $KioskRule = "Zirp payment kiosks"; $Network = ""; $TlsPort = -1; $role = "SERVER"
function Assert-Admin { }
function Get-State { @{ Role = $role } }
function Get-RoleInfo($r) { @{ Deployment = $(if ($r -eq "EDGE") { "EDGE_NODE" } else { "SITE_SERVER" }) } }
function Get-ApiPort { 8760 }
function Add-History { }
function Show($t) { [Console]::Out.WriteLine("R " + $t) }
function Remove-NetFirewallRule { param($DisplayName, $ErrorAction) Show "remove $DisplayName" }
function New-NetFirewallRule { param($DisplayName, $Group, $Direction, $Action, $Protocol, $LocalPort, $Profile, $RemoteAddress)
    Show "allow $Direction $Protocol $LocalPort from $($RemoteAddress -join ' ') group $Group" }
function Attempt([scriptblock]$Do) { try { & $Do 6>$null } catch { Show $_.Exception.Message } }
"""


def run(tmp_path, body):
    script = tmp_path / "t.ps1"
    script.write_text(STAGE % (NAMES, SCRIPT, tmp_path / "kiosk-networks.json") + body, encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("R ")]


@windows
def test_only_private_networks_of_a_sensible_size(tmp_path):
    good = {"10.20.30.0/24": "10.20.30.0/24", " 10.20.30.77 ": "10.20.30.0/24", "10.20.30.77/28": "10.20.30.64/28",
            "172.31.4.9/16": "172.31.0.0/16", "10.250.1.2/32": "10.250.1.2/32"}
    bad = {"": "not a network", "kiosk": "not a network", "10.20.30": "not a network", "10.20.300.1": "not a network",
           "10.20.30.0/33": "not a network", "10.0.0.0/8": "too large", "0.0.0.0/0": "too large", "192.0.2.0/24": "not a private",
           "172.32.0.0/16": "not a private", "Any": "not a network", "10.20.30.0/24,0.0.0.0/0": "not a network"}
    rows = run(tmp_path, "".join(f"Attempt {{ Show (ConvertTo-KioskNetwork '{text}') }}\n" for text in [*good, *bad]))
    assert rows[:len(good)] == list(good.values())
    for row, says in zip(rows[len(good):], bad.values(), strict=True):
        assert says in row


@windows
def test_one_rule_that_survives_updates(tmp_path):
    rows = run(tmp_path, r"""
$Action = "add"; $Network = "10.20.30.5"; Attempt { Invoke-KioskNetwork }
Attempt { Invoke-KioskNetwork }                                      # twice is once
$Network = "10.20.40.0/24"; Attempt { Invoke-KioskNetwork }
Show "update"; Attempt { Register-KioskNetworkRule }                 # what every activation does
Show "secure"; $Action = "apply"; $TlsPort = 8761; Attempt { Invoke-KioskNetwork }
Show "remembered"; $TlsPort = -1; $Action = "remove"; $Network = "10.20.30.0/24"; Attempt { Invoke-KioskNetwork }
Show "none"; $TlsPort = 0; $Network = "10.20.40.0/24"; Attempt { Invoke-KioskNetwork }
""")
    remove = "remove Zirp payment kiosks"
    allow = "allow Inbound TCP {} from {} group Zirp"
    assert rows == [
        remove, allow.format(8760, "10.20.30.0/24"),
        remove, allow.format(8760, "10.20.30.0/24"),
        remove, allow.format(8760, "10.20.30.0/24 10.20.40.0/24"),
        "update", remove, allow.format(8760, "10.20.30.0/24 10.20.40.0/24"),
        # The secure port serves kiosks only; the plain one closes for the other networks.
        "secure", remove, allow.format(8761, "LocalSubnet 10.20.30.0/24 10.20.40.0/24"),
        "remembered", remove, allow.format(8761, "LocalSubnet 10.20.40.0/24"),
        "none", remove,
    ]
    assert json.loads((tmp_path / "kiosk-networks.json").read_text(encoding="utf-8")) == {"networks": [], "tls_port": 0}


@windows
def test_a_bad_request_or_file_opens_nothing(tmp_path):
    (tmp_path / "kiosk-networks.json").write_text('{"networks": ["0.0.0.0/0"], "tls_port": 0}', encoding="utf-8")
    rows = run(tmp_path, r"""
Attempt { Register-KioskNetworkRule 3>$null }
$Action = "add"; $Network = "0.0.0.0/0"; Attempt { Invoke-KioskNetwork 3>$null }
$Network = "10.20.30.0/24"; $role = "EDGE"; Attempt { Invoke-KioskNetwork 3>$null }
""")
    assert not any(row.startswith("allow") for row in rows)
    assert "too large" in rows[1] and "Site Server" in rows[2]


@windows
def test_an_activation_takes_the_secure_port_from_the_settings(tmp_path):
    rows = run(tmp_path, r"""
$Warnings = New-Object System.Collections.Generic.List[string]; $Current = "x"
function Invoke-ReleaseTool($v, $a) { @{ Code = $script:code; Output = $script:out } }
$script:code = 0; $script:out = "a line from Python`r`n{""port"": 8761}"
Attempt { Update-KioskTlsPort; Register-KioskNetworkRule }
$script:code = 2; $script:out = "invalid choice: kiosk-tls"          # an older release: keep what was there
Attempt { Update-KioskTlsPort; Register-KioskNetworkRule }
Show "warnings $($Warnings.Count)"
""")
    allow = "allow Inbound TCP 8761 from LocalSubnet group Zirp"
    assert rows == ["remove Zirp payment kiosks", allow, "remove Zirp payment kiosks", allow, "warnings 1"]


def test_every_activation_applies_the_rule_and_the_command_is_listed():
    text = SCRIPT.read_text(encoding="utf-8")
    body = re.search(r"function Register-FirewallRules.*?\n}\n", text, re.S).group()
    assert "Update-KioskTlsPort; Register-KioskNetworkRule" in body
    protect = text.split("function Protect-SiteSecrets", 1)[1].split("\nfunction ", 1)[0]
    assert 'if ($lock -or (Test-Path (Join-Path $DataDir "kiosk-tls")))' in protect      # the private key
    assert '"kiosk-network" { Invoke-KioskNetwork }' in text


def test_the_desktop_checks_before_windows_asks_for_an_administrator():
    from app.desktop.kiosk_setup import kiosk_network

    assert kiosk_network(" 10.20.30.15 ") == "10.20.30.0/24" and kiosk_network("10.20.30.77/28") == "10.20.30.64/28"
    for text, says in {"": "Type the kiosk", "kiosk": "Type the kiosk", "10.0.0.0/8": "too large", "0.0.0.0/0": "too large",
                       "192.0.2.4": "not a private", "172.32.0.0/16": "not a private"}.items():
        with pytest.raises(ValueError, match=says):
            kiosk_network(text)


def test_the_button_runs_zirpctl_only_on_an_installed_site_server(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from app.desktop import elevation, kiosk_setup

    app = QApplication.instance() or QApplication([])
    told = []
    monkeypatch.setattr(kiosk_setup.QMessageBox, "information", lambda _p, _t, text: told.append(text))
    monkeypatch.setenv("SMARTPARK_INSTALLER_ROLE", "SERVER")
    assert elevation.zirpctl_path() is None         # a source copy never touches this PC's firewall
    kiosk_setup.open_kiosk_networks(None)
    assert told == [kiosk_setup.NOT_HERE]

    saved = tmp_path / "install" / "kiosk-networks.json"
    saved.parent.mkdir()
    monkeypatch.setattr("app.config.default_data_dir", lambda: tmp_path)
    calls, answers = [], [0, 1, elevation.ElevationRefused("The administrator-rights prompt was cancelled.")]

    def zirpctl(arguments, pump=None):
        calls.append(arguments)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if answer == 0:
            saved.write_text(json.dumps({"networks": ["10.20.30.0/24"], "tls_port": 8761}), encoding="utf-8")
        return answer

    monkeypatch.setattr(kiosk_setup, "run_zirpctl", zirpctl)
    dialog = kiosk_setup.KioskNetworksDialog(None, 8761)
    assert not dialog.secure_btn.isHidden() and not dialog.remove_btn.isEnabled()
    dialog.typed.setText("8.8.8.8"); dialog.add()
    assert not calls and "not a private" in dialog.status.text()
    dialog.typed.setText("10.20.30.15"); dialog.add()
    assert calls == [["kiosk-network", "add", "10.20.30.0/24", "-TlsPort", "8761"]]
    assert dialog.list.item(0).text() == "10.20.30.0/24" and dialog.secure_btn.isHidden()
    dialog.list.setCurrentRow(0); dialog.remove()
    assert "did not change the firewall" in dialog.status.text() and dialog.list.count() == 1
    dialog.remove()
    assert "Nothing was changed" in dialog.status.text() and dialog.isEnabled()
    dialog.deleteLater(); app.processEvents()
