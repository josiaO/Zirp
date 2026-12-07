"""Local checks shown by the deployment wizard before setup.

Each check reports what it actually measured. Something that cannot be
verified at this point is reported as NOT_CHECKED with the step that verifies
it, never as PASS.
"""

from __future__ import annotations

import ipaddress
import shutil
import socket
import struct
from pathlib import Path
from typing import Callable

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"
NOT_CHECKED = "NOT CHECKED"

MIN_FREE_BYTES = 2 * 1024**3  # zirpctl refuses to install with less


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


def local_ipv4_addresses(hostname: str | None = None) -> list[str]:
    try:
        rows = socket.getaddrinfo(hostname or socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({row[4][0] for row in rows})


def check_runtime_bits(pointer_size: int | None = None) -> dict:
    bits = 8 * int(pointer_size or struct.calcsize("P"))
    if bits == 64:
        return _check("64-bit Python runtime", PASS, "64-bit")
    return _check("64-bit Python runtime", FAIL, f"{bits}-bit runtime; Zirp needs the bundled 64-bit runtime")


def check_lan_address(addresses: list[str]) -> dict:
    usable, link_local = [], []
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if address.is_loopback or address.is_unspecified:
            continue
        (link_local if address.is_link_local else usable).append(value)
    if usable:
        return _check("LAN IPv4 address", PASS, ", ".join(usable))
    if link_local:
        return _check(
            "LAN IPv4 address", WARN,
            f"only self-assigned addresses ({', '.join(link_local)}): the network cable or DHCP server is not working",
        )
    return _check("LAN IPv4 address", FAIL, "no IPv4 address on a network adapter; connect this computer to the site LAN")


def check_port_free(port: int, *, bind: Callable[[int], None] | None = None) -> dict:
    name = f"API port {int(port)}"

    def _bind(value: int) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("0.0.0.0", value))

    try:
        (bind or _bind)(int(port))
    except OSError as exc:
        return _check(
            name, WARN,
            f"already in use ({exc.strerror or exc}). If Zirp is already running here this is expected; "
            "otherwise stop the program that holds it.",
        )
    return _check(name, PASS, "free")


def check_free_disk(path: Path, *, minimum: int = MIN_FREE_BYTES, usage=None) -> dict:
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = int((usage or shutil.disk_usage)(probe).free)
    except OSError as exc:
        return _check("Free disk space", FAIL, f"could not read free space of {probe}: {exc}")
    gib = free / 1024**3
    if free < minimum:
        return _check("Free disk space", FAIL, f"{gib:.1f} GB free on {probe}; at least {minimum / 1024**3:.0f} GB is needed")
    return _check("Free disk space", PASS, f"{gib:.1f} GB free on {probe}")


def local_requirements(*, api_port: int, data_dir: Path, edge_node: bool) -> list[dict]:
    checks = [
        check_runtime_bits(),
        check_lan_address(local_ipv4_addresses()),
        check_port_free(api_port),
        check_free_disk(data_dir),
    ]
    if edge_node:
        checks.append(_check("Site Server connection", NOT_CHECKED, "tested on the Site Server connection page"))
        checks.append(_check("PostgreSQL", NOT_CHECKED, "the Site Server's database is tested on the database page"))
    else:
        checks.append(_check("PostgreSQL", NOT_CHECKED, "tested on the database page"))
    checks.append(_check(
        "Camera SDK, MediaMTX, plate recognition", NOT_CHECKED,
        "verified when cameras are added and tested; not needed to finish setup",
    ))
    return checks


def format_checks(checks: list[dict]) -> str:
    return "\n".join(f"{row['name']}: {row['status']} - {row['detail']}" for row in checks)
