"""PostgreSQL on this computer is reached over loopback, whatever the deployment names.

PostgreSQL binds a LAN address only if it is up when the server starts. At boot
a static address can appear seconds later; PostgreSQL then listens on loopback
alone and the Site Service, connecting to the LAN address, timed out forever.
"""

from __future__ import annotations

import socket

import pytest

from app.database_config import POSTGRESQL, DatabaseConfig, connect_host, database_url, is_this_computer


def _own_lan_ipv4() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # no packet is sent for UDP connect
            address = s.getsockname()[0]
        return None if address.startswith("127.") or address == "0.0.0.0" else address
    except OSError:
        return None


def _pg(host: str) -> DatabaseConfig:
    return DatabaseConfig(engine=POSTGRESQL, postgres_host=host)


def test_loopback_names_stay_loopback():
    for host in ("127.0.0.1", "localhost", "::1", ""):
        assert is_this_computer(host)
    assert connect_host(_pg("localhost")) == "127.0.0.1"
    assert connect_host(_pg("::1")) == "::1"


def test_own_lan_address_becomes_loopback():
    own = _own_lan_ipv4()
    if own is None:
        pytest.skip("no LAN IPv4 address on this machine")
    assert is_this_computer(own)
    assert connect_host(_pg(own)) == "127.0.0.1"
    assert "@127.0.0.1:5432/" in database_url(_pg(own), password="x")


def test_another_computer_is_left_alone():
    # 192.0.2.0/24 is documentation space: never assigned to this machine.
    assert not is_this_computer("192.0.2.77")
    assert connect_host(_pg("192.0.2.77")) == "192.0.2.77"
    assert not is_this_computer("db.example")      # names are not resolved
    assert connect_host(_pg("db.example")) == "db.example"


def test_own_host_name_becomes_loopback():
    assert connect_host(_pg(socket.gethostname())) == "127.0.0.1"


def test_escape_hatch_keeps_the_configured_host(monkeypatch):
    own = _own_lan_ipv4() or "localhost"
    monkeypatch.setenv("SMARTPARK_DATABASE_KEEP_HOST", "1")
    assert connect_host(_pg(own)) == own
