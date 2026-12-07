"""Network adapter discovery, assessment and port checks (no real network used)."""

import json
import os
import socket

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from app import network_discovery as nd


def _adapter(**kw):
    base = dict(name="Ethernet", description="Intel(R) Ethernet", status="Up", ipv4="192.0.2.20", prefix=24,
                gateway="192.0.2.1", dhcp=False)
    base.update(kw)
    return nd.assess(nd.Adapter(**base))


def test_parse_single_and_multiple_adapters():
    one = json.dumps({"name": "Ethernet", "description": "NIC", "status": "Up", "ipv4": "192.0.2.20",
                      "prefix": 24, "gateway": "192.0.2.1", "dhcp": "Disabled"})
    many = json.dumps([json.loads(one), {"name": "Wi-Fi", "status": "Disconnected", "ipv4": "", "prefix": 0, "dhcp": "Enabled"}])
    assert nd.parse_adapters(one)[0].dhcp is False
    parsed = nd.parse_adapters(many)
    assert [a.name for a in parsed] == ["Ethernet", "Wi-Fi"]
    assert parsed[1].dhcp is True
    assert nd.parse_adapters("") == []


def test_static_private_adapter_is_suitable():
    adapter = _adapter()
    assert adapter.suitable and adapter.warnings == []
    assert adapter.subnet == "192.0.2.0/24"
    assert "static" in adapter.summary()


@pytest.mark.parametrize("changes, issue", [
    (dict(ipv4="169.254.10.2"), "self-assigned"),
    (dict(ipv4="127.0.0.1", name="Loopback Pseudo-Interface 1"), "loopback"),
    (dict(status="Disconnected"), "disconnected"),
    (dict(ipv4=""), "no IPv4"),
    (dict(ipv4="not-an-ip"), "invalid"),
])
def test_unsuitable_adapters(changes, issue):
    adapter = _adapter(**changes)
    assert not adapter.suitable
    assert any(issue in text for text in adapter.issues)


def test_dhcp_virtual_and_public_addresses_warn():
    assert any("DHCP reservation" in w for w in _adapter(dhcp=True).warnings)
    assert any("virtual" in w for w in _adapter(name="vEthernet (Default Switch)").warnings)
    assert any("public IP" in w for w in _adapter(ipv4="8.8.8.8").warnings)


def test_preferred_adapter_keeps_saved_choice_else_physical_with_gateway():
    virtual = _adapter(name="vEthernet (WSL)", ipv4="192.0.2.50")
    no_gateway = _adapter(name="Ethernet 2", ipv4="198.51.100.5", gateway="")
    lan = _adapter(name="Ethernet", ipv4="192.0.2.20")
    down = _adapter(name="Wi-Fi", status="Disconnected", ipv4="203.0.113.9")
    adapters = [down, virtual, no_gateway, lan]
    assert nd.preferred_adapter(adapters) is lan
    assert nd.preferred_adapter(adapters, saved_address="198.51.100.5") is no_gateway
    assert nd.preferred_adapter([down]) is None


def test_list_adapters_falls_back_to_addresses_when_powershell_fails():
    def broken(_script):
        raise OSError("no powershell")

    adapters = nd.list_adapters(runner=broken, fallback_addresses=lambda: ["192.0.2.30"])
    assert [a.ipv4 for a in adapters] == ["192.0.2.30"]
    assert "unavailable" in adapters[0].name


def test_list_adapters_uses_powershell_json():
    raw = json.dumps([{"name": "Ethernet", "status": "Up", "ipv4": "192.0.2.20", "prefix": 24, "dhcp": "Enabled"}])
    adapters = nd.list_adapters(runner=lambda _s: raw)
    assert adapters[0].suitable and adapters[0].warnings


def test_required_ports_per_role():
    server = {(r.port, r.direction) for r in nd.required_ports("SITE_SERVER", cameras=False)}
    assert server == {(8760, "inbound"), (5432, "inbound"), (3000, "inbound")}
    with_cameras = {r.port for r in nd.required_ports("SITE_SERVER", cameras=True)}
    assert {8889, 8189} <= with_cameras
    edge = nd.required_ports("EDGE_NODE")
    assert {(r.port, r.direction) for r in edge} >= {(8760, "outbound"), (5432, "outbound")}
    assert [r.port for r in nd.required_ports("OPERATOR_CLIENT")] == [8760]


class _Sock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_tcp_check_outcomes():
    assert nd.check_tcp("192.0.2.10", 8760, connect=lambda *a, **k: _Sock())["status"] == nd.PASS

    def refused(*a, **k):
        raise ConnectionRefusedError()

    def timeout(*a, **k):
        raise socket.timeout()

    row = nd.check_tcp("192.0.2.10", 5432, connect=refused)
    assert row["status"] == nd.FAIL and row["kind"] == "REFUSED" and "nothing listens" in row["detail"]
    assert "firewall" in nd.check_tcp("192.0.2.10", 5432, connect=timeout)["detail"]


def test_site_server_reachability_from_an_edge_node():
    def only_api(address, timeout):
        if address[1] == 5432:
            raise socket.timeout()
        return _Sock()

    rows = nd.check_site_server_reachability("192.0.2.10", connect=only_api)
    assert [(r["purpose"], r["status"]) for r in rows] == [("Zirp API", nd.PASS), ("PostgreSQL", nd.FAIL)]


# ----------------------------------------------------------------- wizard

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_wizard_network_page_lists_adapters_and_refuses_unsuitable(qapp, monkeypatch):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    good = _adapter(dhcp=True)
    bad = _adapter(name="Wi-Fi", status="Disconnected", ipv4="169.254.1.1")
    monkeypatch.setattr(nd, "list_adapters", lambda: [bad, good])
    wizard = SetupWizard(DeploymentConfig())
    wizard._load_adapters()
    assert wizard.lan_adapter.count() == 2
    assert wizard._selected_adapter() is good  # first suitable, not the broken one
    assert "DHCP reservation" in wizard.lan_adapter_status.text()
    assert "8760" in wizard.ports_label.text() and "5432" in wizard.ports_label.text()
    assert wizard._validate_network_page() is True
    wizard.lan_adapter.setCurrentIndex(0)
    assert wizard._validate_network_page() is False
    assert "Choose another adapter" in wizard.lan_adapter_status.text()


def test_wizard_restores_the_saved_adapter(qapp, monkeypatch):
    from app.deployment import DeploymentConfig
    from app.desktop.setup import SetupWizard

    first = _adapter(name="Ethernet", ipv4="192.0.2.20")
    second = _adapter(name="Ethernet 2", ipv4="192.0.2.21")
    monkeypatch.setattr(nd, "list_adapters", lambda: [first, second])
    wizard = SetupWizard(DeploymentConfig(lan_address="192.0.2.21"))
    wizard._load_adapters()
    assert wizard._selected_adapter() is second
