"""USB ticket printers without a driver, office printers and printers that are off. No paper is used."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import patch

import pytest

if os.name != "nt":
    pytest.skip("Windows printing", allow_module_level=True)

from app.infrastructure.hardware import printers, windows_printing as windows  # noqa: E402
from app.infrastructure.hardware.receipt_printers import HardwareReceiptPrinter  # noqa: E402
from tests.test_printers import _doc  # noqa: E402

PATH = r"\\?\usb#vid_1fc9&pid_2016#6&abc&0&2#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"
MOVED = r"\\?\usb#vid_1fc9&pid_2016#6&abc&0&7#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"
OFFICE = {"name": "Office", "port": "10.0.0.9", "driver": "Office laser", "is_default": True, "offline": True}


@pytest.fixture(autouse=True)
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(printers, "store_slip_files", lambda _document: str(tmp_path / "slip.html"))


def test_the_list_reads_from_windows_and_leaves_out_what_makes_files():
    assert all(not row["port"].upper().startswith(windows.NOT_PAPER) for row in windows.printers())


def test_a_usb_printer_without_a_driver_is_listed_and_one_with_a_driver_only_once(monkeypatch):
    found = {**windows.device(PATH), "port": "USB001"}
    monkeypatch.setattr(windows, "usb_devices", lambda: [found])
    monkeypatch.setattr(windows, "queues", lambda: [dict(OFFICE)])
    rows = windows.printers()
    assert [row["name"] for row in rows] == ["Office", "usb://vid_1fc9&pid_2016#6&abc&0&2"]
    assert rows[1]["label"] == "USB printer USB001" and rows[1]["is_usb"]
    monkeypatch.setattr(windows, "queues", lambda: [{**OFFICE, "name": "Ticket", "port": "USB001"}])
    assert [(row["name"], row["is_usb"]) for row in windows.printers()] == [("Ticket", True)]


def test_a_usb_printer_is_found_again_in_another_socket():
    name = windows.device(PATH)["id"]
    assert windows.usb_path(name, [windows.device(PATH), windows.device(MOVED)]) == PATH
    assert windows.usb_path(name, [windows.device(MOVED)]) == MOVED
    with pytest.raises(RuntimeError, match="not connected"):
        windows.usb_path(name, [])
    third = windows.device(MOVED.replace("&0&7", "&0&8"))
    with pytest.raises(RuntimeError, match="Two USB printers"):
        windows.usb_path(name, [windows.device(MOVED), third])


def test_bytes_reach_the_device_whole(tmp_path):
    target = tmp_path / "device.bin"
    target.write_bytes(b"")
    windows.write_device(str(target), b"ticket" * 3000)
    assert target.read_bytes() == b"ticket" * 3000
    with pytest.raises(RuntimeError, match="could not be opened"):
        windows.write_device(str(tmp_path / "missing" / "x"), b"1")


def _print(name):
    return asyncio.run(printers.printer_adapter("system", printer_name=name).print_receipt(_doc()))


def test_an_office_printer_gets_a_page_and_a_ticket_printer_gets_escpos():
    with patch.object(windows, "is_office_printer", lambda name: name == "Office"), patch.object(windows, "print_page") as page, \
            patch.object(windows, "print_raw") as raw:
        assert _print("Office").status == "PRINTED"
        assert page.call_args.args[1].startswith(b"\x89PNG") and not raw.called
        assert _print("Ticket").status == "PRINTED" and _print("usb://vid_1&pid_2#3").status == "PRINTED"
        assert [call.args[0] for call in raw.call_args_list] == ["Ticket", "usb://vid_1&pid_2#3"] and page.call_count == 1
        assert raw.call_args.args[1].startswith(b"\x1b@")


def test_only_the_chosen_printer_decides_if_printing_is_possible(monkeypatch):
    ticket = {"name": "Ticket", "offline": False}
    status = lambda name: asyncio.run(HardwareReceiptPrinter("system", name).get_status()).online  # noqa: E731
    monkeypatch.setattr(printers, "list_system_printers", lambda: [dict(OFFICE), ticket])
    assert status("Ticket") and not status("Office") and not status("usb://vid_1&pid_2#3")
    monkeypatch.setattr(printers, "list_system_printers", lambda: [{"name": "usb://vid_1&pid_2#9", "offline": False}])
    assert status("usb://vid_1&pid_2#3")
