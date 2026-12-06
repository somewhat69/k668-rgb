"""
Cross-platform OS login auto-start helpers for Redragon K668 Driver.

Supports:
- Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run (stdlib winreg)
- Linux:   $XDG_CONFIG_HOME/autostart/redragon-k668-driver.desktop
- macOS:   ~/Library/LaunchAgents/io.github.redragon-k668.driver.plist

Always registers `--minimized` by default so the Studio boots directly into the
system tray with macro hooks and live lighting active without flashing a window.
"""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence


AUTOSTART_NAME = "RedragonK668Driver"
_LEGACY_WIN_NAMES = ("RedragonK668Studio",)
_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LINUX_DESKTOP_ID = "redragon-k668-driver.desktop"
MACOS_PLIST_LABEL = "io.github.redragon-k668.driver"


def resolve_launch_command(
    *,
    minimized: bool = True,
    frozen: Optional[bool] = None,
    executable: Optional[str] = None,
    script_path: Optional[Path] = None,
    platform_name: Optional[str] = None,
) -> List[str]:
    """Return argv list suitable for OS auto-start in source or frozen binary mode."""
    plat = platform_name or sys.platform
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    exe_str = executable or sys.executable
    exe_path = Path(exe_str).resolve()

    if is_frozen:
        cmd = [str(exe_path)]
    else:
        py = exe_path
        if plat == "win32" and py.name.lower() == "python.exe":
            pyw = py.with_name("pythonw.exe")
            if pyw.exists():
                py = pyw
        entry = (script_path or (Path(__file__).resolve().parent.parent / "RedragonK668Driver.pyw")).resolve()
        cmd = [str(py), str(entry)]

    if minimized:
        cmd.append("--minimized")
    return cmd


def _format_xdg_exec(cmd: Sequence[str]) -> str:
    """Format an argv list for a FreeDesktop .desktop Exec= line."""
    parts: List[str] = []
    for arg in cmd:
        if any(ch in arg for ch in (' ', '\t', '\n', '"', "'", '\\', '$', '`')):
            escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
            parts.append(f'"{escaped}"')
        else:
            parts.append(arg)
    return " ".join(parts)


def _linux_desktop_path(config_home: Optional[Path] = None) -> Path:
    if config_home is not None:
        base = config_home
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "autostart" / LINUX_DESKTOP_ID


def _macos_plist_path(launch_agents_dir: Optional[Path] = None) -> Path:
    base = launch_agents_dir or (Path.home() / "Library" / "LaunchAgents")
    return base / f"{MACOS_PLIST_LABEL}.plist"


def get_autostart_status(
    *,
    config_home: Optional[Path] = None,
    launch_agents_dir: Optional[Path] = None,
    platform_name: Optional[str] = None,
    _winreg: Optional[Any] = None,
) -> Dict[str, Any]:
    """Inspect whether auto-start on boot is enabled for the current OS."""
    plat = platform_name or sys.platform

    if plat == "win32":
        winreg = _winreg or __import__("winreg")

        cmd = ""
        enabled = False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
                for name in (AUTOSTART_NAME, *_LEGACY_WIN_NAMES):
                    try:
                        val, _rtype = winreg.QueryValueEx(key, name)
                        if str(val).strip():
                            cmd = str(val)
                            enabled = True
                            break
                    except FileNotFoundError:
                        continue
        except FileNotFoundError:
            pass
        return {
            "supported": True,
            "enabled": enabled,
            "minimized": "--minimized" in cmd,
            "platform": plat,
            "location": f"HKCU\\{_WIN_RUN_KEY}\\{AUTOSTART_NAME}",
            "command": cmd,
        }

    if plat.startswith("linux"):
        path = _linux_desktop_path(config_home)
        enabled = False
        cmd = ""
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
            hidden = False
            disabled_flag = False
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("Exec="):
                    cmd = s[5:].strip()
                elif s.lower() == "hidden=true":
                    hidden = True
                elif s.lower() == "x-gnome-autostart-enabled=false":
                    disabled_flag = True
            enabled = bool(cmd) and not hidden and not disabled_flag
        return {
            "supported": True,
            "enabled": enabled,
            "minimized": "--minimized" in cmd,
            "platform": plat,
            "location": str(path),
            "command": cmd,
        }

    if plat == "darwin":
        path = _macos_plist_path(launch_agents_dir)
        enabled = False
        cmd = ""
        if path.exists():
            try:
                data = plistlib.loads(path.read_bytes())
                args = [str(a) for a in (data.get("ProgramArguments") or [])]
                cmd = shlex.join(args)
                enabled = bool(args) and bool(data.get("RunAtLoad", True))
            except Exception:
                enabled = False
        return {
            "supported": True,
            "enabled": enabled,
            "minimized": "--minimized" in cmd,
            "platform": plat,
            "location": str(path),
            "command": cmd,
        }

    return {
        "supported": False,
        "enabled": False,
        "minimized": False,
        "platform": plat,
        "location": "",
        "command": "",
    }


def set_autostart(
    enabled: bool,
    *,
    minimized: bool = True,
    command: Optional[Sequence[str]] = None,
    config_home: Optional[Path] = None,
    launch_agents_dir: Optional[Path] = None,
    platform_name: Optional[str] = None,
    _winreg: Optional[Any] = None,
) -> Dict[str, Any]:
    """Enable or disable OS login auto-start (minimized to tray by default)."""
    plat = platform_name or sys.platform
    argv = list(command) if command is not None else resolve_launch_command(minimized=minimized, platform_name=plat)

    if plat == "win32":
        winreg = _winreg or __import__("winreg")

        if enabled:
            cmd_line = subprocess.list2cmdline(argv)
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, cmd_line)
                for old in _LEGACY_WIN_NAMES:
                    try:
                        winreg.DeleteValue(key, old)
                    except FileNotFoundError:
                        pass
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    for name in (AUTOSTART_NAME, *_LEGACY_WIN_NAMES):
                        try:
                            winreg.DeleteValue(key, name)
                        except FileNotFoundError:
                            pass
            except FileNotFoundError:
                pass
        return get_autostart_status(platform_name=plat, _winreg=winreg)

    if plat.startswith("linux"):
        path = _linux_desktop_path(config_home)
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            desktop_body = "\n".join([
                "[Desktop Entry]",
                "Type=Application",
                "Version=1.0",
                "Name=Redragon K668 Driver",
                "Comment=Open-source RGB, Fn-layer & macro service for Redragon K668",
                f"Exec={_format_xdg_exec(argv)}",
                "Terminal=false",
                "Categories=Utility;HardwareSettings;",
                "X-GNOME-Autostart-enabled=true",
                "",
            ])
            path.write_text(desktop_body, encoding="utf-8")
        elif path.exists():
            path.unlink()
        return get_autostart_status(config_home=config_home, platform_name=plat)

    if plat == "darwin":
        path = _macos_plist_path(launch_agents_dir)
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            plist_obj = {
                "Label": MACOS_PLIST_LABEL,
                "ProgramArguments": argv,
                "RunAtLoad": True,
                "KeepAlive": False,
                "ProcessType": "Interactive",
            }
            path.write_bytes(plistlib.dumps(plist_obj))
        elif path.exists():
            path.unlink()
        return get_autostart_status(launch_agents_dir=launch_agents_dir, platform_name=plat)

    raise OSError(f"Auto-start is not implemented for platform {plat!r}")
