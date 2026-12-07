"""Network adapter discovery and port checks for the deployment wizard.

Read-only: nothing here changes an adapter, an address, a gateway, DNS or a
firewall rule. It lists what Windows reports, says which adapter suits the
site LAN and why, and tests the ports Zirp computers use between each other.
No site address is built in; every address is discovered or typed in.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
from dataclasses import dataclass, field
from typing import Callable

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"

_VIRTUAL = re.compile(
    r"hyper-v|vethernet|virtualbox|vmware|wsl|loopback|bluetooth|tap-|tap adapter|wireguard|tailscale|zerotier|vpn|"
    r"teredo|isatap|npcap|wan miniport",
    re.IGNORECASE,
)

# One PowerShell call, JSON out. Get-NetIPConfiguration -All includes
# disconnected adapters; Get-NetIPInterface gives the DHCP flag.
_PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$rows = foreach ($c in Get-NetIPConfiguration -All) {
  $ip = $c.IPv4Address | Select-Object -First 1
  $ipi = Get-NetIPInterface -InterfaceIndex $c.InterfaceIndex -AddressFamily IPv4
  $gw = $c.IPv4DefaultGateway | Select-Object -First 1
  [pscustomobject]@{
    name = [string]$c.InterfaceAlias
    description = [string]$c.InterfaceDescription
    status = [string]$c.NetAdapter.Status
    ipv4 = [string]$ip.IPAddress
    prefix = [int]$ip.PrefixLength
    gateway = [string]$gw.NextHop
    dhcp = [string]$ipi.Dhcp
  }
}
@($rows) | ConvertTo-Json -Compress
"""


@dataclass
class Adapter:
    name: str
    description: str = ""
    status: str = ""
    ipv4: str = ""
    prefix: int = 0
    gateway: str = ""
    dhcp: bool | None = None
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def suitable(self) -> bool:
        return not self.issues

    @property
    def subnet(self) -> str:
        if not self.ipv4 or not self.prefix:
            return ""
        try:
            return str(ipaddress.ip_interface(f"{self.ipv4}/{self.prefix}").network)
        except ValueError:
            return ""

    def summary(self) -> str:
        parts = [self.name]
        if self.ipv4:
            parts.append(f"{self.ipv4}/{self.prefix}" if self.prefix else self.ipv4)
        parts.append(self.status or "status unknown")
        if self.gateway:
            parts.append(f"gateway {self.gateway}")
        if self.dhcp is True:
            parts.append("DHCP")
        elif self.dhcp is False:
            parts.append("static")
        return " - ".join(parts)


def _run_powershell(script: str) -> str:  # pragma: no cover - Windows only
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=30, check=False,
    )
    return completed.stdout


def parse_adapters(raw: str) -> list[Adapter]:
    text = str(raw or "").strip()
    if not text:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    adapters = []
    for row in data or []:
        dhcp = str(row.get("dhcp") or "").strip().lower()
        adapters.append(Adapter(
            name=str(row.get("name") or "").strip() or "(unnamed adapter)",
            description=str(row.get("description") or "").strip(),
            status=str(row.get("status") or "").strip(),
            ipv4=str(row.get("ipv4") or "").strip(),
            prefix=int(row.get("prefix") or 0),
            gateway=str(row.get("gateway") or "").strip(),
            dhcp=True if dhcp == "enabled" else False if dhcp == "disabled" else None,
        ))
    return adapters


def assess(adapter: Adapter) -> Adapter:
    """Fill ``issues`` (unsuitable) and ``warnings`` (usable, with a caveat)."""
    adapter.issues, adapter.warnings = [], []
    address = None
    if adapter.ipv4:
        try:
            address = ipaddress.ip_address(adapter.ipv4)
        except ValueError:
            adapter.issues.append(f"invalid IPv4 address {adapter.ipv4}")
    if address is None and not adapter.issues:
        adapter.issues.append("no IPv4 address")
    elif address is not None:
        if address.is_loopback:
            adapter.issues.append("loopback adapter: only reachable from this computer")
        elif address.is_link_local:
            adapter.issues.append("self-assigned 169.254.x.x address: no DHCP answer and no static address")
    if adapter.status and adapter.status.lower() not in {"up"}:
        adapter.issues.append(f"adapter is {adapter.status.lower()}")
    if _VIRTUAL.search(f"{adapter.name} {adapter.description}"):
        adapter.warnings.append("virtual, VPN or Bluetooth adapter: usually not the site LAN")
    if adapter.dhcp is True and not adapter.issues:
        adapter.warnings.append(
            "address assigned by DHCP. Other computers find the Site Server by this address: create a DHCP "
            "reservation for it on the router, or set a static address in Windows, before going live."
        )
    if address is not None and not address.is_private and not address.is_loopback and not address.is_link_local:
        adapter.warnings.append("public IP address: Zirp must stay on the private site LAN")
    return adapter


def list_adapters(*, runner: Callable[[str], str] | None = None, fallback_addresses: Callable[[], list[str]] | None = None) -> list[Adapter]:
    """Adapters with their assessment; falls back to bare addresses off Windows."""
    adapters: list[Adapter] = []
    try:
        adapters = parse_adapters((runner or _run_powershell)(_PS_SCRIPT))
    except (OSError, ValueError, subprocess.SubprocessError):
        adapters = []
    if not adapters:
        from app.install_checks import local_ipv4_addresses

        for address in (fallback_addresses or local_ipv4_addresses)():
            adapters.append(Adapter(name="(adapter details unavailable)", ipv4=address))
    return [assess(a) for a in adapters]


def preferred_adapter(adapters: list[Adapter], saved_address: str = "") -> Adapter | None:
    """The saved choice if still present, else the first suitable one with a gateway."""
    for adapter in adapters:
        if saved_address and adapter.ipv4 == saved_address:
            return adapter
    suitable = [a for a in adapters if a.suitable]
    suitable.sort(key=lambda a: (bool(a.warnings and _VIRTUAL.search(f"{a.name} {a.description}")), not a.gateway))
    return suitable[0] if suitable else None


# ------------------------------------------------------------------ ports

@dataclass(frozen=True)
class PortRule:
    port: int
    protocol: str
    purpose: str
    direction: str  # "inbound" on this role, "outbound" to the Site Server


def required_ports(role: str, *, cameras: bool = False, api_port: int = 8760, pg_port: int = 5432) -> list[PortRule]:
    role = str(role or "").upper()
    if role == "SITE_SERVER":
        rules = [
            PortRule(api_port, "TCP", "Zirp API for workstations, kiosks and Edge Nodes", "inbound"),
            PortRule(pg_port, "TCP", "PostgreSQL for Edge Nodes (site subnet only)", "inbound"),
            PortRule(3000, "TCP", "web portal for browsers on the LAN", "inbound"),
        ]
        if cameras:
            rules += [
                PortRule(8889, "TCP", "live video (WebRTC) to workstations", "inbound"),
                PortRule(8189, "UDP/TCP", "live video (WebRTC media)", "inbound"),
            ]
        return rules
    if role == "EDGE_NODE":
        return [
            PortRule(api_port, "TCP", "Zirp API on the Site Server", "outbound"),
            PortRule(pg_port, "TCP", "PostgreSQL on the Site Server", "outbound"),
            PortRule(api_port, "TCP", "this node's own API for the Site Server", "inbound"),
            PortRule(8889, "TCP", "live video (WebRTC) to workstations", "inbound"),
            PortRule(8189, "UDP/TCP", "live video (WebRTC media)", "inbound"),
        ]
    return [PortRule(api_port, "TCP", "Zirp API on the Site Server", "outbound")]


def check_tcp(host: str, port: int, *, timeout: float = 3.0, connect=None) -> dict:
    """Can this computer open a TCP connection to host:port?"""
    from app.postgres_assistant import tcp_failure_kind

    name = f"TCP {host}:{int(port)}"
    try:
        with (connect or socket.create_connection)((host, int(port)), timeout=timeout):
            return {"name": name, "status": PASS, "detail": "reachable"}
    except OSError as exc:
        kind = tcp_failure_kind(exc)
        detail = {
            "REFUSED": "the computer answered but nothing listens on this port (service stopped or bound to another address)",
            "TIMEOUT": "no answer: firewall, wrong address, or the computer is off",
            "NAME": "the name could not be resolved; use the IP address",
        }.get(kind, str(exc)[:160])
        return {"name": name, "status": FAIL, "detail": detail, "kind": kind}


def check_site_server_reachability(host: str, *, api_port: int = 8760, pg_port: int = 5432, connect=None) -> list[dict]:
    """From an Edge Node, workstation or kiosk: the Site Server ports it needs."""
    rows = [dict(check_tcp(host, api_port, connect=connect), purpose="Zirp API")]
    if pg_port:
        rows.append(dict(check_tcp(host, pg_port, connect=connect), purpose="PostgreSQL"))
    return rows
