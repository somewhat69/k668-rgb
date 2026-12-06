"""
Cross-platform low-level keyboard/mouse monitoring, input injection, and active-window inspection.

Windows: Pure ctypes Win32 WH_KEYBOARD_LL + WH_MOUSE_LL hooks and SendInput.
Linux:   Non-blocking /dev/input/event* reader + /dev/uinput writer (with xdotool/ydotool fallback).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import shlex
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import webbrowser

from .protocol import EXTRA_VK_MAP, HID_USAGE_INFO, K668_KEYS, KEY_BY_ID, KEY_BY_LINUX, KEY_BY_VK

INJECT_TAG = 0x4B363638  # "K668" — prevents recursive hook feedback on injected events

EXTENDED_VKS: Set[int] = {
    0x21, 0x22, 0x23, 0x24,  # PgUp, PgDn, End, Home
    0x25, 0x26, 0x27, 0x28,  # Left, Up, Right, Down
    0x2C, 0x2D, 0x2E,        # PrtSc, Ins, Del
    0x5B, 0x5C, 0x5D,        # LWin, RWin, Apps/Menu
    0x6F,                    # Numpad /
    0x90,                    # NumLock
    0xA3, 0xA5,              # RCtrl, RAlt
}

# Canonical key name / id -> Win32 Virtual-Key code + Linux evdev KEY_* code
EXTRA_NAME_TO_VK_LINUX: Dict[str, Tuple[int, int]] = {
    **{k.id: (k.vk, k.linux_code) for k in K668_KEYS if k.vk},
    **{k.label.lower(): (k.vk, k.linux_code) for k in K668_KEYS if k.vk},
    **{f"f{i}": (0x7C + (i - 13), 183 + (i - 13)) for i in range(13, 25)},
    "ctrl": (0xA2, 29),
    "lctrl": (0xA2, 29),
    "rctrl": (0xA3, 97),
    "shift": (0xA0, 42),
    "lshift": (0xA0, 42),
    "rshift": (0xA1, 54),
    "alt": (0xA4, 56),
    "lalt": (0xA4, 56),
    "ralt": (0xA5, 100),
    "win": (0x5B, 125),
    "lwin": (0x5B, 125),
    "rwin": (0x5C, 126),
    "escape": (0x1B, 1),
    "return": (0x0D, 28),
    "enter": (0x0D, 28),
    "spacebar": (0x20, 57),
    "bksp": (0x08, 14),
    "backspace": (0x08, 14),
    "capslock": (0x14, 58),
    "delete": (0x2E, 111),
    "insert": (0x2D, 110),
    "pageup": (0x21, 104),
    "pagedown": (0x22, 109),
    "mute": (0xAD, 113),
    "vol +": (0xAF, 115),
    "vol_up": (0xAF, 115),
    "vol -": (0xAE, 114),
    "vol_down": (0xAE, 114),
    "play/pause": (0xB3, 164),
    "next track": (0xB0, 163),
    "prev track": (0xB1, 165),
    "stop": (0xB2, 166),
}


def resolve_key_vk_linux(name_or_id: str) -> Tuple[int, int, bool]:
    """Return (vk, linux_evdev_code, is_extended) for a key name or id."""
    s = name_or_id.strip().lower()
    if s in EXTRA_NAME_TO_VK_LINUX:
        vk, lc = EXTRA_NAME_TO_VK_LINUX[s]
        return vk, lc, (s == "kp_enter" or vk in EXTENDED_VKS)
    # Single ASCII char fallback
    if len(s) == 1 and "a" <= s <= "z":
        return ord(s.upper()), EXTRA_NAME_TO_VK_LINUX[s][1], False
    if len(s) == 1 and "0" <= s <= "9":
        return ord(s), EXTRA_NAME_TO_VK_LINUX[s][1], False
    raise ValueError(f"Unsupported macro key name: {name_or_id!r}")


def vk_to_key_id(vk: int, scan_code: int = 0, flags: int = 0) -> str:
    """Convert Win32 (vk, scan_code, flags) to canonical K668 key id when possible."""
    is_ext = bool(flags & 0x01)
    if vk == 0x0D and is_ext:
        return "kp_enter"
    if vk == 0xA0:
        return "lshift"
    if vk == 0xA1:
        return "rshift"
    if vk == 0xA2:
        return "lctrl"
    if vk == 0xA3:
        return "rctrl"
    if vk == 0xA4:
        return "lalt"
    if vk == 0xA5:
        return "ralt"
    if vk in range(0x7C, 0x88):
        return f"f{13 + (vk - 0x7C)}"
    if vk in KEY_BY_VK:
        return KEY_BY_VK[vk].id
    if vk in EXTRA_VK_MAP:
        return EXTRA_VK_MAP[vk]
    return f"vk_{vk:02x}"


def linux_code_to_key_id(code: int) -> str:
    if code in range(183, 195):
        return f"f{13 + (code - 183)}"
    if code in KEY_BY_LINUX:
        return KEY_BY_LINUX[code].id
    return f"ev_{code}"


# macOS Quartz virtual key codes (ANSI kVK_*) -> canonical key id and inverse map
MAC_VK_TO_KEY_ID: Dict[int, str] = {
    0x35: "esc", 0x7A: "f1", 0x78: "f2", 0x63: "f3", 0x76: "f4", 0x60: "f5", 0x61: "f6",
    0x62: "f7", 0x64: "f8", 0x65: "f9", 0x6D: "f10", 0x67: "f11", 0x6F: "f12",
    0x69: "f13", 0x6B: "f14", 0x71: "f15", 0x6A: "f16", 0x40: "f17", 0x4F: "f18",
    0x50: "f19", 0x5A: "f20",
    0x32: "grave", 0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x17: "5", 0x16: "6",
    0x1A: "7", 0x1C: "8", 0x19: "9", 0x1D: "0", 0x1B: "minus", 0x18: "equal", 0x33: "backspace",
    0x30: "tab", 0x0C: "q", 0x0D: "w", 0x0E: "e", 0x0F: "r", 0x11: "t", 0x10: "y",
    0x20: "u", 0x22: "i", 0x1F: "o", 0x23: "p", 0x21: "lbracket", 0x1E: "rbracket", 0x2A: "backslash",
    0x39: "caps", 0x00: "a", 0x01: "s", 0x02: "d", 0x03: "f", 0x05: "g", 0x04: "h",
    0x26: "j", 0x28: "k", 0x25: "l", 0x29: "semicolon", 0x27: "apostrophe", 0x24: "enter",
    0x38: "lshift", 0x06: "z", 0x07: "x", 0x08: "c", 0x09: "v", 0x0B: "b", 0x2D: "n",
    0x2E: "m", 0x2B: "comma", 0x2F: "period", 0x2C: "slash", 0x3C: "rshift",
    0x3B: "lctrl", 0x37: "lwin", 0x3A: "lalt", 0x31: "space", 0x3D: "ralt", 0x3E: "rctrl",
    0x36: "rwin", 0x6E: "menu",
    0x72: "ins", 0x73: "home", 0x74: "pgup", 0x75: "del", 0x77: "end", 0x79: "pgdn",
    0x7B: "left", 0x7C: "right", 0x7D: "down", 0x7E: "up",
    0x47: "numlock", 0x4B: "kp_div", 0x43: "kp_mul", 0x4E: "kp_sub", 0x45: "kp_add",
    0x4C: "kp_enter", 0x41: "kp_dot",
    0x52: "kp_0", 0x53: "kp_1", 0x54: "kp_2", 0x55: "kp_3", 0x56: "kp_4", 0x57: "kp_5",
    0x58: "kp_6", 0x59: "kp_7", 0x5B: "kp_8", 0x5C: "kp_9",
}
MAC_KEY_NAME_TO_VK: Dict[str, int] = {kid: vk for vk, kid in MAC_VK_TO_KEY_ID.items()}
MAC_KEY_NAME_TO_VK.update({
    "ctrl": 0x3B, "shift": 0x38, "alt": 0x3A, "win": 0x37, "super": 0x37, "cmd": 0x37,
    "escape": 0x35, "return": 0x24, "bksp": 0x33, "delete": 0x75, "insert": 0x72,
    "pageup": 0x74, "pagedown": 0x79, "capslock": 0x39,
})


def mac_vk_to_key_id(vk: int) -> str:
    return MAC_VK_TO_KEY_ID.get(int(vk), f"mac_{vk:02x}")


# ---------------------------------------------------------------------------
# Input Synthesis (SendInput on Windows, /dev/uinput / xdotool on Linux)
# ---------------------------------------------------------------------------

class InputSender:
    """Synthesize keyboard, mouse, Unicode text, and OS commands across Windows, Linux, macOS."""

    def __init__(self) -> None:
        self._uinput_fd: Optional[int] = None
        self._cg: Any = None
        self._cf: Any = None
        if sys.platform == "win32":
            self._init_win32()
        elif sys.platform == "darwin":
            self._init_darwin()

    def _init_darwin(self) -> None:
        try:
            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
            cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
            cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_double * 2, ctypes.c_uint32]
            cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
            cg.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
            cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
            cg.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)]
            cg.CGEventKeyboardSetUnicodeString.restype = None
            cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
            cg.CGEventSetIntegerValueField.restype = None
            cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            cg.CGEventPost.restype = None
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None
            self._cg, self._cf = cg, cf
        except Exception:
            self._cg = None

    def _darwin_send_key(self, key_name: str, down: bool) -> None:
        if self._cg is None:
            return
        vk = MAC_KEY_NAME_TO_VK.get(key_name.strip().lower())
        if vk is None:
            return
        ev = self._cg.CGEventCreateKeyboardEvent(None, vk, bool(down))
        if ev:
            self._cg.CGEventSetIntegerValueField(ev, 42, INJECT_TAG)  # kCGEventSourceUserData
            self._cg.CGEventPost(0, ev)  # kCGHIDEventTap
            self._cf.CFRelease(ev)

    def _init_win32(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        self._INPUT = INPUT
        self._MOUSEINPUT = MOUSEINPUT
        self._KEYBDINPUT = KEYBDINPUT
        self.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self.user32.MapVirtualKeyW.restype = wintypes.UINT

    def _send_win32_inputs(self, items: List[Any]) -> None:
        if not items:
            return
        arr = (self._INPUT * len(items))(*items)
        self.user32.SendInput(len(items), arr, ctypes.sizeof(self._INPUT))

    def send_key(self, key_name: str, down: bool) -> None:
        vk, lc, is_ext = resolve_key_vk_linux(key_name)
        if sys.platform == "win32":
            scan = self.user32.MapVirtualKeyW(vk, 0) & 0xFFFF
            flags = 0
            if is_ext:
                flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
            if not down:
                flags |= 0x0002  # KEYEVENTF_KEYUP
            inp = self._INPUT(
                type=1,
                ki=self._KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=INJECT_TAG),
            )
            self._send_win32_inputs([inp])
            return
        if sys.platform == "darwin":
            self._darwin_send_key(key_name, down)
            return

        self._linux_emit_key(lc, 1 if down else 0, key_name)

    def send_key_combo(self, combo: str) -> None:
        """Send a key chord like 'Ctrl+Shift+C' or a single key tap like 'F5'."""
        parts = [p.strip() for p in combo.split("+") if p.strip()]
        if not parts:
            return
        for p in parts[:-1]:
            self.send_key(p, True)
            time.sleep(0.008)
        self.send_key(parts[-1], True)
        time.sleep(0.015)
        self.send_key(parts[-1], False)
        for p in reversed(parts[:-1]):
            time.sleep(0.008)
            self.send_key(p, False)

    def send_mouse_button(self, button: str, down: bool) -> None:
        b = button.strip().lower().replace("mouse ", "")
        if sys.platform == "win32":
            flag_map = {
                "left": (0x0002, 0x0004, 0),
                "right": (0x0008, 0x0010, 0),
                "middle": (0x0020, 0x0040, 0),
                "back": (0x0080, 0x0100, 1),
                "x1": (0x0080, 0x0100, 1),
                "forward": (0x0080, 0x0100, 2),
                "x2": (0x0080, 0x0100, 2),
            }
            dflag, uflag, xdata = flag_map.get(b, (0x0002, 0x0004, 0))
            inp = self._INPUT(
                type=0,
                mi=self._MOUSEINPUT(
                    dx=0, dy=0, mouseData=xdata,
                    dwFlags=(dflag if down else uflag),
                    time=0, dwExtraInfo=INJECT_TAG,
                ),
            )
            self._send_win32_inputs([inp])
            return
        if sys.platform == "darwin" and self._cg is not None:
            # Query cursor location via dummy NULL event and emit click
            pt = (ctypes.c_double * 2)(0.0, 0.0)
            mtype = {
                ("left", True): 1, ("left", False): 2,
                ("right", True): 3, ("right", False): 4,
                ("middle", True): 25, ("middle", False): 26,
            }.get((b, bool(down)), 1 if down else 2)
            mb = {"left": 0, "right": 1, "middle": 2}.get(b, 0)
            ev = self._cg.CGEventCreateMouseEvent(None, mtype, pt, mb)
            if ev:
                self._cg.CGEventSetIntegerValueField(ev, 42, INJECT_TAG)
                self._cg.CGEventPost(0, ev)
                self._cf.CFRelease(ev)
            return

        if shutil.which("xdotool"):
            btn_num = {"left": "1", "middle": "2", "right": "3", "back": "8", "forward": "9"}.get(b, "1")
            cmd = "mousedown" if down else "mouseup"
            subprocess.run(["xdotool", cmd, btn_num], check=False)

    def send_mouse_scroll(self, delta: int) -> None:
        if sys.platform == "win32":
            inp = self._INPUT(
                type=0,
                mi=self._MOUSEINPUT(
                    dx=0, dy=0, mouseData=ctypes.c_uint32(delta * 120).value,
                    dwFlags=0x0800, time=0, dwExtraInfo=INJECT_TAG,
                ),
            )
            self._send_win32_inputs([inp])
        elif sys.platform == "darwin" and self._cg is not None:
            ev = self._cg.CGEventCreateScrollWheelEvent(None, 0, 1, int(delta))
            if ev:
                self._cg.CGEventSetIntegerValueField(ev, 42, INJECT_TAG)
                self._cg.CGEventPost(0, ev)
                self._cf.CFRelease(ev)
        elif shutil.which("xdotool"):
            btn = "4" if delta > 0 else "5"
            subprocess.run(["xdotool", "click", "--repeat", str(abs(delta)), btn], check=False)

    def send_text(self, text: str) -> None:
        if not text:
            return
        if sys.platform == "win32":
            utf16 = text.encode("utf-16-le")
            items = []
            for i in range(0, len(utf16), 2):
                code_unit = int.from_bytes(utf16[i : i + 2], "little")
                if code_unit == 0x000D:
                    continue
                if code_unit == 0x000A:
                    items.append(self._INPUT(type=1, ki=self._KEYBDINPUT(wVk=0x0D, wScan=0x1C, dwFlags=0, time=0, dwExtraInfo=INJECT_TAG)))
                    items.append(self._INPUT(type=1, ki=self._KEYBDINPUT(wVk=0x0D, wScan=0x1C, dwFlags=2, time=0, dwExtraInfo=INJECT_TAG)))
                else:
                    items.append(self._INPUT(type=1, ki=self._KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=0x0004, time=0, dwExtraInfo=INJECT_TAG)))
                    items.append(self._INPUT(type=1, ki=self._KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=0x0006, time=0, dwExtraInfo=INJECT_TAG)))
                if len(items) >= 128:
                    self._send_win32_inputs(items)
                    items.clear()
                    time.sleep(0.005)
            self._send_win32_inputs(items)
            return

        if sys.platform == "darwin" and self._cg is not None:
            u16 = text.encode("utf-16-le")
            units = (ctypes.c_uint16 * (len(u16) // 2)).from_buffer_copy(u16)
            for is_d in (True, False):
                ev = self._cg.CGEventCreateKeyboardEvent(None, 0, is_d)
                if ev:
                    self._cg.CGEventKeyboardSetUnicodeString(ev, len(units), units)
                    self._cg.CGEventSetIntegerValueField(ev, 42, INJECT_TAG)
                    self._cg.CGEventPost(0, ev)
                    self._cf.CFRelease(ev)
            return

        if shutil.which("xdotool"):
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "2", text], check=False)
        elif shutil.which("ydotool"):
            subprocess.run(["ydotool", "type", text], check=False)

    def run_command(self, command: str) -> None:
        cmd = command.strip()
        if not cmd:
            return
        if cmd.startswith(("http://", "https://")):
            webbrowser.open(cmd)
            return
        args = shlex.split(cmd, posix=(sys.platform != "win32"))
        subprocess.Popen(args, start_new_session=True)

    # --- Linux uinput helper ---
    def _ensure_uinput(self) -> Optional[int]:
        if self._uinput_fd is not None:
            return self._uinput_fd
        uinput_path = "/dev/uinput"
        if not os.path.exists(uinput_path):
            return None
        try:
            import fcntl
            fd = os.open(uinput_path, os.O_WRONLY | os.O_NONBLOCK)
            UI_SET_EVBIT = 0x40045564
            UI_SET_KEYBIT = 0x40045565
            UI_DEV_CREATE = 0x5501
            EV_KEY, EV_SYN = 0x01, 0x00
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_SYN)
            for code in range(1, 249):
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            udev = bytearray(1116)
            udev[:20] = b"RedragonK668MacroV1\x00"
            struct.pack_into("<HHHH", udev, 80, 0x03, 0x258A, 0x0049, 1)
            os.write(fd, bytes(udev))
            fcntl.ioctl(fd, UI_DEV_CREATE)
            time.sleep(0.08)
            self._uinput_fd = fd
            return fd
        except Exception:
            return None

    def _linux_emit_key(self, code: int, value: int, key_name: str) -> None:
        fd = self._ensure_uinput()
        if fd is not None:
            sec = int(time.time())
            usec = int((time.time() - sec) * 1_000_000)
            ev_key = struct.pack("<llHHi", sec, usec, 0x01, code, value)
            ev_syn = struct.pack("<llHHi", sec, usec, 0x00, 0, 0)
            os.write(fd, ev_key + ev_syn)
            return
        if shutil.which("xdotool"):
            op = "keydown" if value else "keyup"
            subprocess.run(["xdotool", op, key_name], check=False)


class MockInputSender(InputSender):
    """Records input actions in memory for unit tests without sending OS events."""

    def __init__(self) -> None:  # noqa: D401 - override avoids ctypes init
        self.events: List[Tuple[str, Any]] = []

    def send_key(self, key_name: str, down: bool) -> None:
        self.events.append(("key_down" if down else "key_up", key_name))

    def send_mouse_button(self, button: str, down: bool) -> None:
        self.events.append(("mouse_down" if down else "mouse_up", button))

    def send_mouse_scroll(self, delta: int) -> None:
        self.events.append(("mouse_scroll", delta))

    def send_text(self, text: str) -> None:
        self.events.append(("text", text))

    def run_command(self, command: str) -> None:
        self.events.append(("command", command))


# ---------------------------------------------------------------------------
# Foreground Application / Window Inspection
# ---------------------------------------------------------------------------

def get_active_app_info() -> str:
    """Return active window process name + title cleanly without blocking."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value.strip()

            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = ""
            if pid.value:
                hproc = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
                if hproc:
                    try:
                        pbuf = ctypes.create_unicode_buffer(512)
                        plen = wintypes.DWORD(512)
                        if k32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(plen)):
                            exe = Path(pbuf.value).name
                    finally:
                        k32.CloseHandle(hproc)
            return f"{exe} - {title}".strip(" -") if exe else title
        except Exception:
            return ""
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
                capture_output=True, text=True, timeout=0.3,
            )
            return res.stdout.strip()
        except Exception:
            return ""
    if shutil.which("xdotool"):
        try:
            res = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True, text=True, timeout=0.25,
            )
            return res.stdout.strip()
        except Exception:
            return ""
    return ""


# ---------------------------------------------------------------------------
# Global Input Monitor (Win32 WH_KEYBOARD_LL/WH_MOUSE_LL + Linux evdev)
# ---------------------------------------------------------------------------

# Callback signature: (event_type, key_or_button_id, is_down, mods_set) -> bool(suppress)
HookCallback = Callable[[str, str, bool, Set[str]], bool]


class GlobalInputMonitor:
    """
    Monitors keyboard & mouse events globally on a dedicated thread.
    Tracks active modifier set ('ctrl', 'shift', 'alt', 'win') for Sinodragon-style
    shortcut highlighting and dispatches key events to reactive RGB & Macro triggers.
    """

    def __init__(self) -> None:
        self._callbacks: List[HookCallback] = []
        self._lock = threading.Lock()
        self._active_mods: Set[str] = set()
        self._pressed_keys: Set[str] = set()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._hook_tid: Optional[int] = None
        self._darwin_loop_ref: Any = None
        self._layer2_key: Optional[str] = "f24"
        self._enabled = False

    def set_layer2_key(self, key_id: Optional[str]) -> None:
        with self._lock:
            self._layer2_key = key_id.strip().lower() if key_id else None
            self._active_mods.discard("layer2")

    def add_callback(self, cb: HookCallback) -> None:
        with self._lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)

    def remove_callback(self, cb: HookCallback) -> None:
        with self._lock:
            if cb in self._callbacks:
                self._callbacks.remove(cb)

    def active_modifiers(self) -> Set[str]:
        with self._lock:
            return set(self._active_mods)

    def pressed_keys(self) -> Set[str]:
        with self._lock:
            return set(self._pressed_keys)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _update_mod_state(self, key_id: str, is_down: bool) -> Set[str]:
        mod_family = None
        if key_id in ("lctrl", "rctrl"):
            mod_family = "ctrl"
        elif key_id in ("lshift", "rshift"):
            mod_family = "shift"
        elif key_id in ("lalt", "ralt"):
            mod_family = "alt"
        elif key_id in ("lwin", "rwin"):
            mod_family = "win"

        with self._lock:
            if is_down:
                self._pressed_keys.add(key_id)
            else:
                self._pressed_keys.discard(key_id)

            if mod_family is not None:
                pairs = {
                    "ctrl": ("lctrl", "rctrl"),
                    "shift": ("lshift", "rshift"),
                    "alt": ("lalt", "ralt"),
                    "win": ("lwin", "rwin"),
                }[mod_family]
                if any(k in self._pressed_keys for k in pairs):
                    self._active_mods.add(mod_family)
                else:
                    self._active_mods.discard(mod_family)
            if self._layer2_key and key_id == self._layer2_key:
                if is_down:
                    self._active_mods.add("layer2")
                else:
                    self._active_mods.discard("layer2")
            return set(self._active_mods)

    def _dispatch(self, ev_type: str, target_id: str, is_down: bool) -> bool:
        mods = self._update_mod_state(target_id, is_down) if ev_type == "key" else self.active_modifiers()
        with self._lock:
            cbs = list(self._callbacks)
        suppress = False
        for cb in cbs:
            try:
                if cb(ev_type, target_id, is_down, mods):
                    suppress = True
            except Exception:
                pass
        return suppress

    def start(self) -> None:
        if self.is_running():
            return
        self._stop_evt.clear()
        if sys.platform == "win32":
            target = self._win32_hook_loop
        elif sys.platform == "darwin":
            target = self._darwin_hook_loop
        else:
            target = self._linux_evdev_loop
        self._thread = threading.Thread(target=target, name="k668-input-hooks", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if sys.platform == "win32" and self._hook_tid is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hook_tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        if sys.platform == "darwin" and self._darwin_loop_ref is not None:
            try:
                cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
                cf.CFRunLoopStop.argtypes = [ctypes.c_void_p]
                cf.CFRunLoopStop(self._darwin_loop_ref)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._hook_tid = None
        self._darwin_loop_ref = None

    def _win32_hook_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, WPARAM, LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
        k32.GetCurrentThreadId.restype = wintypes.DWORD

        self._hook_tid = k32.GetCurrentThreadId()

        def kb_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0 and lParam:
                kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                # CRITICAL: ignore injected events (LLKHF_INJECTED = 0x10 or our INJECT_TAG)
                if (kb.flags & 0x10) == 0 and kb.dwExtraInfo != INJECT_TAG:
                    if wParam in (0x0100, 0x0104):  # WM_KEYDOWN / WM_SYSKEYDOWN
                        kid = vk_to_key_id(kb.vkCode, kb.scanCode, kb.flags)
                        if self._dispatch("key", kid, True):
                            return 1
                    elif wParam in (0x0101, 0x0105):  # WM_KEYUP / WM_SYSKEYUP
                        kid = vk_to_key_id(kb.vkCode, kb.scanCode, kb.flags)
                        if self._dispatch("key", kid, False):
                            return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def ms_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0 and lParam:
                ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if (ms.flags & 0x01) == 0 and ms.dwExtraInfo != INJECT_TAG:
                    btn_map = {
                        0x0201: ("left", True), 0x0202: ("left", False),
                        0x0204: ("right", True), 0x0205: ("right", False),
                        0x0207: ("middle", True), 0x0208: ("middle", False),
                    }
                    if wParam in btn_map:
                        btn, down = btn_map[wParam]
                        if self._dispatch("mouse", btn, down):
                            return 1
                    elif wParam in (0x020B, 0x020C):  # XBUTTON
                        xb = (ms.mouseData >> 16) & 0xFFFF
                        btn = "back" if xb == 1 else "forward"
                        if self._dispatch("mouse", btn, wParam == 0x020B):
                            return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        # Keep ctypes callback references alive for hook duration
        kb_cb = HOOKPROC(kb_proc)
        ms_cb = HOOKPROC(ms_proc)
        hk_kb = user32.SetWindowsHookExW(13, kb_cb, None, 0)  # WH_KEYBOARD_LL
        hk_ms = user32.SetWindowsHookExW(14, ms_cb, None, 0)  # WH_MOUSE_LL

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p), ("message", wintypes.UINT),
                ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", wintypes.DWORD), ("pt", POINT),
            ]

        msg = MSG()
        try:
            while not self._stop_evt.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hk_kb:
                user32.UnhookWindowsHookEx(hk_kb)
            if hk_ms:
                user32.UnhookWindowsHookEx(hk_ms)

    def _linux_evdev_loop(self) -> None:
        import select
        fds: List[int] = []
        input_dir = Path("/sys/class/input")
        if input_dir.exists():
            for ev in sorted(input_dir.glob("event*")):
                try:
                    name_p = ev / "device" / "name"
                    key_caps = ev / "device" / "capabilities" / "key"
                    if not key_caps.exists():
                        continue
                    node = f"/dev/input/{ev.name}"
                    fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
                    fds.append(fd)
                except Exception:
                    continue
        if not fds:
            return
        try:
            ev_size = struct.calcsize("llHHi")
            while not self._stop_evt.is_set():
                rlist, _, _ = select.select(fds, [], [], 0.25)
                for fd in rlist:
                    try:
                        chunk = os.read(fd, ev_size * 32)
                    except BlockingIOError:
                        continue
                    except Exception:
                        continue
                    for off in range(0, len(chunk) - ev_size + 1, ev_size):
                        _, _, etype, code, val = struct.unpack_from("llHHi", chunk, off)
                        if etype == 0x01 and val in (0, 1):  # EV_KEY press/release (ignore repeat=2)
                            if 0x110 <= code <= 0x114:
                                btn = {0x110: "left", 0x111: "right", 0x112: "middle", 0x113: "back", 0x114: "forward"}[code]
                                self._dispatch("mouse", btn, val == 1)
                            else:
                                self._dispatch("key", linux_code_to_key_id(code), val == 1)
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except Exception:
                    pass

    def _darwin_hook_loop(self) -> None:
        """macOS Quartz CGEventTap monitor/suppressor (requires Accessibility/Input Monitoring)."""
        try:
            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except Exception:
            return

        TAP_CB = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p)
        cg.CGEventTapCreate.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64, TAP_CB, ctypes.c_void_p]
        cg.CGEventTapCreate.restype = ctypes.c_void_p
        cg.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        cg.CGEventGetIntegerValueField.restype = ctypes.c_int64
        cg.CGEventGetFlags.argtypes = [ctypes.c_void_p]
        cg.CGEventGetFlags.restype = ctypes.c_uint64
        cg.CGEventTapEnable.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        cf.CFMachPortCreateRunLoopSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        cf.CFMachPortCreateRunLoopSource.restype = ctypes.c_void_p
        cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        cf.CFRunLoopRun.restype = None
        kCFRunLoopCommonModes = ctypes.c_void_p.in_dll(cf, "kCFRunLoopCommonModes")

        prev_flags = 0

        def callback(proxy, etype, event, refcon):
            nonlocal prev_flags
            if etype in (0xFFFFFFFF, 0xFFFFFFFE):  # kCGEventTapDisabledByTimeout
                cg.CGEventTapEnable(tap, True)
                return event
            if cg.CGEventGetIntegerValueField(event, 42) == INJECT_TAG:
                return event
            if etype in (10, 11):  # kCGEventKeyDown=10, kCGEventKeyUp=11
                vk = cg.CGEventGetIntegerValueField(event, 9)  # kCGKeyboardEventKeycode
                kid = mac_vk_to_key_id(vk)
                if self._dispatch("key", kid, etype == 10):
                    return None
            elif etype == 12:  # kCGEventFlagsChanged
                flags = cg.CGEventGetFlags(event)
                vk = cg.CGEventGetIntegerValueField(event, 9)
                kid = mac_vk_to_key_id(vk)
                is_down = flags > prev_flags
                prev_flags = flags
                self._update_mod_state(kid, is_down)
            elif etype in (1, 2, 3, 4, 25, 26):
                bmap = {1: ("left", True), 2: ("left", False), 3: ("right", True), 4: ("right", False), 25: ("middle", True), 26: ("middle", False)}
                btn, down = bmap[etype]
                if self._dispatch("mouse", btn, down):
                    return None
            return event

        cb_ref = TAP_CB(callback)
        mask = (1 << 10) | (1 << 11) | (1 << 12) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 25) | (1 << 26)
        tap = cg.CGEventTapCreate(0, 0, 0, mask, cb_ref, None)
        if not tap:
            return
        src = cf.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._darwin_loop_ref = cf.CFRunLoopGetCurrent()
        cf.CFRunLoopAddSource(self._darwin_loop_ref, src, kCFRunLoopCommonModes)
        cg.CGEventTapEnable(tap, True)
        try:
            cf.CFRunLoopRun()
        finally:
            cf.CFRelease(src)
            cf.CFRelease(tap)
