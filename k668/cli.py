#!/usr/bin/env python3
"""
Unified CLI and dispatcher for Redragon K668 Trundle open-source driver.

Can be invoked standalone (`python k668ctl.py status`) or through the single
bundled executable (`RedragonK668Driver.exe status`).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from k668.autostart import get_autostart_status, set_autostart
from k668.daemon import DEFAULT_PORT, K668Controller, run_windows_tray, start_http_server
from k668.effects import LIVE_EFFECT_CATALOG, LiveEffectEngine, parse_hex_color
from k668.hid_transport import K668Device, create_transport
from k668.input_hooks import GlobalInputMonitor, get_active_app_info
from k668.protocol import KEY_BY_ID, LED_MODES, resolve_led_mode


CLI_SUBCOMMANDS = frozenset({
    "info",
    "status",
    "modes",
    "rgb",
    "palette",
    "custom",
    "live",
    "remap",
    "mkeys",
    "backup",
    "restore",
    "macros",
    "serve",
    "gui",
    "layer2",
    "autostart",
})


def ensure_windows_console() -> None:
    """Attach a Windows --windowed binary's stdio to its parent console if needed."""
    if sys.platform != "win32":
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        # ATTACH_PARENT_PROCESS = -1 (0xFFFFFFFF)
        if kernel32.AttachConsole(ctypes.c_uint(-1)):
            if sys.stdout is None:
                sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            if sys.stderr is None:
                sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            if sys.stdin is None:
                try:
                    sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
                except OSError:
                    pass
    except Exception:
        pass


def open_app_window(url: str) -> None:
    """Open Chromium/Edge in clean --app mode or fallback to system default browser."""
    import os
    import shutil
    import subprocess
    import webbrowser

    candidates: List[str] = []
    if sys.platform == "win32":
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        lad = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
            rf"{pf}\Microsoft\Edge\Application\msedge.exe",
            rf"{pf}\Google\Chrome\Application\chrome.exe",
            rf"{lad}\Google\Chrome\Application\chrome.exe",
        ]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for exe in candidates:
        if exe and Path(exe).exists():
            try:
                subprocess.Popen([exe, f"--app={url}"], start_new_session=True)
                return
            except Exception:
                pass
    webbrowser.open(url)


def _normalize_cli_argv(argv: Sequence[str]) -> List[str]:
    """Allow `--mock` and `--json` before or after the subcommand."""
    front: List[str] = []
    rest: List[str] = []
    for tok in argv:
        if tok in ("--mock", "--json"):
            if tok not in front:
                front.append(tok)
        else:
            rest.append(tok)
    return front + rest


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="RedragonK668Driver",
        description="Redragon K668 Open-Source RGB, Key/Fn Remapper & Macro Studio",
    )
    p.add_argument("--mock", action="store_true", help="Use in-memory simulated K668 instead of USB HID")
    p.add_argument("--json", action="store_true", help="Emit machine-readable JSON output where supported")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="Show USB/HID device info, endpoints, and firmware password")
    sub.add_parser("status", help="Read complete current hardware RGB and remapped key state")
    sub.add_parser("modes", help="List all 22 hardware firmware RGB modes")

    p_rgb = sub.add_parser("rgb", help="Set hardware firmware RGB mode in 0xB6")
    p_rgb.add_argument("mode", help="Mode id (0..21), slug (sine_wave), or name")
    p_rgb.add_argument("--speed", type=int, choices=range(5), help="Speed 0..4")
    p_rgb.add_argument("--brightness", type=int, choices=range(5), help="Brightness 0..4")
    p_rgb.add_argument("--color", type=int, choices=range(7), help="Palette color slot 0..6")
    p_rgb.add_argument("--rainbow", action="store_true", help="Enable multi-color/rainbow mode")
    p_rgb.add_argument("--solid-color", action="store_true", help="Disable rainbow mode (use palette slot)")

    p_pal = sub.add_parser("palette", help="Set 7-color palette row for a hardware mode in 0xB8")
    p_pal.add_argument("mode", help="Hardware mode id or slug")
    p_pal.add_argument("colors", nargs="+", help="Up to 7 hex colors e.g. #FF0000 #00FF00 ...")

    p_cust = sub.add_parser("custom", help="Edit saved flash per-key lighting CM1..CM4 (0xBC / 0xC0)")
    p_cust.add_argument("preset", type=int, choices=(1, 2, 3, 4), help="Preset slot 1..4")
    p_cust.add_argument("--fill", help="Fill all 108 keys with hex color #RRGGBB")
    p_cust.add_argument("--clear", action="store_true", help="Start from blank canvas instead of existing preset")
    p_cust.add_argument("--set", nargs="*", default=[], help="key=#RRGGBB pairs e.g. w=#FF0000 space=#00FFFF")
    p_cust.add_argument("--no-activate", action="store_true", help="Write flash preset without switching keyboard to Custom mode")

    p_live = sub.add_parser("live", help="Run live software per-key stream (COL08 ~25 FPS)")
    p_live.add_argument("effect", choices=[e["id"] for e in LIVE_EFFECT_CATALOG], help="Live animation effect")
    p_live.add_argument("--speed", type=float, default=0.6)
    p_live.add_argument("--brightness", type=float, default=0.9)
    p_live.add_argument("--color1", default="#FF3B30")
    p_live.add_argument("--color2", default="#00A8FF")
    p_live.add_argument("--reactive", default="ripple", choices=("none", "highlight", "ripple", "meteor", "column_flash"))
    p_live.add_argument("--no-shortcuts", action="store_true", help="Disable app/modifier shortcut highlighting")
    p_live.add_argument("--no-hooks", action="store_true", help="Disable global input hooks while streaming")
    p_live.add_argument("--duration", type=float, default=0.0, help="Seconds to stream (0 = until Ctrl+C)")

    p_rem = sub.add_parser("remap", help="Remap a hardware key on Normal or Fn layer (0xD4)")
    p_rem.add_argument("key", help="Target key id e.g. m1, caps, f1, space")
    p_rem.add_argument("binding", help="New function e.g. F13, Ctrl+Shift+T, Mute, Disabled, default")
    p_rem.add_argument("--layer", default="normal", choices=("normal", "fn"))

    p_mk = sub.add_parser("mkeys", help="Remap top-right M1..M4 to F13..F16 or restore factory defaults")
    p_mk.add_argument("action", choices=("f13", "factory"))

    p_bak = sub.add_parser("backup", help="Create a full hardware flash backup snapshot")
    p_bak.add_argument("--tag", default="cli")

    p_rst = sub.add_parser("restore", help="Restore hardware flash blocks from a backup JSON file")
    p_rst.add_argument("path", help="Path to k668-backup-*.json")

    p_mac = sub.add_parser("macros", help="Inspect or trigger configured software macros")
    p_mac.add_argument("action", choices=("list", "run"))
    p_mac.add_argument("macro_id", nargs="?", default="")

    p_srv = sub.add_parser("serve", help="Run background daemon + Web Studio dashboard")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_srv.add_argument("--no-hooks", action="store_true", help="Disable global keyboard/mouse hooks")
    p_srv.add_argument("--open-ui", action="store_true", help="Launch browser UI immediately")
    p_srv.add_argument("--tray", action="store_true", help="Show Windows system tray icon")

    p_gui = sub.add_parser("gui", help="Launch PyQt6 Desktop Studio")
    p_gui.add_argument("--no-hooks", action="store_true", help="Disable global keyboard/mouse hooks")
    p_gui.add_argument("--tray", action="store_true", help="Keep active in system tray (default on)")
    p_gui.add_argument("--no-tray", action="store_true", help="Exit completely when closing window")
    p_gui.add_argument("--minimized", action="store_true", help="Start minimized directly into the system tray")
    p_gui.add_argument("--legacy-tk", action="store_true", help="Fallback to legacy tkinter GUI")

    p_l2 = sub.add_parser("layer2", help="Bind a spare key (e.g. menu/ralt/caps/m4) to F24 for unlimited Layer-2")
    p_l2.add_argument("key", choices=("menu", "ralt", "caps", "m4", "off"))

    p_auto = sub.add_parser("autostart", help="Configure OS auto-start on login (minimized to tray)")
    p_auto.add_argument("action", choices=("status", "enable", "disable"))
    p_auto.add_argument("--no-minimized", action="store_true", help="Launch visible window instead of minimized on boot")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    ensure_windows_console()
    raw = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(_normalize_cli_argv(raw))

    if args.cmd == "modes":
        if args.json:
            print(json.dumps([
                {"hw": m.hw, "slug": m.slug, "name": m.name, "speed": m.has_speed, "brightness": m.has_brightness, "color": m.has_color, "random": m.has_random}
                for m in LED_MODES
            ], indent=2))
        else:
            for m in LED_MODES:
                print(f"{m.hw:2d}  {m.slug:<18}  {m.name}")
        return 0

    if args.cmd == "autostart":
        if args.action == "enable":
            st = set_autostart(True, minimized=not args.no_minimized)
        elif args.action == "disable":
            st = set_autostart(False)
        else:
            st = get_autostart_status()
        if args.json:
            print(json.dumps(st, indent=2))
        else:
            state_str = "ENABLED" if st.get("enabled") else "disabled"
            print(f"Auto-start ({st.get('platform')}): {state_str}")
            print(f"Location: {st.get('location') or '-'}")
            if st.get("command"):
                print(f"Command:  {st.get('command')}")
        return 0

    if args.cmd == "gui":
        with_tray = (True if args.tray else (not args.no_tray))
        if getattr(args, "legacy_tk", False):
            from k668.gui import launch_gui
            launch_gui(mock=args.mock, enable_hooks=not args.no_hooks, with_tray=with_tray)
        else:
            from k668.qt_gui import launch_qt_gui
            launch_qt_gui(
                mock=args.mock,
                enable_hooks=not args.no_hooks,
                with_tray=with_tray,
                minimized=args.minimized,
            )
        return 0

    if args.cmd == "layer2":
        ctrl = K668Controller(mock=args.mock, enable_hooks=False)
        ctrl.start()
        try:
            ctrl.bind_layer2_key(args.key)
            print("Disabled Layer-2 trigger key." if args.key == "off" else f"Bound '{args.key}' -> F24 for Unlimited Software Layer-2.")
        finally:
            ctrl.stop()
        return 0

    if args.cmd == "serve":
        ctrl = K668Controller(mock=args.mock, enable_hooks=not args.no_hooks)
        ctrl.start()
        server, port = start_http_server(ctrl, host=args.host, port=args.port)
        url = f"http://{args.host}:{port}"
        print(f"Redragon K668 Studio listening at {url} (connected={ctrl.device.is_open})")
        if args.open_ui:
            open_app_window(url)

        stop_evt = threading.Event()

        def _cleanup(*_):
            stop_evt.set()

        signal.signal(signal.SIGINT, _cleanup)
        signal.signal(signal.SIGTERM, _cleanup)

        try:
            if args.tray and sys.platform == "win32":
                run_windows_tray(ctrl, url, open_app_window, _cleanup)
            else:
                while not stop_evt.is_set():
                    stop_evt.wait(0.5)
        finally:
            server.shutdown()
            server.server_close()
            ctrl.stop()
        return 0

    if args.cmd == "macros":
        ctrl = K668Controller(mock=True, enable_hooks=False)
        if args.action == "list":
            items = ctrl.macro_engine.list_macros()
            if args.json:
                print(json.dumps(items, indent=2))
            else:
                for m in items:
                    print(f"{m['id']:<24} trigger={m['trigger_key']:<8} mode={m['play_mode']:<10} enabled={m['enabled']}  {m['name']}")
            return 0
        ok = ctrl.macro_engine.run_macro(args.macro_id)
        if not ok:
            print(f"Macro not found: {args.macro_id}", file=sys.stderr)
            return 1
        time.sleep(0.35)
        ctrl.macro_engine.stop_all()
        return 0

    with K668Device(create_transport(prefer_mock=args.mock)) as dev:
        if args.cmd == "info":
            pw = dev.read_password()
            info = {"device": dev.transport.device_info(), "password_hex": pw.hex()}
            print(json.dumps(info, indent=2))
            return 0

        if args.cmd == "status":
            st = dev.read_full_state()
            if args.json:
                print(json.dumps(st, indent=2))
            else:
                l = st["lighting"]
                s = l["active_settings"]
                print(f"Device: {st['device'].get('product')} ({st['device'].get('vid')}:{st['device'].get('pid')})")
                print(f"Active Mode: #{l['active_hw']} {l['active_name']} | speed={s['speed']} bright={s['brightness']} rainbow={bool(s['rainbow'])} color_slot={s['color']}")
                fn = st.get("fn_slots", {})
                print(f"Hardware Fn Slots: {fn.get('used', 0)}/{fn.get('total', 48)} used ({fn.get('free', 0)} free)")
                diffs = [k for k in st["keys"] if k["normal"]["code"] != k["default_code"]]
                print(f"Custom Key Overrides: {len(diffs)}")
                for k in diffs:
                    print(f"  {k['id']:<10} ({k['label']}) -> {k['normal']['label']} (0x{k['normal']['code']:08x})")
            return 0

        if args.cmd == "rgb":
            rainbow_arg = True if args.rainbow else (False if args.solid_color else None)
            cfg = dev.set_lighting_mode(
                args.mode,
                speed=args.speed,
                brightness=args.brightness,
                color=args.color,
                rainbow=rainbow_arg,
            )
            print(json.dumps(cfg.to_dict(), indent=2) if args.json else f"Applied {cfg.active_mode().name} (#{cfg.active_hw})")
            return 0

        if args.cmd == "palette":
            mode = resolve_led_mode(args.mode)
            cols = [parse_hex_color(c) for c in args.colors[:7]]
            res = dev.set_palettes({mode.hw: cols})
            print(json.dumps(res.get(mode.hw, []), indent=2) if args.json else f"Updated palette for {mode.name}")
            return 0

        if args.cmd == "custom":
            colors: Dict[int, int] = {} if args.clear else dev.read_custom_led_preset(args.preset)
            if args.fill:
                fill_rgb = parse_hex_color(args.fill)
                for k in KEY_BY_ID.values():
                    colors[k.matrix_idx] = fill_rgb
            for spec in args.set:
                if "=" not in spec:
                    raise ValueError(f"Expected key=#RRGGBB, got {spec!r}")
                kref, hex_s = spec.split("=", 1)
                kref = kref.strip().lower()
                if kref not in KEY_BY_ID:
                    raise ValueError(f"Unknown key id: {kref!r}")
                rgb = parse_hex_color(hex_s)
                if rgb == 0:
                    colors.pop(KEY_BY_ID[kref].matrix_idx, None)
                else:
                    colors[KEY_BY_ID[kref].matrix_idx] = rgb
            res = dev.set_custom_led_preset(args.preset, colors, activate=not args.no_activate)
            print(f"Saved CM{args.preset} ({sum(1 for v in res.values() if v)} lit keys)")
            return 0

        if args.cmd == "remap":
            key_ref = args.key.strip().lower()
            target = args.binding
            if args.layer == "fn" and target.strip().lower() in ("clear", "free"):
                dev.clear_fn_slot(key_ref)
                print(f"Cleared & freed Fn slot on {key_ref}")
                return 0
            if target.strip().lower() == "default":
                if key_ref not in KEY_BY_ID:
                    raise ValueError(f"Unknown key id: {key_ref!r}")
                target = KEY_BY_ID[key_ref].default_code
            dev.set_key_bindings({key_ref: target}, layer=args.layer)
            print(f"Remapped {key_ref} ({args.layer}) -> {target}")
            return 0

        if args.cmd == "mkeys":
            if args.action == "f13":
                dev.bind_m_keys_f13_f16()
                print("M1..M4 remapped in hardware to F13..F16")
            else:
                dev.restore_m_keys_factory()
                print("M1..M4 restored to factory Mute / Calc / Win+L / Win+D")
            return 0

        if args.cmd == "backup":
            p = dev.create_backup(args.tag)
            print(str(p))
            return 0

        if args.cmd == "restore":
            dev.restore_backup(args.path)
            print(f"Restored flash blocks from {args.path}")
            return 0

        if args.cmd == "live":
            mon = GlobalInputMonitor()
            eng = LiveEffectEngine(
                dev,
                active_app_provider=get_active_app_info,
                active_mods_provider=mon.active_modifiers,
            )
            if not args.no_hooks:
                mon.add_callback(lambda et, k, d, _m: (eng.trigger_key(k) if (et == "key" and d) else None) or False)
                mon.start()
            eng.update_config({
                "enabled": True,
                "effect": args.effect,
                "speed": args.speed,
                "brightness": args.brightness,
                "color1": args.color1,
                "color2": args.color2,
                "reactive_mode": args.reactive,
                "shortcut_highlighting": not args.no_shortcuts,
            })
            print(f"Streaming '{args.effect}' live over COL08 (Ctrl+C to stop)...")
            try:
                if args.duration > 0:
                    time.sleep(args.duration)
                else:
                    while True:
                        time.sleep(0.5)
            except KeyboardInterrupt:
                pass
            finally:
                eng.stop()
                mon.stop()
            return 0

    return 0


def unified_main(argv: Optional[Sequence[str]] = None) -> int:
    """
    Single-binary entrypoint for both PyQt6 Desktop Studio and CLI commands.

    - Double-click / no args / `--minimized` -> launches PyQt6 Studio GUI.
    - Any CLI subcommand (e.g. `status`, `info`, `rgb`, `autostart`) or `-h/--help` -> CLI mode.
    """
    raw = [a for a in (sys.argv[1:] if argv is None else argv) if not a.startswith("-psn_")]

    if any(a in ("-h", "--help") for a in raw):
        ensure_windows_console()
        if any(a in CLI_SUBCOMMANDS for a in raw):
            return main(raw)
        p = argparse.ArgumentParser(
            prog="RedragonK668Driver",
            description=(
                "Redragon K668 Open-Source Driver — Unified Studio GUI & CLI.\n"
                "Run without a subcommand to launch the Desktop Studio, or pass a CLI subcommand."
            ),
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        p.add_argument("--minimized", action="store_true", help="Start Studio GUI minimized in the system tray")
        p.add_argument("--mock", action="store_true", help="Use in-memory simulated K668 instead of USB HID")
        p.add_argument("--no-hooks", action="store_true", help="Start GUI without global input hooks")
        p.add_argument("--no-tray", action="store_true", help="Exit completely on window close instead of minimizing to tray")
        p.add_argument("--legacy-tk", action="store_true", help="Fallback to legacy tkinter GUI")
        p.epilog = "CLI subcommands: " + ", ".join(sorted(CLI_SUBCOMMANDS)) + "\nExample: RedragonK668Driver status --json"
        p.print_help()
        return 0

    if any(a in CLI_SUBCOMMANDS for a in raw):
        return main(raw)

    p = argparse.ArgumentParser(prog="RedragonK668Driver", add_help=False)
    p.add_argument("--minimized", action="store_true")
    p.add_argument("--mock", action="store_true")
    p.add_argument("--no-hooks", action="store_true")
    p.add_argument("--no-tray", action="store_true")
    p.add_argument("--legacy-tk", action="store_true")
    args, unknown = p.parse_known_args(raw)
    if unknown:
        ensure_windows_console()
        return main(raw)

    if args.legacy_tk:
        from k668.gui import launch_gui
        launch_gui(mock=args.mock, enable_hooks=not args.no_hooks, with_tray=not args.no_tray)
    else:
        from k668.qt_gui import launch_qt_gui
        launch_qt_gui(
            mock=args.mock,
            enable_hooks=not args.no_hooks,
            with_tray=not args.no_tray,
            minimized=args.minimized,
        )
    return 0
