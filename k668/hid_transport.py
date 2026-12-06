"""
Cross-platform HID transport & high-level safe device controller for Redragon K668.

Provides:
- WindowsHidTransport: Zero-dependency pure ctypes Win32 SetupAPI + hid.dll + kernel32.dll
- LinuxHidTransport: Pure Python sysfs report-descriptor discovery + hidraw HIDIOCSFEATURE/GFEATURE
- MockHidTransport: Accurate in-memory firmware simulation for offline UI & automated tests
- K668Device: Thread-safe read-modify-write API with automatic pre-write backups & verification
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import platform
import struct
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .protocol import (
    ADDR_CUSTOM_LED_12,
    ADDR_CUSTOM_LED_34,
    ADDR_GENERAL,
    ADDR_KEYMAP,
    ADDR_PALETTE,
    CMD_CUSTOM_LED_READ,
    CMD_CUSTOM_LED_WRITE,
    CMD_GENERAL_READ,
    CMD_GENERAL_WRITE,
    CMD_KEYMAP_READ,
    CMD_KEYMAP_WRITE,
    CMD_PALETTE_READ,
    CMD_PALETTE_WRITE,
    CMD_PASSWORD_READ,
    CMD_REPORT_LEN,
    COLORS_PER_MODE,
    DATA_HEADER_LEN,
    DATA_PAYLOAD_LEN,
    DATA_REPORT_LEN,
    DEFAULT_PALETTE,
    DIRECT_REPORT_LEN,
    FN_LAYER_BASE,
    GENERAL_MAGIC,
    GENERAL_MAGIC_OFFSET,
    K668_KEYS,
    KEY_BY_ID,
    LED_MODES,
    LED_MODES_BY_HW,
    MATRIX_ENTRIES,
    NORMAL_LAYER_BASE,
    PID,
    REPORT_CMD,
    REPORT_DATA,
    REPORT_DIRECT,
    USAGE,
    USAGE_PAGE,
    VID,
    FrameCoalescer,
    GeneralConfig,
    KFunc,
    build_cmd_report,
    build_data_write_report,
    build_direct_frame,
    decode_custom_led_preset,
    decode_general_block,
    decode_keymap_block,
    decode_palette_block,
    encode_custom_led_block,
    encode_general_block,
    encode_keymap_block,
    encode_palette_block,
    extract_data_payload,
    fn_slot_summary,
    read_key_binding,
    release_indirection_slot,
    resolve_led_mode,
    write_key_binding,
)


class HidTransportError(RuntimeError):
    """Raised when HID communication fails or returns unexpected responses."""


def get_config_dir() -> Path:
    """Return user config/backup directory appropriate for OS."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "RedragonK668Driver"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "RedragonK668Driver"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "redragon-k668"


class K668Transport(ABC):
    """Abstract HID Feature-report transport targeting COL05 (6B), COL06 (1032B), COL08 (382B)."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        ...

    @property
    def is_mock(self) -> bool:
        return False

    @abstractmethod
    def open(self) -> None:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    @abstractmethod
    def device_info(self) -> Dict[str, Any]:
        ...

    @abstractmethod
    def set_feature(self, report_id: int, data: bytes) -> None:
        ...

    @abstractmethod
    def get_feature(self, report_id: int, length: int) -> bytes:
        ...


# ---------------------------------------------------------------------------
# Windows Pure-Ctypes Transport (setupapi.dll + hid.dll + kernel32.dll)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("InterfaceClassGuid", _GUID),
            ("Flags", wintypes.DWORD),
            ("Reserved", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _HIDD_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Size", wintypes.ULONG),
            ("VendorID", wintypes.USHORT),
            ("ProductID", wintypes.USHORT),
            ("VersionNumber", wintypes.USHORT),
        ]

    class _HIDP_CAPS(ctypes.Structure):
        _fields_ = [
            ("Usage", wintypes.USHORT),
            ("UsagePage", wintypes.USHORT),
            ("InputReportByteLength", wintypes.USHORT),
            ("OutputReportByteLength", wintypes.USHORT),
            ("FeatureReportByteLength", wintypes.USHORT),
            ("Reserved", wintypes.USHORT * 17),
            ("NumberLinkCollectionNodes", wintypes.USHORT),
            ("NumberInputButtonCaps", wintypes.USHORT),
            ("NumberInputValueCaps", wintypes.USHORT),
            ("NumberInputDataIndices", wintypes.USHORT),
            ("NumberOutputButtonCaps", wintypes.USHORT),
            ("NumberOutputValueCaps", wintypes.USHORT),
            ("NumberOutputDataIndices", wintypes.USHORT),
            ("NumberFeatureButtonCaps", wintypes.USHORT),
            ("NumberFeatureValueCaps", wintypes.USHORT),
            ("NumberFeatureDataIndices", wintypes.USHORT),
        ]

    def _init_win32_apis():
        setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        hid = ctypes.WinDLL("hid", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(_GUID)]
        hid.HidD_GetHidGuid.restype = None

        setupapi.SetupDiGetClassDevsW.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.LPCWSTR,
            wintypes.HWND,
            wintypes.DWORD,
        ]
        setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p

        setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
        ]
        setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL

        setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL

        setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
        setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        k32.CreateFileW.restype = ctypes.c_void_p

        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = wintypes.BOOL

        hid.HidD_GetAttributes.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDD_ATTRIBUTES)]
        hid.HidD_GetAttributes.restype = wintypes.BOOL

        hid.HidD_GetPreparsedData.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL

        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidD_FreePreparsedData.restype = wintypes.BOOL

        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG

        hid.HidD_SetFeature.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_SetFeature.restype = wintypes.BOOL

        hid.HidD_GetFeature.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetFeature.restype = wintypes.BOOL

        hid.HidD_GetManufacturerString.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetManufacturerString.restype = wintypes.BOOL

        hid.HidD_GetProductString.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetProductString.restype = wintypes.BOOL

        hid.HidD_GetSerialNumberString.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetSerialNumberString.restype = wintypes.BOOL

        return setupapi, hid, k32

    _INVALID_HANDLE_VALUE = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1


class WindowsHidTransport(K668Transport):
    """Windows HID Feature transport using native SetupAPI + hid.dll."""

    def __init__(self, vid: int = VID, pid: int = PID) -> None:
        self.vid = vid
        self.pid = pid
        self._handles: Dict[int, int] = {}      # report_id -> Win32 HANDLE
        self._lengths: Dict[int, int] = {}      # report_id -> FeatureReportByteLength
        self._paths: Dict[int, str] = {}
        self._info: Dict[str, Any] = {}
        self._apis = None

    @property
    def is_open(self) -> bool:
        return REPORT_CMD in self._handles and REPORT_DATA in self._handles

    def _read_wstring(self, fn, handle: int) -> str:
        buf = ctypes.create_unicode_buffer(128)
        if fn(handle, ctypes.byref(buf), ctypes.sizeof(buf)):
            return buf.value.strip()
        return ""

    def open(self) -> None:
        if sys.platform != "win32":
            raise HidTransportError("WindowsHidTransport requires Windows")
        self.close()
        setupapi, hid, k32 = _init_win32_apis()
        self._apis = (setupapi, hid, k32)

        guid = _GUID()
        hid.HidD_GetHidGuid(ctypes.byref(guid))
        # DIGCF_PRESENT (0x02) | DIGCF_DEVICEINTERFACE (0x10)
        hdev = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)
        if not hdev or hdev == _INVALID_HANDLE_VALUE:
            raise HidTransportError(f"SetupDiGetClassDevsW failed (err={ctypes.get_last_error()})")

        ifdata = _SP_DEVICE_INTERFACE_DATA()
        ifdata.cbSize = ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA)
        detail_header_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6

        report_map = {
            CMD_REPORT_LEN: REPORT_CMD,
            DATA_REPORT_LEN: REPORT_DATA,
            DIRECT_REPORT_LEN: REPORT_DIRECT,
        }

        try:
            idx = 0
            while setupapi.SetupDiEnumDeviceInterfaces(
                hdev, None, ctypes.byref(guid), idx, ctypes.byref(ifdata)
            ):
                idx += 1
                req = wintypes.DWORD(0)
                setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(ifdata), None, 0, ctypes.byref(req), None
                )
                if req.value == 0:
                    continue
                buf = (ctypes.c_ubyte * req.value)()
                ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = detail_header_size
                if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(ifdata), buf, req, None, None
                ):
                    continue
                dev_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)

                # GENERIC_READ | GENERIC_WRITE = 0xC0000000, FILE_SHARE_READ | WRITE = 3, OPEN_EXISTING = 3
                handle = k32.CreateFileW(dev_path, 0xC0000000, 3, None, 3, 0, None)
                if not handle or handle == _INVALID_HANDLE_VALUE:
                    # Retry with 0 access (query metadata/feature reports in case exclusive input opened elsewhere)
                    handle = k32.CreateFileW(dev_path, 0, 3, None, 3, 0, None)
                if not handle or handle == _INVALID_HANDLE_VALUE:
                    continue

                keep = False
                try:
                    attr = _HIDD_ATTRIBUTES(Size=ctypes.sizeof(_HIDD_ATTRIBUTES))
                    if hid.HidD_GetAttributes(handle, ctypes.byref(attr)):
                        if attr.VendorID == self.vid and attr.ProductID == self.pid:
                            pp = ctypes.c_void_p()
                            if hid.HidD_GetPreparsedData(handle, ctypes.byref(pp)):
                                try:
                                    caps = _HIDP_CAPS()
                                    if hid.HidP_GetCaps(pp, ctypes.byref(caps)) >= 0:
                                        if caps.UsagePage == USAGE_PAGE and caps.Usage == USAGE:
                                            rep_id = report_map.get(caps.FeatureReportByteLength)
                                            if rep_id is not None and rep_id not in self._handles:
                                                self._handles[rep_id] = handle
                                                self._lengths[rep_id] = caps.FeatureReportByteLength
                                                self._paths[rep_id] = dev_path
                                                keep = True
                                                if not self._info:
                                                    self._info = {
                                                        "backend": "windows-hid",
                                                        "vid": f"0x{attr.VendorID:04X}",
                                                        "pid": f"0x{attr.ProductID:04X}",
                                                        "version": f"0x{attr.VersionNumber:04X}",
                                                        "manufacturer": self._read_wstring(hid.HidD_GetManufacturerString, handle) or "BY Tech",
                                                        "product": self._read_wstring(hid.HidD_GetProductString, handle) or "Redragon K668",
                                                        "serial": self._read_wstring(hid.HidD_GetSerialNumberString, handle),
                                                    }
                                finally:
                                    hid.HidD_FreePreparsedData(pp)
                finally:
                    if not keep:
                        k32.CloseHandle(handle)
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hdev)

        if not self.is_open:
            self.close()
            raise HidTransportError(
                f"Redragon K668 HID vendor interfaces (VID=0x{self.vid:04X}, PID=0x{self.pid:04X}, "
                f"UsagePage=0x{USAGE_PAGE:04X}) not found or busy. Ensure keyboard is plugged in via USB."
            )

        self._info["endpoints"] = {
            f"0x{rid:02X}": {"length": self._lengths[rid], "path": self._paths[rid]}
            for rid in sorted(self._handles)
        }

    def close(self) -> None:
        if self._apis is not None:
            _, _, k32 = self._apis
            for handle in self._handles.values():
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
        self._handles.clear()
        self._lengths.clear()
        self._paths.clear()

    def device_info(self) -> Dict[str, Any]:
        return dict(self._info)

    def set_feature(self, report_id: int, data: bytes) -> None:
        if not self.is_open or self._apis is None:
            raise HidTransportError("HID device is not open")
        _, hid, _ = self._apis
        handle = self._handles.get(report_id)
        if handle is None:
            raise HidTransportError(f"Endpoint for Feature report 0x{report_id:02X} not available")
        expected_len = self._lengths[report_id]
        if len(data) != expected_len:
            if len(data) < expected_len:
                data = data + b"\x00" * (expected_len - len(data))
            else:
                data = data[:expected_len]
        buf = (ctypes.c_ubyte * expected_len).from_buffer_copy(data)
        ok = hid.HidD_SetFeature(handle, ctypes.byref(buf), expected_len)
        if not ok:
            err = ctypes.get_last_error()
            raise HidTransportError(f"HidD_SetFeature(0x{report_id:02X}, {expected_len}B) failed (winerr={err})")

    def get_feature(self, report_id: int, length: int) -> bytes:
        if not self.is_open or self._apis is None:
            raise HidTransportError("HID device is not open")
        _, hid, _ = self._apis
        handle = self._handles.get(report_id)
        if handle is None:
            raise HidTransportError(f"Endpoint for Feature report 0x{report_id:02X} not available")
        req_len = max(length, self._lengths[report_id])
        buf = (ctypes.c_ubyte * req_len)()
        buf[0] = report_id & 0xFF
        ok = hid.HidD_GetFeature(handle, ctypes.byref(buf), req_len)
        if not ok:
            err = ctypes.get_last_error()
            raise HidTransportError(f"HidD_GetFeature(0x{report_id:02X}, {req_len}B) failed (winerr={err})")
        return bytes(buf[:length])


# ---------------------------------------------------------------------------
# Linux hidraw + sysfs HID Report Descriptor Parser
# ---------------------------------------------------------------------------

def parse_hid_feature_report_ids(descriptor: bytes) -> Tuple[int, Dict[int, int]]:
    """
    Parse a USB HID report descriptor to extract top-level UsagePage and {feature_report_id: byte_len}.
    Returns (first_usage_page, {report_id: total_bytes_including_id}).
    """
    usage_page = 0
    first_usage_page = 0
    report_size = 0
    report_count = 0
    report_id = 0
    feat_bits: Dict[int, int] = {}

    i = 0
    n = len(descriptor)
    while i < n:
        b = descriptor[i]
        if b == 0xFE:  # Long item
            if i + 2 >= n:
                break
            dlen = descriptor[i + 1]
            i += 3 + dlen
            continue
        size_code = b & 0x03
        dlen = 4 if size_code == 3 else size_code
        tag = (b >> 4) & 0x0F
        itype = (b >> 2) & 0x03
        if i + 1 + dlen > n:
            break
        val = int.from_bytes(descriptor[i + 1 : i + 1 + dlen], "little") if dlen else 0

        if itype == 1:  # Global
            if tag == 0x00:
                usage_page = val
                if first_usage_page == 0:
                    first_usage_page = val
            elif tag == 0x07:
                report_size = val
            elif tag == 0x08:
                report_id = val
            elif tag == 0x09:
                report_count = val
        elif itype == 0:  # Main
            if tag == 0x0B:  # Feature
                rid = report_id if report_id else 0
                feat_bits[rid] = feat_bits.get(rid, 0) + report_size * report_count
        i += 1 + dlen

    feat_bytes = {
        rid: ((bits + 7) // 8) + (1 if rid != 0 else 0)
        for rid, bits in feat_bits.items()
    }
    return first_usage_page, feat_bytes


class LinuxHidTransport(K668Transport):
    """Linux hidraw HIDIOCSFEATURE/HIDIOCGFEATURE transport with sysfs discovery."""

    def __init__(self, vid: int = VID, pid: int = PID) -> None:
        self.vid = vid
        self.pid = pid
        self._fds: Dict[int, int] = {}
        self._lengths: Dict[int, int] = {}
        self._paths: Dict[int, str] = {}
        self._info: Dict[str, Any] = {}

    @property
    def is_open(self) -> bool:
        return REPORT_CMD in self._fds and REPORT_DATA in self._fds

    @staticmethod
    def _hidiocsfeature(length: int) -> int:
        # _IOWR('H', 0x06, len)
        return 0xC0004806 | ((length & 0x3FFF) << 16)

    @staticmethod
    def _hidiocgfeature(length: int) -> int:
        # _IOWR('H', 0x07, len)
        return 0xC0004807 | ((length & 0x3FFF) << 16)

    def open(self) -> None:
        if sys.platform == "win32":
            raise HidTransportError("LinuxHidTransport requires Linux")
        self.close()
        sys_hidraw = Path("/sys/class/hidraw")
        if not sys_hidraw.exists():
            raise HidTransportError("/sys/class/hidraw not found")

        for entry in sorted(sys_hidraw.iterdir()):
            uevent_p = entry / "device" / "uevent"
            desc_p = entry / "device" / "report_descriptor"
            if not (uevent_p.exists() and desc_p.exists()):
                continue
            uevent = uevent_p.read_text(errors="ignore")
            hid_id = ""
            hid_name = ""
            for line in uevent.splitlines():
                if line.startswith("HID_ID="):
                    hid_id = line.split("=", 1)[1].strip()
                elif line.startswith("HID_NAME="):
                    hid_name = line.split("=", 1)[1].strip()
            parts = hid_id.split(":")
            if len(parts) != 3:
                continue
            try:
                vid = int(parts[1], 16)
                pid = int(parts[2], 16)
            except ValueError:
                continue
            if vid != self.vid or pid != self.pid:
                continue

            usage_page, feat = parse_hid_feature_report_ids(desc_p.read_bytes())
            if usage_page != USAGE_PAGE:
                continue
            dev_node = f"/dev/{entry.name}"
            for rid in (REPORT_CMD, REPORT_DATA, REPORT_DIRECT):
                if rid in feat and rid not in self._fds:
                    try:
                        fd = os.open(dev_node, os.O_RDWR | os.O_NONBLOCK)
                    except PermissionError as exc:
                        self.close()
                        raise HidTransportError(
                            f"Permission denied opening {dev_node}. Install linux/99-redragon-k668.rules "
                            "to /etc/udev/rules.d/ and reload udev."
                        ) from exc
                    self._fds[rid] = fd
                    self._lengths[rid] = feat[rid]
                    self._paths[rid] = dev_node
                    if not self._info:
                        self._info = {
                            "backend": "linux-hidraw",
                            "vid": f"0x{vid:04X}",
                            "pid": f"0x{pid:04X}",
                            "product": hid_name or "Redragon K668",
                            "manufacturer": "BY Tech",
                        }

        if not self.is_open:
            self.close()
            raise HidTransportError(
                f"Redragon K668 hidraw interfaces (VID=0x{self.vid:04X}, PID=0x{self.pid:04X}) not found."
            )

        self._info["endpoints"] = {
            f"0x{rid:02X}": {"length": self._lengths[rid], "path": self._paths[rid]}
            for rid in sorted(self._fds)
        }

    def close(self) -> None:
        for fd in self._fds.values():
            try:
                os.close(fd)
            except Exception:
                pass
        self._fds.clear()
        self._lengths.clear()
        self._paths.clear()

    def device_info(self) -> Dict[str, Any]:
        return dict(self._info)

    def set_feature(self, report_id: int, data: bytes) -> None:
        import fcntl
        fd = self._fds.get(report_id)
        if fd is None:
            raise HidTransportError(f"hidraw node for report 0x{report_id:02X} not open")
        expected = self._lengths.get(report_id, len(data))
        payload = bytearray(expected)
        n = min(len(data), expected)
        payload[:n] = data[:n]
        fcntl.ioctl(fd, self._hidiocsfeature(expected), payload, True)

    def get_feature(self, report_id: int, length: int) -> bytes:
        import fcntl
        fd = self._fds.get(report_id)
        if fd is None:
            raise HidTransportError(f"hidraw node for report 0x{report_id:02X} not open")
        req_len = max(length, self._lengths.get(report_id, length))
        buf = bytearray(req_len)
        buf[0] = report_id & 0xFF
        fcntl.ioctl(fd, self._hidiocgfeature(req_len), buf, True)
        return bytes(buf[:length])


# ---------------------------------------------------------------------------
# macOS IOKit (IOHIDManager / IOHIDDevice) + optional hidapi fallback Transport
# ---------------------------------------------------------------------------

class MacOSHidTransport(K668Transport):
    """
    macOS HID Feature transport using CoreFoundation + IOKit IOHIDManager via ctypes
    (with optional `hid` / hidapi fallback if IOKit requires non-exclusive fallback).
    """

    def __init__(self, vid: int = VID, pid: int = PID) -> None:
        self.vid = vid
        self.pid = pid
        self._devices: Dict[int, Any] = {}   # report_id -> IOHIDDeviceRef or hid.device
        self._lengths: Dict[int, int] = {}
        self._mode: str = "iokit"
        self._mgr: Any = None
        self._cf: Any = None
        self._io: Any = None
        self._info: Dict[str, Any] = {}

    @property
    def is_open(self) -> bool:
        return REPORT_CMD in self._devices and REPORT_DATA in self._devices

    def _init_frameworks(self):
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")

        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFSetGetCount.argtypes = [ctypes.c_void_p]
        cf.CFSetGetCount.restype = ctypes.c_long
        cf.CFSetGetValues.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        cf.CFSetGetValues.restype = None
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        io.IOHIDManagerCreate.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        io.IOHIDManagerCreate.restype = ctypes.c_void_p
        io.IOHIDManagerSetDeviceMatching.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        io.IOHIDManagerSetDeviceMatching.restype = None
        io.IOHIDManagerOpen.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        io.IOHIDManagerOpen.restype = ctypes.c_int32
        io.IOHIDManagerClose.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        io.IOHIDManagerClose.restype = ctypes.c_int32
        io.IOHIDManagerCopyDevices.argtypes = [ctypes.c_void_p]
        io.IOHIDManagerCopyDevices.restype = ctypes.c_void_p
        io.IOHIDDeviceGetProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        io.IOHIDDeviceGetProperty.restype = ctypes.c_void_p
        io.IOHIDDeviceOpen.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        io.IOHIDDeviceOpen.restype = ctypes.c_int32
        io.IOHIDDeviceClose.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        io.IOHIDDeviceClose.restype = ctypes.c_int32
        io.IOHIDDeviceSetReport.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_long, ctypes.c_void_p, ctypes.c_long]
        io.IOHIDDeviceSetReport.restype = ctypes.c_int32
        io.IOHIDDeviceGetReport.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)]
        io.IOHIDDeviceGetReport.restype = ctypes.c_int32
        return cf, io

    def _cfstr(self, text: str) -> ctypes.c_void_p:
        return self._cf.CFStringCreateWithCString(None, text.encode("utf-8"), 0x08000100)  # kCFStringEncodingUTF8

    def _get_int_prop(self, dev: ctypes.c_void_p, key: str) -> int:
        k = self._cfstr(key)
        try:
            ref = self._io.IOHIDDeviceGetProperty(dev, k)
            if not ref:
                return 0
            val = ctypes.c_long(0)
            self._cf.CFNumberGetValue(ref, 4, ctypes.byref(val))  # kCFNumberSInt64Type=4
            return int(val.value)
        finally:
            self._cf.CFRelease(k)

    def _get_str_prop(self, dev: ctypes.c_void_p, key: str) -> str:
        k = self._cfstr(key)
        try:
            ref = self._io.IOHIDDeviceGetProperty(dev, k)
            if not ref:
                return ""
            buf = ctypes.create_string_buffer(256)
            if self._cf.CFStringGetCString(ref, buf, 256, 0x08000100):
                return buf.value.decode("utf-8", errors="ignore").strip()
            return ""
        finally:
            self._cf.CFRelease(k)

    def open(self) -> None:
        if sys.platform != "darwin":
            raise HidTransportError("MacOSHidTransport requires macOS")
        self.close()
        report_map = {
            CMD_REPORT_LEN: REPORT_CMD,
            DATA_REPORT_LEN: REPORT_DATA,
            DIRECT_REPORT_LEN: REPORT_DIRECT,
        }

        try:
            self._cf, self._io = self._init_frameworks()
            self._mgr = self._io.IOHIDManagerCreate(None, 0)
            self._io.IOHIDManagerSetDeviceMatching(self._mgr, None)
            self._io.IOHIDManagerOpen(self._mgr, 0)
            dev_set = self._io.IOHIDManagerCopyDevices(self._mgr)
            if dev_set:
                try:
                    cnt = self._cf.CFSetGetCount(dev_set)
                    arr = (ctypes.c_void_p * max(cnt, 1))()
                    self._cf.CFSetGetValues(dev_set, arr)
                    for i in range(cnt):
                        dev = arr[i]
                        vid = self._get_int_prop(dev, "VendorID")
                        pid = self._get_int_prop(dev, "ProductID")
                        up = self._get_int_prop(dev, "PrimaryUsagePage")
                        us = self._get_int_prop(dev, "PrimaryUsage")
                        max_feat = self._get_int_prop(dev, "MaxFeatureReportSize")
                        if vid == self.vid and pid == self.pid and up == USAGE_PAGE and us == USAGE:
                            rid = report_map.get(max_feat)
                            if rid is not None and rid not in self._devices:
                                kr = self._io.IOHIDDeviceOpen(dev, 0)
                                if kr == 0:
                                    self._devices[rid] = dev
                                    self._lengths[rid] = max_feat
                                    if not self._info:
                                        self._info = {
                                            "backend": "macos-iokit",
                                            "vid": f"0x{vid:04X}",
                                            "pid": f"0x{pid:04X}",
                                            "manufacturer": self._get_str_prop(dev, "Manufacturer") or "BY Tech",
                                            "product": self._get_str_prop(dev, "Product") or "Redragon K668",
                                            "serial": self._get_str_prop(dev, "SerialNumber"),
                                        }
                finally:
                    self._cf.CFRelease(dev_set)
        except Exception:
            self.close()

        # Optional hidapi fallback if available on macOS and IOKit didn't find all endpoints
        if not self.is_open:
            try:
                import hid  # type: ignore
                self.close()
                self._mode = "hidapi"
                for dinfo in hid.enumerate(self.vid, self.pid):
                    if dinfo.get("usage_page") == USAGE_PAGE and dinfo.get("usage") == USAGE:
                        h = hid.device()
                        h.open_path(dinfo["path"])
                        # Probe by descriptor/report id trial
                        for rid, rlen in ((REPORT_CMD, CMD_REPORT_LEN), (REPORT_DATA, DATA_REPORT_LEN), (REPORT_DIRECT, DIRECT_REPORT_LEN)):
                            if rid in self._devices:
                                continue
                            try:
                                res = h.get_feature_report(rid, rlen)
                                if res:
                                    self._devices[rid] = h
                                    self._lengths[rid] = rlen
                                    if not self._info:
                                        self._info = {
                                            "backend": "macos-hidapi",
                                            "vid": f"0x{self.vid:04X}",
                                            "pid": f"0x{self.pid:04X}",
                                            "manufacturer": dinfo.get("manufacturer_string") or "BY Tech",
                                            "product": dinfo.get("product_string") or "Redragon K668",
                                            "serial": dinfo.get("serial_number") or "",
                                        }
                                    break
                            except Exception:
                                continue
                        else:
                            h.close()
            except ImportError:
                pass

        if not self.is_open:
            self.close()
            raise HidTransportError(
                f"Redragon K668 macOS HID interfaces (VID=0x{self.vid:04X}, PID=0x{self.pid:04X}) not found "
                "or Input Monitoring permission required in System Settings -> Privacy & Security."
            )
        self._info["endpoints"] = {
            f"0x{rid:02X}": {"length": self._lengths[rid]}
            for rid in sorted(self._devices)
        }

    def close(self) -> None:
        if self._mode == "hidapi":
            for dev in self._devices.values():
                try:
                    dev.close()
                except Exception:
                    pass
        else:
            if self._io is not None:
                for dev in self._devices.values():
                    try:
                        self._io.IOHIDDeviceClose(dev, 0)
                    except Exception:
                        pass
                if self._mgr is not None:
                    try:
                        self._io.IOHIDManagerClose(self._mgr, 0)
                        self._cf.CFRelease(self._mgr)
                    except Exception:
                        pass
        self._devices.clear()
        self._lengths.clear()
        self._mgr = None
        self._mode = "iokit"

    def device_info(self) -> Dict[str, Any]:
        return dict(self._info)

    def set_feature(self, report_id: int, data: bytes) -> None:
        dev = self._devices.get(report_id)
        if dev is None:
            raise HidTransportError(f"macOS HID endpoint 0x{report_id:02X} not available")
        expected = self._lengths[report_id]
        padded = data[:expected] if len(data) >= expected else (data + b"\x00" * (expected - len(data)))
        if self._mode == "hidapi":
            dev.send_feature_report(list(padded))
            return
        buf = (ctypes.c_ubyte * expected).from_buffer_copy(padded)
        kr = self._io.IOHIDDeviceSetReport(dev, 2, report_id, ctypes.byref(buf), expected)
        if kr != 0:
            raise HidTransportError(f"IOHIDDeviceSetReport(0x{report_id:02X}) failed (IOReturn=0x{kr & 0xFFFFFFFF:08X})")

    def get_feature(self, report_id: int, length: int) -> bytes:
        dev = self._devices.get(report_id)
        if dev is None:
            raise HidTransportError(f"macOS HID endpoint 0x{report_id:02X} not available")
        req_len = max(length, self._lengths[report_id])
        if self._mode == "hidapi":
            return bytes(dev.get_feature_report(report_id, req_len))[:length]
        buf = (ctypes.c_ubyte * req_len)()
        buf[0] = report_id & 0xFF
        out_len = ctypes.c_long(req_len)
        kr = self._io.IOHIDDeviceGetReport(dev, 2, report_id, ctypes.byref(buf), ctypes.byref(out_len))
        if kr != 0:
            raise HidTransportError(f"IOHIDDeviceGetReport(0x{report_id:02X}) failed (IOReturn=0x{kr & 0xFFFFFFFF:08X})")
        return bytes(buf[:length])


# ---------------------------------------------------------------------------
# In-Memory Simulated K668 Transport (for tests & offline development)
# ---------------------------------------------------------------------------

def _default_mock_general_payload() -> bytearray:
    p = bytearray(DATA_PAYLOAD_LEN)
    p[GENERAL_MAGIC_OFFSET : GENERAL_MAGIC_OFFSET + 2] = GENERAL_MAGIC
    p[8:11] = bytes((0x03, 0x03, 0x03))
    p[12] = 0x00     # normal mode active
    p[13] = 0x01     # Static
    p[14] = 0x20
    p[15] = 0x01
    p[22:30] = bytes.fromhex("040400020000ffff")
    for idx in range(30, 90, 2):
        p[idx] = 0x07
        p[idx + 1] = 0x44
    # Mirror copy as observed at payload[129:] on live hardware
    p[129:252] = p[6:129]
    p[252:254] = GENERAL_MAGIC
    return p


def _default_mock_palette_payload() -> bytearray:
    p = bytearray(DATA_PAYLOAD_LEN)
    row_bytes = bytearray()
    for c in DEFAULT_PALETTE:
        row_bytes.extend(((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF))
    for m_idx in range(25):
        off = m_idx * 21
        p[off : off + 21] = row_bytes
    return p


def _default_mock_keymap_payload() -> bytearray:
    matrix = [0] * MATRIX_ENTRIES
    # Populate factory defaults from K668_KEYS
    for k in K668_KEYS:
        matrix[k.matrix_idx] = k.default_code

    # Mirror live hardware Type-2 indirection slots (Esc, F1..F12, LWin, Space, Ins, Del, Arrows, etc.)
    ind_specs = [
        (12, 0, 0x04000070), (18, 1, 0x0400006F), (24, 2, 0x8A010004), (30, 3, 0x92010004),
        (36, 4, 0x94010004), (42, 5, 0x83010004), (48, 6, 0xB6000004), (54, 7, 0xCD000004),
        (60, 8, 0xB5000004), (66, 9, 0xE2000004), (72, 10, 0xEA000004), (78, 11, 0xE9000004),
        (11, 12, 0x0100000E), (91, 14, 0x0400000E), (0, 15, 0x0500000E),
        (94, 16, 0x0200000D), (95, 17, 0x0100000D), (89, 18, 0x0100000C), (101, 19, 0x0200000C),
        (85, 43, 0x0300000B), (86, 44, 0x03000012), (84, 45, 0x1700000E), (90, 46, 0x1900000E),
        (96, 47, 0x0800000E), (35, 31, 0x1600000E),
    ]
    for mtx_idx, slot, fn_val in ind_specs:
        norm_val = matrix[mtx_idx]
        matrix[mtx_idx] = (slot << 24) | 0x02
        matrix[NORMAL_LAYER_BASE + slot] = norm_val
        matrix[FN_LAYER_BASE + slot] = fn_val

    return bytearray(encode_keymap_block(matrix))


def _default_mock_led_c0_payload() -> bytearray:
    p = bytearray(DATA_PAYLOAD_LEN)
    # Reproduce non-zero firmware tail bytes observed at 866..960 in 0xC0 so preservation tests catch regressions
    tail = b"\xAA\x55\x10\x20\x30\x40\xDE\xAD\xBE\xEF" * 8
    p[866 : 866 + len(tail)] = tail
    return p


class MockHidTransport(K668Transport):
    """Stateful simulated Redragon K668 HID device mirroring real flash blocks."""

    def __init__(self) -> None:
        self._open = False
        self._pending_cmd: Tuple[int, int] = (CMD_GENERAL_READ, ADDR_GENERAL)
        self.blocks: Dict[int, bytearray] = {
            ADDR_GENERAL: _default_mock_general_payload(),
            ADDR_PALETTE: _default_mock_palette_payload(),
            ADDR_CUSTOM_LED_12: bytearray(DATA_PAYLOAD_LEN),
            ADDR_CUSTOM_LED_34: _default_mock_led_c0_payload(),
            ADDR_KEYMAP: _default_mock_keymap_payload(),
        }
        self.password = bytes((0x05, 0x01, 0x02, 0x00, 0x00, 0x00))
        self.direct_frames: List[bytes] = []
        self.write_log: List[Tuple[int, int, int, int]] = []  # (report_id, cmd, addr, len_byte)

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def is_mock(self) -> bool:
        return True

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def device_info(self) -> Dict[str, Any]:
        return {
            "backend": "mock",
            "vid": f"0x{VID:04X}",
            "pid": f"0x{PID:04X}",
            "version": "0x0105",
            "manufacturer": "BY Tech (Simulated)",
            "product": "Redragon K668 Trundle [Mock]",
            "serial": "MOCK-K668-0049",
            "endpoints": {
                "0x05": {"length": CMD_REPORT_LEN, "path": "mock://col05"},
                "0x06": {"length": DATA_REPORT_LEN, "path": "mock://col06"},
                "0x08": {"length": DIRECT_REPORT_LEN, "path": "mock://col08"},
            },
        }

    def set_feature(self, report_id: int, data: bytes) -> None:
        if not self._open:
            raise HidTransportError("Mock device is closed")
        if report_id == REPORT_CMD:
            cmd = data[1] if len(data) > 1 else 0
            addr = data[2] if len(data) > 2 else 0
            self._pending_cmd = (cmd, addr)
        elif report_id == REPORT_DATA:
            cmd = data[1]
            addr = data[2]
            len_byte = data[4]
            payload = extract_data_payload(data)
            self.write_log.append((report_id, cmd, addr, len_byte))
            if addr not in self.blocks:
                raise HidTransportError(f"Unsupported mock flash block 0x{addr:02X}")
            self.blocks[addr] = bytearray(payload)
        elif report_id == REPORT_DIRECT:
            if len(data) != DIRECT_REPORT_LEN:
                raise HidTransportError(f"Invalid direct frame size {len(data)}")
            self.direct_frames.append(bytes(data))
        else:
            raise HidTransportError(f"Unknown report_id 0x{report_id:02X}")

    def get_feature(self, report_id: int, length: int) -> bytes:
        if not self._open:
            raise HidTransportError("Mock device is closed")
        if report_id == REPORT_CMD:
            return self.password[:length]
        if report_id == REPORT_DATA:
            cmd, addr = self._pending_cmd
            if addr not in self.blocks:
                raise HidTransportError(f"Unknown mock flash address 0x{addr:02X}")
            echo_cmd = cmd & 0x7F if (cmd & 0x80) else cmd
            header = bytes((REPORT_DATA, echo_cmd, addr, 0, 0, 0, 0, 0))
            full = header + bytes(self.blocks[addr])
            return full[:length]
        raise HidTransportError(f"Unsupported GetFeature report 0x{report_id:02X}")


def create_transport(prefer_mock: bool = False) -> K668Transport:
    """Create platform-appropriate transport without opening it yet."""
    if prefer_mock:
        return MockHidTransport()
    if sys.platform == "win32":
        return WindowsHidTransport()
    if sys.platform == "darwin":
        return MacOSHidTransport()
    return LinuxHidTransport()


# ---------------------------------------------------------------------------
# High-Level Safe Controller (Auto Backup + Read-Modify-Write + Verification)
# ---------------------------------------------------------------------------

class K668Device:
    """High-level thread-safe controller for the Redragon K668 keyboard."""

    def __init__(
        self,
        transport: Optional[K668Transport] = None,
        backup_dir: Optional[Path] = None,
        fast_timing: bool = False,
    ) -> None:
        self.transport: K668Transport = transport or create_transport()
        self.backup_dir: Path = backup_dir or (get_config_dir() / "backups")
        self._lock = threading.RLock()
        self._coalescer = FrameCoalescer()
        self._session_backed_up = False
        self._read_delay = 0.0 if (fast_timing or self.transport.is_mock) else 0.030
        self._write_delay = 0.0 if (fast_timing or self.transport.is_mock) else 0.050

    def open(self) -> None:
        with self._lock:
            self.transport.open()

    def close(self) -> None:
        with self._lock:
            self.transport.close()

    @property
    def is_open(self) -> bool:
        return self.transport.is_open

    def __enter__(self) -> "K668Device":
        self.open()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _read_block_raw(self, cmd: int, addr: int) -> bytes:
        with self._lock:
            self.transport.set_feature(REPORT_CMD, build_cmd_report(cmd, addr))
            if self._read_delay > 0:
                time.sleep(self._read_delay)
            raw = self.transport.get_feature(REPORT_DATA, DATA_REPORT_LEN)
            if len(raw) < DATA_HEADER_LEN or raw[0] != REPORT_DATA:
                raise HidTransportError(f"Malformed 0x{addr:02X} response header: {raw[:8].hex()}")
            # Hardware responds with (cmd & 0x7F) or exact cmd or 0
            expected_echo = cmd & 0x7F
            if raw[1] not in (cmd, expected_echo, 0):
                raise HidTransportError(
                    f"Unexpected command echo 0x{raw[1]:02X} reading 0x{addr:02X} (expected 0x{cmd:02X}/0x{expected_echo:02X})"
                )
            return extract_data_payload(raw)

    def _write_block_raw(self, cmd: int, addr: int, len_byte: int, payload: bytes, verify: bool = True) -> None:
        with self._lock:
            self.ensure_session_backup()
            pkt = build_data_write_report(cmd, addr, len_byte, payload)
            self.transport.set_feature(REPORT_DATA, pkt)
            if self._write_delay > 0:
                time.sleep(self._write_delay)
            if verify:
                read_cmd = cmd | 0x80
                readback = self._read_block_raw(read_cmd, addr)
                if readback != payload:
                    # Wait once more and retry verification in case flash commit took >50ms
                    if self._write_delay > 0:
                        time.sleep(self._write_delay)
                    readback = self._read_block_raw(read_cmd, addr)
                    if addr == ADDR_GENERAL:
                        # Firmware may only persist the active header + pairs region (0..0xFE)
                        if readback[:0x5A] != payload[:0x5A]:
                            raise HidTransportError(f"Readback mismatch on block 0x{addr:02X}")
                    elif addr in (ADDR_CUSTOM_LED_12, ADDR_CUSTOM_LED_34):
                        if readback[:756] != payload[:756]:
                            raise HidTransportError(f"Readback mismatch on custom LED block 0x{addr:02X}")
                    elif readback != payload:
                        raise HidTransportError(f"Readback mismatch on block 0x{addr:02X}")

    def read_password(self) -> bytes:
        with self._lock:
            self.transport.set_feature(REPORT_CMD, build_cmd_report(CMD_PASSWORD_READ, 0))
            if self._read_delay > 0:
                time.sleep(self._read_delay)
            return self.transport.get_feature(REPORT_CMD, CMD_REPORT_LEN)

    def read_general_payload(self) -> bytes:
        return self._read_block_raw(CMD_GENERAL_READ, ADDR_GENERAL)

    def read_general(self) -> GeneralConfig:
        return decode_general_block(self.read_general_payload())

    def read_palette_payload(self) -> bytes:
        return self._read_block_raw(CMD_PALETTE_READ, ADDR_PALETTE)

    def read_palettes(self) -> Dict[int, List[int]]:
        return decode_palette_block(self.read_palette_payload())

    def read_keymap(self) -> List[int]:
        return decode_keymap_block(self._read_block_raw(CMD_KEYMAP_READ, ADDR_KEYMAP))

    def read_custom_led_preset(self, preset_index: int) -> Dict[int, int]:
        """Read hardware custom preset 1..4 (1-2 from 0xBC, 3-4 from 0xC0)."""
        if preset_index not in (1, 2, 3, 4):
            raise ValueError("Custom preset index must be 1..4")
        addr = ADDR_CUSTOM_LED_12 if preset_index <= 2 else ADDR_CUSTOM_LED_34
        slot = (preset_index - 1) % 2
        payload = self._read_block_raw(CMD_CUSTOM_LED_READ, addr)
        return decode_custom_led_preset(payload, slot)

    def read_full_state(self) -> Dict[str, Any]:
        """Read complete hardware configuration state safely (no writes)."""
        with self._lock:
            pw = self.read_password()
            general = self.read_general()
            palettes = self.read_palettes()
            matrix = self.read_keymap()
            custom_presets = {
                idx: {str(mtx): f"#{rgb:06X}" for mtx, rgb in self.read_custom_led_preset(idx).items() if rgb}
                for idx in (1, 2, 3, 4)
            }
            keys_state = []
            for k in K668_KEYS:
                norm_code, slot = read_key_binding(matrix, k.matrix_idx, "normal")
                fn_code, _ = read_key_binding(matrix, k.matrix_idx, "fn")
                keys_state.append({
                    "id": k.id,
                    "label": k.label,
                    "x": k.x,
                    "y": k.y,
                    "w": k.w,
                    "h": k.h,
                    "row": k.row,
                    "col": k.col,
                    "matrix_idx": k.matrix_idx,
                    "led_idx": k.led_idx,
                    "indirection_slot": slot,
                    "normal": KFunc.decode(norm_code).to_dict(),
                    "fn": KFunc.decode(fn_code).to_dict() if slot is not None else None,
                    "default_code": k.default_code,
                    "default_hex": f"0x{k.default_code:08X}",
                })

            return {
                "device": self.transport.device_info(),
                "password_hex": pw.hex(),
                "lighting": general.to_dict(),
                "palettes": {str(hw): [f"#{c:06X}" for c in cols] for hw, cols in palettes.items()},
                "custom_presets": custom_presets,
                "keys": keys_state,
                "fn_slots": fn_slot_summary(matrix),
                "direct_stats": {
                    "submitted": self._coalescer.frames_submitted,
                    "sent": self._coalescer.frames_sent,
                    "coalesced": self._coalescer.frames_coalesced,
                    "deduped": self._coalescer.frames_deduped,
                },
            }

    # --- Safety Backup & Restore ---

    def create_backup(self, tag: str = "manual") -> Path:
        """Capture all 5 firmware flash blocks to a timestamped JSON snapshot."""
        with self._lock:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            blocks = {
                f"0x{ADDR_GENERAL:02X}": self._read_block_raw(CMD_GENERAL_READ, ADDR_GENERAL).hex(),
                f"0x{ADDR_PALETTE:02X}": self._read_block_raw(CMD_PALETTE_READ, ADDR_PALETTE).hex(),
                f"0x{ADDR_CUSTOM_LED_12:02X}": self._read_block_raw(CMD_CUSTOM_LED_READ, ADDR_CUSTOM_LED_12).hex(),
                f"0x{ADDR_CUSTOM_LED_34:02X}": self._read_block_raw(CMD_CUSTOM_LED_READ, ADDR_CUSTOM_LED_34).hex(),
                f"0x{ADDR_KEYMAP:02X}": self._read_block_raw(CMD_KEYMAP_READ, ADDR_KEYMAP).hex(),
            }
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            safe_tag = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)
            path = self.backup_dir / f"k668-backup-{stamp}-{safe_tag}.json"
            doc = {
                "schema": 1,
                "created_utc": stamp,
                "tag": tag,
                "device": self.transport.device_info(),
                "blocks": blocks,
            }
            path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            self._session_backed_up = True
            return path

    def ensure_session_backup(self) -> Optional[Path]:
        if self._session_backed_up:
            return None
        return self.create_backup("auto-prewrite")

    def list_backups(self) -> List[Dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        out = []
        for p in sorted(self.backup_dir.glob("k668-backup-*.json"), reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                out.append({
                    "name": p.name,
                    "path": str(p),
                    "created_utc": data.get("created_utc", ""),
                    "tag": data.get("tag", ""),
                })
            except Exception:
                continue
        return out

    def restore_backup(self, backup_path: Path | str) -> None:
        """Restore all firmware flash blocks from a snapshot created by `create_backup`."""
        p = Path(backup_path)
        data = json.loads(p.read_text(encoding="utf-8"))
        blocks = data.get("blocks", {})
        with self._lock:
            self._session_backed_up = True  # avoid looping auto-backup during restore
            if f"0x{ADDR_KEYMAP:02X}" in blocks:
                km = bytes.fromhex(blocks[f"0x{ADDR_KEYMAP:02X}"])
                self._write_block_raw(CMD_KEYMAP_WRITE, ADDR_KEYMAP, 0x40, km, verify=True)
            if f"0x{ADDR_PALETTE:02X}" in blocks:
                pal = bytes.fromhex(blocks[f"0x{ADDR_PALETTE:02X}"])
                self._write_block_raw(CMD_PALETTE_WRITE, ADDR_PALETTE, 0x40, pal, verify=True)
            if f"0x{ADDR_CUSTOM_LED_12:02X}" in blocks:
                l12 = bytes.fromhex(blocks[f"0x{ADDR_CUSTOM_LED_12:02X}"])
                self._write_block_raw(CMD_CUSTOM_LED_WRITE, ADDR_CUSTOM_LED_12, 0x40, l12, verify=True)
            if f"0x{ADDR_CUSTOM_LED_34:02X}" in blocks:
                l34 = bytes.fromhex(blocks[f"0x{ADDR_CUSTOM_LED_34:02X}"])
                self._write_block_raw(CMD_CUSTOM_LED_WRITE, ADDR_CUSTOM_LED_34, 0x40, l34, verify=True)
            if f"0x{ADDR_GENERAL:02X}" in blocks:
                gen = bytes.fromhex(blocks[f"0x{ADDR_GENERAL:02X}"])
                self._write_block_raw(CMD_GENERAL_WRITE, ADDR_GENERAL, 0x00, gen, verify=True)

    # --- Hardware Lighting & Keymap Writes ---

    def set_lighting_mode(
        self,
        mode: object,
        *,
        speed: Optional[int] = None,
        brightness: Optional[int] = None,
        color: Optional[int] = None,
        rainbow: Optional[bool] = None,
        palette: Optional[Sequence[int]] = None,
        custom_preset_byte: Optional[int] = None,
    ) -> GeneralConfig:
        """Set hardware RGB mode and per-mode options (with optional palette row update)."""
        led_mode = resolve_led_mode(mode)
        with self._lock:
            if palette is not None and led_mode.hw not in (0, 21):
                cur_pal_raw = self.read_palette_payload()
                new_pal_raw = encode_palette_block(cur_pal_raw, {led_mode.hw: palette})
                if new_pal_raw != cur_pal_raw:
                    self._write_block_raw(CMD_PALETTE_WRITE, ADDR_PALETTE, 0x40, new_pal_raw)

            cur_gen_raw = self.read_general_payload()
            new_gen_raw = encode_general_block(
                cur_gen_raw,
                led_mode.hw,
                color=color,
                rainbow=rainbow,
                speed=speed,
                brightness=brightness,
                custom_preset_byte=custom_preset_byte,
            )
            if new_gen_raw != cur_gen_raw:
                self._write_block_raw(CMD_GENERAL_WRITE, ADDR_GENERAL, 0x00, new_gen_raw)
            return decode_general_block(new_gen_raw)

    def set_palettes(self, palettes: Dict[int, Sequence[int]]) -> Dict[int, List[int]]:
        """Update one or more hardware mode palettes (each up to 7 colors) in 0xB8."""
        with self._lock:
            cur_raw = self.read_palette_payload()
            new_raw = encode_palette_block(cur_raw, palettes)
            if new_raw != cur_raw:
                self._write_block_raw(CMD_PALETTE_WRITE, ADDR_PALETTE, 0x40, new_raw)
            return decode_palette_block(new_raw)

    def set_custom_led_preset(
        self,
        preset_index: int,
        colors_by_matrix: Dict[int, int],
        *,
        activate: bool = True,
    ) -> Dict[int, int]:
        """Write CM1..CM4 per-key flash lighting to 0xBC / 0xC0 while preserving tail bytes."""
        if preset_index not in (1, 2, 3, 4):
            raise ValueError("Custom preset index must be 1..4")
        addr = ADDR_CUSTOM_LED_12 if preset_index <= 2 else ADDR_CUSTOM_LED_34
        slot = (preset_index - 1) % 2
        with self._lock:
            cur_raw = self._read_block_raw(CMD_CUSTOM_LED_READ, addr)
            new_raw = encode_custom_led_block(cur_raw, slot, colors_by_matrix)
            if new_raw != cur_raw:
                self._write_block_raw(CMD_CUSTOM_LED_WRITE, addr, 0x40, new_raw)
            if activate:
                # 0x20 + preset-1? Preserve high nibble of custom_preset_byte (observed 0x20 on factory K668)
                cur_gen = self.read_general()
                base_high = cur_gen.custom_preset_byte & 0xF0
                preset_val = (base_high or 0x20) | ((preset_index - 1) & 0x0F)
                self.set_lighting_mode(21, custom_preset_byte=preset_val)
            return decode_custom_led_preset(new_raw, slot)

    def set_key_bindings(
        self,
        bindings: Dict[str | int, str | int],
        *,
        layer: str = "normal",
    ) -> List[int]:
        """
        Update one or more hardware key mappings in 0xD4 and verify readback.
        `bindings` maps key id ('m1', 'caps', 'a') or matrix_idx -> KFunc spec ('F13', 'Ctrl+C', 0x...).
        """
        with self._lock:
            matrix = self.read_keymap()
            original = list(matrix)
            for key_ref, target in bindings.items():
                if isinstance(key_ref, int) or (isinstance(key_ref, str) and key_ref.isdigit()):
                    mtx = int(key_ref)
                else:
                    kdef = KEY_BY_ID.get(str(key_ref).strip().lower())
                    if kdef is None:
                        raise KeyError(f"Unknown K668 key id: {key_ref!r}")
                    mtx = kdef.matrix_idx
                code = KFunc.parse(target)
                write_key_binding(matrix, mtx, code, layer=layer)
            if matrix != original:
                payload = encode_keymap_block(matrix)
                self._write_block_raw(CMD_KEYMAP_WRITE, ADDR_KEYMAP, 0x40, payload)
            return matrix

    def bind_m_keys_f13_f16(self) -> List[int]:
        """
        One-click remapping of top-right macro/shortcut keys M1..M4 (matrix 102, 108, 114, 120)
        to standard HID F13..F16 so Windows/Linux macro engines trigger without stealing normal keys.
        """
        return self.set_key_bindings({"m1": "F13", "m2": "F14", "m3": "F15", "m4": "F16"}, layer="normal")

    def restore_m_keys_factory(self) -> List[int]:
        """Restore M1..M4 to factory Mute / Calculator / Win+L / Win+D bindings."""
        return self.set_key_bindings(
            {
                "m1": 0xE2000004,
                "m2": 0x92010004,
                "m3": 0x0F080000,
                "m4": 0x07080000,
            },
            layer="normal",
        )

    def clear_fn_slot(self, key_ref: str | int) -> List[int]:
        """Clear a key's Fn-layer action and free its Type-2 hardware indirection slot."""
        with self._lock:
            matrix = self.read_keymap()
            if isinstance(key_ref, int) or (isinstance(key_ref, str) and key_ref.isdigit()):
                mtx = int(key_ref)
            else:
                kdef = KEY_BY_ID.get(str(key_ref).strip().lower())
                if kdef is None:
                    raise KeyError(f"Unknown K668 key id: {key_ref!r}")
                mtx = kdef.matrix_idx
            if release_indirection_slot(matrix, mtx):
                payload = encode_keymap_block(matrix)
                self._write_block_raw(CMD_KEYMAP_WRITE, ADDR_KEYMAP, 0x40, payload)
            return matrix

    def bind_fn_macro_key(
        self,
        key_ref: str | int,
        preferred_f_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Bind `Fn + key_ref` in hardware flash to an unused F13..F24 key (preferring F17..F24
        so F13..F16 remain reserved for M1..M4) so holding Fn+Key triggers a software macro
        without changing normal typing behavior.
        """
        with self._lock:
            if isinstance(key_ref, int) or (isinstance(key_ref, str) and key_ref.isdigit()):
                mtx = int(key_ref)
                kdef = next((k for k in K668_KEYS if k.matrix_idx == mtx), None)
                kid = kdef.id if kdef else str(mtx)
            else:
                kid = str(key_ref).strip().lower()
                kdef = KEY_BY_ID.get(kid)
                if kdef is None:
                    raise KeyError(f"Unknown K668 key id: {key_ref!r}")
                mtx = kdef.matrix_idx

            matrix = self.read_keymap()
            in_use_codes = set()
            for k in K668_KEYS:
                nc, slot = read_key_binding(matrix, k.matrix_idx, "normal")
                in_use_codes.add(nc)
                if slot is not None:
                    fc, _ = read_key_binding(matrix, k.matrix_idx, "fn")
                    in_use_codes.add(fc)

            # Check if this key's Fn layer already outputs an F13..F24 key
            existing_fn, _ = read_key_binding(matrix, mtx, "fn")
            chosen_name = None
            for n in range(13, 25):
                if KFunc.encode_key(0x68 + (n - 13)) == existing_fn:
                    chosen_name = f"f{n}"
                    break

            if chosen_name is None:
                if preferred_f_key:
                    chosen_name = preferred_f_key.strip().lower()
                else:
                    order = list(range(17, 25)) + list(range(13, 17))
                    for n in order:
                        code = KFunc.encode_key(0x68 + (n - 13))
                        if code not in in_use_codes:
                            chosen_name = f"f{n}"
                            break
                if chosen_name is None:
                    raise ValueError("All F13..F24 virtual macro trigger keys are already bound in hardware.")

            code = KFunc.parse(chosen_name)
            write_key_binding(matrix, mtx, code, layer="fn", auto_allocate_fn=True)
            payload = encode_keymap_block(matrix)
            self._write_block_raw(CMD_KEYMAP_WRITE, ADDR_KEYMAP, 0x40, payload)
            return {
                "key_id": kid,
                "matrix_idx": mtx,
                "trigger_key": chosen_name,
                "code": code,
                "fn_slots": fn_slot_summary(matrix),
            }

    def send_direct_colors(
        self,
        colors_by_matrix: Sequence[int] | Dict[int, int],
        *,
        master_brightness: float = 1.0,
    ) -> bool:
        """
        Stream live per-key RGB colors over Report 0x08 (COL08) through FrameCoalescer
        to prevent keystroke input stalls. Returns True if a HID packet was transmitted.
        """
        frame = build_direct_frame(colors_by_matrix, master_brightness=master_brightness)
        return self.send_direct_frame(frame)

    def send_direct_frame(self, frame_382: bytes) -> bool:
        """Send a prebuilt 382-byte Report 0x08 frame through FrameCoalescer."""
        def _send(pkt: bytes) -> None:
            with self._lock:
                self.transport.set_feature(REPORT_DIRECT, pkt)

        return self._coalescer.enqueue_and_drain(frame_382, _send)

    def reset_coalescer(self) -> None:
        self._coalescer.reset()
