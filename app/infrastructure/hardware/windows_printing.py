"""Printers on this Windows computer, straight from Windows (no extra package, no PowerShell).

Three kinds are told apart, because each one needs its own way of printing:

* a ticket printer with a Windows printer: raw ESC/POS through the spooler;
* a USB ticket printer Windows has no printer for (nobody installed its driver):
  the same bytes, straight to the USB printer port;
* an office printer (A4, Letter): a page through its own driver, because it
  does not understand ESC/POS.

Import this only on Windows.
"""

from __future__ import annotations

import ctypes
import re
import time
import winreg
from ctypes import wintypes
from io import BytesIO
from typing import Any

USB = "usb://"                                                  # a saved printer name that is a USB device, not a Windows printer
USBPRINT = "{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"             # GUID_DEVINTERFACE_USBPRINT
NOT_PAPER = ("PORTPROMPT:", "NUL:", "FILE:", "XPSPORT:", "SHRFAX:", "MICROSOFT.")
WIDEST_ROLL_MM = 120                                            # rolls are 58 or 80 mm; office paper starts at about 200
WRITE_SECONDS = 8

_spool = ctypes.WinDLL("winspool.drv", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_gdi = ctypes.WinDLL("gdi32", use_last_error=True)
_config = ctypes.WinDLL("cfgmgr32")


class _PrinterInfo2(ctypes.Structure):
    _fields_ = [(name, wintypes.LPWSTR) for name in ("server", "name", "share", "port", "driver", "comment", "location")] + [
        ("devmode", ctypes.c_void_p), ("separator", wintypes.LPWSTR), ("processor", wintypes.LPWSTR), ("datatype", wintypes.LPWSTR),
        ("parameters", wintypes.LPWSTR), ("security", ctypes.c_void_p), ("attributes", wintypes.DWORD), ("priority", wintypes.DWORD),
        ("default_priority", wintypes.DWORD), ("start", wintypes.DWORD), ("until", wintypes.DWORD), ("status", wintypes.DWORD),
        ("jobs", wintypes.DWORD), ("speed", wintypes.DWORD)]


class _DocInfo1(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("output", wintypes.LPWSTR), ("datatype", wintypes.LPWSTR)]


class _GdiDocInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("name", wintypes.LPCWSTR), ("output", wintypes.LPCWSTR), ("datatype", wintypes.LPCWSTR),
                ("type", wintypes.DWORD)]


class _Bitmap(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG), ("planes", wintypes.WORD),
                ("bits", wintypes.WORD), ("compression", wintypes.DWORD), ("image", wintypes.DWORD), ("x", wintypes.LONG),
                ("y", wintypes.LONG), ("used", wintypes.DWORD), ("important", wintypes.DWORD)]


class _Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t), ("offset", wintypes.DWORD),
                ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]


def _declare(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype, function.argtypes = result, list(arguments)
    return function


_H, _D, _B, _P, _I = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p, ctypes.c_int
_enum = _declare(_spool, "EnumPrintersW", _B, _D, wintypes.LPWSTR, _D, _P, _D, _P, _P)
_default = _declare(_spool, "GetDefaultPrinterW", _B, wintypes.LPWSTR, _P)
_open = _declare(_spool, "OpenPrinterW", _B, wintypes.LPWSTR, _P, _P)
_close = _declare(_spool, "ClosePrinter", _B, _H)
_start_doc = _declare(_spool, "StartDocPrinterW", _D, _H, _D, _P)
_end_doc = _declare(_spool, "EndDocPrinter", _B, _H)
_start_page = _declare(_spool, "StartPagePrinter", _B, _H)
_end_page = _declare(_spool, "EndPagePrinter", _B, _H)
_write_spool = _declare(_spool, "WritePrinter", _B, _H, _P, _D, _P)
_create_file = _declare(_kernel, "CreateFileW", _H, wintypes.LPCWSTR, _D, _D, _P, _D, _D, _H)
_read_file = _declare(_kernel, "ReadFile", _B, _H, _P, _D, _P, _P)
_write_file = _declare(_kernel, "WriteFile", _B, _H, _P, _D, _P, _P)
_create_event = _declare(_kernel, "CreateEventW", _H, _P, _B, _B, wintypes.LPCWSTR)
_wait = _declare(_kernel, "WaitForSingleObject", _D, _H, _D)
_cancel = _declare(_kernel, "CancelIoEx", _B, _H, _P)
_outcome = _declare(_kernel, "GetOverlappedResult", _B, _H, _P, _P, _B)
_close_handle = _declare(_kernel, "CloseHandle", _B, _H)
_create_dc = _declare(_gdi, "CreateDCW", _H, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, _P)
_create_ic = _declare(_gdi, "CreateICW", _H, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, _P)
_delete_dc = _declare(_gdi, "DeleteDC", _B, _H)
_caps = _declare(_gdi, "GetDeviceCaps", _I, _H, _I)
_dc_start = _declare(_gdi, "StartDocW", _I, _H, _P)
_dc_page = _declare(_gdi, "StartPage", _I, _H)
_dc_end_page = _declare(_gdi, "EndPage", _I, _H)
_dc_end = _declare(_gdi, "EndDoc", _I, _H)
_dc_abort = _declare(_gdi, "AbortDoc", _I, _H)
_stretch = _declare(_gdi, "StretchDIBits", _I, _H, *[_I] * 8, _P, _P, wintypes.UINT, _D)
_list_size = _declare(_config, "CM_Get_Device_Interface_List_SizeW", _D, _P, _P, wintypes.LPCWSTR, wintypes.ULONG)
_list = _declare(_config, "CM_Get_Device_Interface_ListW", _D, _P, wintypes.LPCWSTR, _P, wintypes.ULONG, wintypes.ULONG)


def _failed(what: str) -> RuntimeError:
    code = ctypes.get_last_error()
    return RuntimeError(f"{what}: {ctypes.FormatError(code).strip()} ({code})")


# ---- what is there ----------------------------------------------------------------

def queues() -> list[dict[str, Any]]:
    """Windows' own printers, without the ones that only make a file."""
    needed, count = wintypes.DWORD(), wintypes.DWORD()
    flags = 0x2 | 0x4                                           # local ones and connections
    _enum(flags, None, 2, None, 0, ctypes.byref(needed), ctypes.byref(count))
    if not needed.value:
        return []
    room = ctypes.create_string_buffer(needed.value)
    if not _enum(flags, None, 2, room, needed.value, ctypes.byref(needed), ctypes.byref(count)):
        raise _failed("Windows did not list its printers")
    size = wintypes.DWORD(0)
    _default(None, ctypes.byref(size))
    text = ctypes.create_unicode_buffer(max(1, size.value))
    default = text.value if size.value and _default(text, ctypes.byref(size)) else ""
    rows = []
    for info in ctypes.cast(room, ctypes.POINTER(_PrinterInfo2))[:count.value]:
        port = info.port or ""
        if port.upper().startswith(NOT_PAPER):
            continue
        rows.append({"name": info.name, "port": port, "driver": info.driver or "", "is_default": info.name == default,
                     "offline": bool(info.attributes & 0x400 or info.status & 0x80),
                     "jobs": 0 if info.attributes & 0x100 else int(info.jobs)})         # 0x100: Windows keeps finished jobs too
    return rows


def usb_devices() -> list[dict[str, str]]:
    """USB printers that are plugged in now, with the port Windows gave each."""
    guid = (ctypes.c_byte * 16)()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(USBPRINT), ctypes.byref(guid))
    size = wintypes.ULONG()
    if _list_size(ctypes.byref(size), ctypes.byref(guid), None, 0) or size.value <= 1:
        return []
    room = ctypes.create_unicode_buffer(size.value)
    if _list(ctypes.byref(guid), None, room, size.value, 0):
        return []
    return [device(path) for path in room[:size.value].split("\0") if path]


def device(path: str) -> dict[str, str]:
    parts = path.split("#")
    model = parts[1].lower() if len(parts) > 2 else ""
    port = text = ""
    key = rf"SYSTEM\CurrentControlSet\Control\DeviceClasses\{USBPRINT}\{path.replace(chr(92), '#')}\#\Device Parameters"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as found:
            port = f"USB{int(winreg.QueryValueEx(found, 'Port Number')[0]):03d}"
            text = str(winreg.QueryValueEx(found, "Port Description")[0] or "")
    except (OSError, ValueError):
        pass                                                    # the port is a help for people; the path is what prints
    return {"path": path, "id": f"{USB}{model}#{parts[2].lower() if len(parts) > 2 else ''}", "port": port, "text": text}


def printers() -> list[dict[str, Any]]:
    rows = queues()
    for row in rows:
        row["is_usb"] = bool(re.match(r"(USB|DOT4)", row["port"].upper()))
    taken = {part.strip().upper() for row in rows for part in row["port"].split(",")}
    for found in usb_devices():
        if found["port"].upper() in taken and found["port"]:
            continue                                            # Windows has a printer for it: that one is in the list
        name = found["text"] if found["text"].lower() not in ("", "virtual printer port for usb", "usb printing support") else "USB printer"
        rows.append({"name": found["id"], "label": " ".join(part for part in (name, found["port"]) if part), "port": found["port"],
                     "driver": "", "is_default": False, "offline": False, "is_usb": True})
    return rows


def usb_path(name: str, devices: list[dict[str, str]]) -> str:
    """Where the saved USB printer is now. In another socket Windows gives it another address; the model stays."""
    exact = [found for found in devices if found["id"] == name]
    same = exact or [found for found in devices if found["id"].split("#")[0] == name.split("#")[0]]
    if len(same) != 1:
        raise RuntimeError("The USB printer is not connected or is switched off" if not same
                           else "Two USB printers of this kind are connected. Choose one again in Settings")
    return same[0]["path"]


# ---- printing ---------------------------------------------------------------------

def is_office_printer(name: str) -> bool:
    """Prints pages, not a roll. "Generic / Text Only" says it has Letter paper, but passes bytes on as they are."""
    row = next((row for row in queues() if row["name"] == name), None)
    if row is None or "generic" in row["driver"].lower():
        return False
    context = _create_ic("WINSPOOL", name, None, None)
    if not context:
        return False
    try:
        return _caps(context, 4) > WIDEST_ROLL_MM               # HORZSIZE, in mm
    finally:
        _delete_dc(context)


def print_raw(name: str, payload: bytes) -> None:
    if name.startswith(USB):
        write_device(usb_path(name, usb_devices()), payload)
        return
    handle = wintypes.HANDLE()
    if not _open(name, ctypes.byref(handle), None):
        raise _failed("Windows did not open the printer")
    try:
        document = _DocInfo1("Parking ticket", None, "RAW")
        if not _start_doc(handle, 1, ctypes.byref(document)):
            raise _failed("The printer did not take the ticket")
        try:
            if not _start_page(handle):
                raise _failed("The printer did not take the ticket")
            written = wintypes.DWORD()
            if not _write_spool(handle, payload, len(payload), ctypes.byref(written)) or written.value != len(payload):
                raise _failed("The printer did not take the whole ticket")
            _end_page(handle)
        finally:
            _end_doc(handle)
    finally:
        _close(handle)


def write_device(path: str, payload: bytes, seconds: float = WRITE_SECONDS) -> None:
    """Bytes to a device. A printer without paper takes none, so the wait has an end."""
    handle = _create_file(path, 0x40000000, 0x1 | 0x2, None, 3, 0x40000000, None)       # write, shared, existing, overlapped
    if handle in (None, wintypes.HANDLE(-1).value):
        raise _failed("The USB printer could not be opened")
    event = _create_event(None, True, False, None)
    try:
        work, written = _Overlapped(event=event), wintypes.DWORD()
        if not _write_file(handle, payload, len(payload), None, ctypes.byref(work)):
            if ctypes.get_last_error() != 997:                  # 997: it is on its way
                raise _failed("The USB printer did not take the ticket")
            if _wait(event, int(seconds * 1000)) != 0:
                _cancel(handle, ctypes.byref(work))
                _outcome(handle, ctypes.byref(work), ctypes.byref(written), True)       # the buffer is Windows' until this returns
                raise RuntimeError("The USB printer did not answer. Check its paper and its cover")
        if not _outcome(handle, ctypes.byref(work), ctypes.byref(written), True) or written.value != len(payload):
            raise _failed("The USB printer did not take the whole ticket")
    finally:
        _close_handle(event)
        _close_handle(handle)


def waiting_jobs(name: str) -> int:
    """Tickets that Windows still has to send, or is sending now."""
    return 0 if name.startswith(USB) else next((row["jobs"] for row in queues() if row["name"] == name), 0)


def status_path(name: str) -> str | None:
    """The USB address to ask the printer's status at, also for one that Windows has a printer for. None: not on USB."""
    devices = usb_devices()
    if name.startswith(USB):
        try:
            return usb_path(name, devices)
        except RuntimeError:
            return None
    port = next((row["port"].strip().upper() for row in queues() if row["name"] == name), "")
    return next((found["path"] for found in devices if port and found["port"].upper() == port), None)


def ask_device(path: str, question: bytes, seconds: float) -> bytes:
    """Send a status question and return what comes back in time (b"": nothing).

    Some Windows versions lose the next answer after a read that was given up. So one read stays open for
    the whole wait, and the question is asked once more when no answer comes: the second one gets through.
    """
    handle = _create_file(path, 0x80000000 | 0x40000000, 0x1 | 0x2, None, 3, 0x40000000, None)      # read and write
    if handle in (None, wintypes.HANDLE(-1).value):
        raise _failed("The USB printer could not be asked")
    try:
        _listen(handle, time.monotonic() + 0.03)                # old answers nobody read
        now = time.monotonic()
        end, again = now + seconds, now + seconds * 0.4
        if not _send(handle, question, seconds):
            return b""
        got = _listen(handle, end, lambda: _send(handle, question, seconds), again)
        asked_twice = time.monotonic() >= again
        whole = question == FULL_STATUS                         # the only answer of more than one byte
        if got and (whole or asked_twice):
            while time.monotonic() < end + 0.2 and (more := _listen(handle, time.monotonic() + 0.05)):
                got += more
        return got if whole else got[-1:]                       # the newest answer
    finally:
        _close_handle(handle)


FULL_STATUS = b"\x10\x04\x14"


def _send(handle, question: bytes, seconds: float) -> bool:
    return _Transfer(handle, _write_file, question, len(question)).end(seconds) == len(question)


def _listen(handle, end: float, ask_again=None, again: float = 0.0) -> bytes:
    """The next bytes that come before ``end``. ``ask_again`` is called at ``again``, while the same read stays open."""
    while True:
        room = ctypes.create_string_buffer(64)
        read = _Transfer(handle, _read_file, room, 64)
        if ask_again and (not read.wait(again - time.monotonic()) or time.monotonic() >= again):
            ask_again()
            ask_again = None
        count = read.end(end - time.monotonic())
        if count:
            return room.raw[:count]
        if time.monotonic() >= end:
            return b""
        time.sleep(0.01)                                        # some drivers answer "nothing yet" at once


class _Transfer:
    """One read or write that may take its time. ``end`` has to be called: until then the buffer is Windows'."""

    def __init__(self, handle, function, data, size: int) -> None:
        self.handle, self.data = handle, data
        self.event = _create_event(None, True, False, None)
        self.work = _Overlapped(event=self.event)
        self.started = bool(function(handle, data, size, None, ctypes.byref(self.work))) or ctypes.get_last_error() == 997    # 997: it is on its way

    def wait(self, seconds: float) -> bool:
        return not self.started or _wait(self.event, max(0, int(seconds * 1000))) == 0

    def end(self, seconds: float) -> int:
        """Bytes moved, given up after ``seconds``."""
        moved = wintypes.DWORD()
        try:
            if not self.started:
                return 0
            if not self.wait(seconds):
                _cancel(self.handle, ctypes.byref(self.work))
            return moved.value if _outcome(self.handle, ctypes.byref(self.work), ctypes.byref(moved), True) else 0
        finally:
            _close_handle(self.event)


def print_page(name: str, png: bytes, output: str | None = None) -> None:
    """One page through the printer's own driver, as large as the paper allows. ``output``: a file instead of paper."""
    from PIL import Image

    image = Image.open(BytesIO(png)).convert("RGB")
    context = _create_dc("WINSPOOL", name, None, None)
    if not context:
        raise _failed("Windows did not open the printer")
    try:
        wide, high = _caps(context, 8), _caps(context, 10)      # printable dots across and down
        scale = min(wide / image.width, high / image.height)
        stride = (image.width * 3 + 3) // 4 * 4
        bits = image.tobytes("raw", "BGR", stride, -1)
        head = _Bitmap(ctypes.sizeof(_Bitmap), image.width, image.height, 1, 24)
        document = _GdiDocInfo(ctypes.sizeof(_GdiDocInfo), "Parking ticket", output, None, 0)
        if _dc_start(context, ctypes.byref(document)) <= 0:
            raise _failed("The printer did not take the ticket")
        if (_dc_page(context) <= 0
                or _stretch(context, 0, 0, int(image.width * scale), int(image.height * scale), 0, 0, image.width, image.height,
                            bits, ctypes.byref(head), 0, 0x00CC0020) in (0, -1)
                or _dc_end_page(context) <= 0):
            error = _failed("The printer did not take the ticket")
            _dc_abort(context)
            raise error
        if _dc_end(context) <= 0:
            raise _failed("The printer did not take the ticket")
    finally:
        _delete_dc(context)
