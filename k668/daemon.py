"""
Unified Redragon K668 background controller, local HTTP/JSON API server, and optional Windows tray.

Coordinates:
- K668Device (hardware flash RGB, 7-color palettes, CM1-CM4 presets, keymap & Fn layer)
- LiveEffectEngine (~25 FPS Report 0x08 per-key streaming + reactive typing + shortcut highlights)
- GlobalInputMonitor + MacroEngine (Win32 hooks/SendInput or Linux evdev/uinput)
- Profile store & local web dashboard API (127.0.0.1:38668)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .autostart import get_autostart_status, set_autostart
from .effects import (
    LIVE_EFFECT_CATALOG,
    REACTIVE_CATALOG,
    LiveEffectEngine,
    LiveEffectState,
    parse_hex_color,
)
from .hid_transport import K668Device, create_transport, get_config_dir
from .input_hooks import GlobalInputMonitor, InputSender, get_active_app_info
from .macros import MacroEngine
from .protocol import (
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_MATRIX,
    LED_MODES,
    remap_catalog,
    resolve_led_mode,
)

DEFAULT_PORT = 38668
UI_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "ui"


class K668Controller:
    """High-level coordinator tying HID device, live RGB engine, input hooks, and macro engine together."""

    def __init__(
        self,
        *,
        mock: bool = False,
        device: Optional[K668Device] = None,
        sender: Optional[InputSender] = None,
        enable_hooks: bool = True,
        config_dir: Optional[Path] = None,
    ) -> None:
        self.config_dir = config_dir or get_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_path = self.config_dir / "profiles.json"
        self.live_cfg_path = self.config_dir / "live_config.json"

        self.device = device or K668Device(
            create_transport(prefer_mock=mock),
            backup_dir=self.config_dir / "backups",
        )
        self.monitor = GlobalInputMonitor()
        self.live_engine = LiveEffectEngine(
            self.device,
            active_app_provider=get_active_app_info,
            active_mods_provider=self.monitor.active_modifiers,
        )
        self.macro_engine = MacroEngine(
            sender=sender,
            store_path=self.config_dir / "macros.json",
            app_provider=get_active_app_info,
        )
        self._enable_hooks = enable_hooks
        self._profiles: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._last_error: Optional[str] = None
        self._hw_state_cache: Optional[Dict[str, Any]] = None

        self.monitor.add_callback(self._on_global_input)
        self._load_persistent_settings()
        self.monitor.set_layer2_key(self.macro_engine.layer2_trigger if self.macro_engine.layer2_enabled else None)

    def _on_global_input(self, ev_type: str, target_id: str, is_down: bool, active_mods) -> bool:
        if ev_type == "key" and is_down:
            self.live_engine.trigger_key(target_id)
        return self.macro_engine.handle_input_event(ev_type, target_id, is_down, active_mods)

    def _load_persistent_settings(self) -> None:
        if self.live_cfg_path.exists():
            try:
                data = json.loads(self.live_cfg_path.read_text(encoding="utf-8"))
                self.live_engine.state = LiveEffectState.from_dict(data)
            except Exception:
                pass
        if self.profiles_path.exists():
            try:
                raw = json.loads(self.profiles_path.read_text(encoding="utf-8"))
                self._profiles = raw.get("profiles", {})
            except Exception:
                self._profiles = {}

    def _save_live_config(self) -> None:
        try:
            self.live_cfg_path.write_text(
                json.dumps(self.live_engine.state.to_dict(), indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_profiles_file(self) -> None:
        self.profiles_path.write_text(
            json.dumps({"schema": 1, "profiles": self._profiles}, indent=2),
            encoding="utf-8",
        )

    def start(self) -> None:
        try:
            if not self.device.is_open:
                self.device.open()
            self._hw_state_cache = self.device.read_full_state()
            self._last_error = None
        except Exception as exc:
            self._last_error = str(exc)

        if self._enable_hooks:
            self.monitor.start()
        if self.live_engine.state.enabled:
            self.live_engine.start()

    def stop(self) -> None:
        self.macro_engine.stop_all()
        self.live_engine.stop()
        self.monitor.stop()
        self.device.close()

    def reconnect_device(self) -> Dict[str, Any]:
        with self._lock:
            self.device.close()
            self.device.open()
            self._hw_state_cache = self.device.read_full_state()
            self._last_error = None
            return self._hw_state_cache

    def _refresh_hw_state(self) -> Dict[str, Any]:
        if not self.device.is_open:
            self.device.open()
        st = self.device.read_full_state()
        self._hw_state_cache = st
        self._last_error = None
        return st

    def _restore_hw_mode_after_live_stop(self) -> None:
        try:
            if not self.device.is_open:
                return
            g = self.device.read_general()
            s = g.mode_settings.get(g.active_hw, {})
            # Force writing back 0xB6 cleanly so firmware exits transient 0x08 stream override
            raw = self.device.read_general_payload()
            from .protocol import CMD_GENERAL_WRITE, ADDR_GENERAL
            self.device._write_block_raw(CMD_GENERAL_WRITE, ADDR_GENERAL, 0x00, raw, verify=False)
            self._hw_state_cache = self.device.read_full_state()
            _ = s
        except Exception:
            pass

    def get_full_state(self, refresh: bool = False) -> Dict[str, Any]:
        with self._lock:
            hw_state = self._hw_state_cache
            if refresh or (hw_state is None and self.device.is_open):
                try:
                    hw_state = self._refresh_hw_state()
                except Exception as exc:
                    self._last_error = str(exc)

            return {
                "connected": self.device.is_open,
                "error": self._last_error,
                "hooks_running": self.monitor.is_running(),
                "hardware": hw_state,
                "led_modes": [
                    {
                        "hw": m.hw,
                        "name": m.name,
                        "slug": m.slug,
                        "has_speed": m.has_speed,
                        "has_brightness": m.has_brightness,
                        "has_color": m.has_color,
                        "has_random": m.has_random,
                    }
                    for m in LED_MODES
                ],
                "live_catalog": list(LIVE_EFFECT_CATALOG),
                "reactive_catalog": list(REACTIVE_CATALOG),
                "remap_catalog": remap_catalog(),
                "layout": [k.to_dict() for k in K668_KEYS],
                "live": self.live_engine.get_state(),
                "macros": self.macro_engine.list_macros(),
                "recording": self.macro_engine.get_recording_state(),
                "macro_logs": list(self.macro_engine.execution_log[-15:]),
                "backups": self.device.list_backups(),
                "profiles": [
                    {"name": name, "created_utc": p.get("created_utc", "")}
                    for name, p in sorted(self._profiles.items())
                ],
                "autostart": get_autostart_status(),
            }

    def get_live_preview(self) -> Dict[str, Any]:
        # Re-render a preview snapshot synchronously if stream thread is off
        if not self.live_engine.state.enabled:
            self.live_engine.render_frame()
        return {
            "connected": self.device.is_open,
            "hooks_running": self.monitor.is_running(),
            "live": self.live_engine.get_state(),
            "recording": self.macro_engine.get_recording_state(),
            "macro_logs": list(self.macro_engine.execution_log[-15:]),
        }

    # --- Actions ---

    def apply_hw_mode(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if body.get("pause_live", True) and self.live_engine.state.enabled:
            self.live_engine.set_enabled(False)
            self._save_live_config()
        hw = body.get("hw", body.get("mode", 1))
        mode = resolve_led_mode(hw)
        speed = body.get("speed")
        bright = body.get("brightness")
        color = body.get("color")
        rainbow = body.get("rainbow")
        custom_preset = body.get("custom_preset_byte")
        pal_raw = body.get("palette")
        pal = [parse_hex_color(c) for c in pal_raw] if isinstance(pal_raw, list) else None

        with self._lock:
            self.device.set_lighting_mode(
                mode.hw,
                speed=int(speed) if speed is not None else None,
                brightness=int(bright) if bright is not None else None,
                color=int(color) if color is not None else None,
                rainbow=bool(rainbow) if rainbow is not None else None,
                palette=pal,
                custom_preset_byte=int(custom_preset) if custom_preset is not None else None,
            )
            return self._refresh_hw_state()

    def apply_hw_palette(self, body: Dict[str, Any]) -> Dict[str, Any]:
        hw = resolve_led_mode(body["hw"]).hw
        colors = [parse_hex_color(c) for c in body["colors"]]
        with self._lock:
            self.device.set_palettes({hw: colors})
            return self._refresh_hw_state()

    def apply_hw_custom_preset(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if self.live_engine.state.enabled:
            self.live_engine.set_enabled(False)
            self._save_live_config()
        preset = int(body.get("preset", 1))
        activate = bool(body.get("activate", True))
        raw_map = body.get("colors", {})
        by_mtx: Dict[int, int] = {}
        for ref, hexcol in raw_map.items():
            if str(ref).isdigit():
                mtx = int(ref)
            else:
                kdef = KEY_BY_ID.get(str(ref).lower())
                if kdef is None:
                    continue
                mtx = kdef.matrix_idx
            rgb = parse_hex_color(hexcol, 0x000000)
            if rgb != 0:
                by_mtx[mtx] = rgb
        with self._lock:
            self.device.set_custom_led_preset(preset, by_mtx, activate=activate)
            return self._refresh_hw_state()

    def apply_hw_keymap(self, body: Dict[str, Any]) -> Dict[str, Any]:
        layer = str(body.get("layer", "normal"))
        bindings = body.get("bindings", {})
        with self._lock:
            self.device.set_key_bindings(bindings, layer=layer)
            return self._refresh_hw_state()

    def apply_m_keys_action(self, action: str) -> Dict[str, Any]:
        with self._lock:
            if action == "f13_f16":
                self.device.bind_m_keys_f13_f16()
            elif action == "factory":
                self.device.restore_m_keys_factory()
            else:
                raise ValueError(f"Unknown M-key action: {action!r}")
            return self._refresh_hw_state()

    def clear_fn_slot(self, key_id: str) -> Dict[str, Any]:
        with self._lock:
            self.device.clear_fn_slot(key_id)
            return self._refresh_hw_state()

    def bind_fn_macro(self, body: Dict[str, Any]) -> Dict[str, Any]:
        key_id = str(body.get("key_id", "")).strip().lower()
        if not key_id:
            raise ValueError("key_id is required")
        preferred_f = body.get("preferred_f_key")
        with self._lock:
            res = self.device.bind_fn_macro_key(key_id, preferred_f_key=preferred_f)
            macro_id = str(body.get("macro_id", "")).strip()
            linked_macro = None
            if macro_id and macro_id in self.macro_engine.macros:
                m = self.macro_engine.macros[macro_id].to_dict()
                m["trigger_key"] = res["trigger_key"]
                m["enabled"] = True
                m["suppress_trigger"] = True
                linked_macro = self.macro_engine.upsert_macro(m).to_dict()
            elif body.get("create_macro"):
                linked_macro = self.macro_engine.upsert_macro({
                    "name": body.get("name") or f"Fn + {key_id.upper()} Macro",
                    "enabled": True,
                    "trigger_key": res["trigger_key"],
                    "play_mode": "once",
                    "suppress_trigger": True,
                    "steps": [{"type": "key_tap", "key": "Ctrl+C"}],
                }).to_dict()
            hw = self._refresh_hw_state()
            return {
                "binding": res,
                "macro": linked_macro,
                "macros": self.macro_engine.list_macros(),
                "hardware": hw,
            }

    def bind_layer2_key(self, key_id: str) -> Dict[str, Any]:
        """
        Turn a spare physical key (e.g. 'menu', 'ralt', 'caps', 'm4') into F24 in hardware flash
        (uses 0 of the 48 hardware Fn slots!), unlocking Unlimited Layer-2 on all 108 keys.
        Pass 'off' to reset known F24 assignments back to defaults cleanly.
        """
        kid = key_id.strip().lower()
        with self._lock:
            if kid in ("off", "none", "disable"):
                matrix = self.device.read_keymap()
                f24_code = 0x73000000  # F24 HID usage 0x73
                restores = {}
                for k in K668_KEYS:
                    if matrix[k.matrix_idx] == f24_code:
                        restores[k.id] = k.default_code
                if restores:
                    self.device.set_key_bindings(restores, layer="normal")
                self.macro_engine.layer2_enabled = False
                self.macro_engine.save()
                self.monitor.set_layer2_key(None)
                return self._refresh_hw_state()

            self.device.set_key_bindings({kid: "F24"}, layer="normal")
            self.macro_engine.layer2_enabled = True
            self.macro_engine.layer2_trigger = "f24"
            self.macro_engine.save()
            self.monitor.set_layer2_key("f24")
            return self._refresh_hw_state()

    def update_live_config(self, body: Dict[str, Any]) -> Dict[str, Any]:
        was_enabled = self.live_engine.state.enabled
        st = self.live_engine.update_config(body)
        self._save_live_config()
        now_enabled = self.live_engine.state.enabled
        if was_enabled and not now_enabled:
            self._restore_hw_mode_after_live_stop()
        return st

    def paint_live_keys(self, body: Dict[str, Any]) -> Dict[str, Any]:
        colors = body.get("colors", {})
        switch_to_paint = bool(body.get("switch_to_paint", True))
        st = self.live_engine.paint_keys(colors, switch_to_paint=switch_to_paint)
        self._save_live_config()
        return st

    def save_profile(self, name: str) -> List[Dict[str, Any]]:
        clean = name.strip()
        if not clean:
            raise ValueError("Profile name is required")
        with self._lock:
            hw = self._refresh_hw_state()
            keymap_sparse = {}
            for k in hw.get("keys", []):
                if k["normal"]["code"] != k["default_code"]:
                    keymap_sparse[k["id"]] = k["normal"]["code"]
            self._profiles[clean] = {
                "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "lighting": hw["lighting"],
                "palettes": hw["palettes"],
                "keymap_normal": keymap_sparse,
                "live": self.live_engine.state.to_dict(),
                "enabled_macros": [m.id for m in self.macro_engine.macros.values() if m.enabled],
            }
            self._save_profiles_file()
            return [{"name": n, "created_utc": p.get("created_utc", "")} for n, p in sorted(self._profiles.items())]

    def apply_profile(self, name: str) -> Dict[str, Any]:
        with self._lock:
            prof = self._profiles.get(name)
            if prof is None:
                raise KeyError(f"Profile {name!r} not found")
            # Apply Live Studio state & macro enable flags
            if "live" in prof:
                self.update_live_config(prof["live"])
            if "enabled_macros" in prof:
                enabled_ids = set(prof["enabled_macros"])
                for m in self.macro_engine.macros.values():
                    m.enabled = m.id in enabled_ids
                self.macro_engine.save()
            # Apply hardware palette & lighting
            l = prof.get("lighting", {})
            active_hw = int(l.get("active_hw", 1))
            active_s = l.get("active_settings", {})
            if not self.live_engine.state.enabled and self.device.is_open:
                self.device.set_lighting_mode(
                    active_hw,
                    speed=active_s.get("speed"),
                    brightness=active_s.get("brightness"),
                    color=active_s.get("color"),
                    rainbow=bool(active_s.get("rainbow", False)),
                )
            return self.get_full_state(refresh=True)

    def delete_profile(self, name: str) -> List[Dict[str, Any]]:
        with self._lock:
            self._profiles.pop(name, None)
            self._save_profiles_file()
            return [{"name": n, "created_utc": p.get("created_utc", "")} for n, p in sorted(self._profiles.items())]

    def get_autostart_status(self) -> Dict[str, Any]:
        """Return current OS boot auto-start configuration."""
        return get_autostart_status()

    def set_autostart(self, enabled: bool, *, minimized: bool = True) -> Dict[str, Any]:
        """Enable or disable OS boot auto-start (minimized to tray by default)."""
        return set_autostart(enabled, minimized=minimized)


# ---------------------------------------------------------------------------
# Local HTTP + JSON REST Server
# ---------------------------------------------------------------------------

def make_http_handler(controller: K668Controller, ui_dir: Path = UI_DIR):
    """Build a ThreadingHTTPServer request handler bound to `controller`."""

    class K668HttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return  # keep console clean in background/daemon mode

        def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 4 * 1024 * 1024))
            return json.loads(raw.decode("utf-8"))

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            target = (ui_dir / clean).resolve()
            try:
                target.relative_to(ui_dir.resolve())
            except ValueError:
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return
            if not target.is_file():
                target = (ui_dir / "index.html").resolve()
                if not target.is_file():
                    self._send_json({"error": "UI assets not found"}, HTTPStatus.NOT_FOUND)
                    return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/state":
                    refresh = "refresh=1" in (parsed.query or "")
                    self._send_json(controller.get_full_state(refresh=refresh))
                elif path == "/api/live/preview":
                    self._send_json(controller.get_live_preview())
                elif path == "/api/health":
                    self._send_json({"ok": True, "connected": controller.device.is_open})
                else:
                    self._serve_static(path)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
                if path == "/api/reconnect":
                    hw = controller.reconnect_device()
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/mode":
                    hw = controller.apply_hw_mode(body)
                    self._send_json({"ok": True, "hardware": hw, "live": controller.live_engine.get_state()})
                elif path == "/api/hw/palette":
                    hw = controller.apply_hw_palette(body)
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/custom":
                    hw = controller.apply_hw_custom_preset(body)
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/keymap":
                    hw = controller.apply_hw_keymap(body)
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/keymap/m_keys":
                    hw = controller.apply_m_keys_action(str(body.get("action", "f13_f16")))
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/fn_clear":
                    hw = controller.clear_fn_slot(str(body.get("key_id", "")))
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/hw/fn_macro":
                    out = controller.bind_fn_macro(body)
                    self._send_json({"ok": True, **out})
                elif path == "/api/hw/backup":
                    p = controller.device.create_backup(str(body.get("tag", "ui")))
                    self._send_json({"ok": True, "path": str(p), "backups": controller.device.list_backups()})
                elif path == "/api/hw/restore":
                    controller.device.restore_backup(body["path"])
                    hw = controller._refresh_hw_state()
                    self._send_json({"ok": True, "hardware": hw})
                elif path == "/api/live/config":
                    st = controller.update_live_config(body)
                    self._send_json({"ok": True, "live": st})
                elif path == "/api/live/paint":
                    st = controller.paint_live_keys(body)
                    self._send_json({"ok": True, "live": st})
                elif path == "/api/live/keypress":
                    controller.live_engine.trigger_key(body.get("key_id", "space"))
                    self._send_json({"ok": True})
                elif path == "/api/macros/upsert":
                    m = controller.macro_engine.upsert_macro(body)
                    self._send_json({"ok": True, "macro": m.to_dict(), "macros": controller.macro_engine.list_macros()})
                elif path == "/api/macros/delete":
                    ok = controller.macro_engine.delete_macro(str(body.get("id", "")))
                    self._send_json({"ok": ok, "macros": controller.macro_engine.list_macros()})
                elif path == "/api/macros/run":
                    ok = controller.macro_engine.run_macro(str(body.get("id", "")))
                    self._send_json({"ok": ok})
                elif path == "/api/macros/stop":
                    mid = body.get("id")
                    if mid:
                        controller.macro_engine.stop_macro(str(mid))
                    else:
                        controller.macro_engine.stop_all()
                    self._send_json({"ok": True})
                elif path == "/api/macros/record":
                    act = body.get("action", "stop")
                    if act == "start":
                        controller.macro_engine.start_recording(
                            include_mouse=bool(body.get("include_mouse", False)),
                            stop_key=str(body.get("stop_key", "esc")),
                        )
                        self._send_json({"ok": True, "recording": controller.macro_engine.get_recording_state()})
                    else:
                        steps = controller.macro_engine.stop_recording()
                        self._send_json({"ok": True, "steps": steps, "recording": controller.macro_engine.get_recording_state()})
                elif path == "/api/profiles/save":
                    profs = controller.save_profile(str(body.get("name", "")))
                    self._send_json({"ok": True, "profiles": profs})
                elif path == "/api/profiles/apply":
                    full = controller.apply_profile(str(body.get("name", "")))
                    self._send_json({"ok": True, "state": full})
                elif path == "/api/profiles/delete":
                    profs = controller.delete_profile(str(body.get("name", "")))
                    self._send_json({"ok": True, "profiles": profs})
                elif path == "/api/autostart":
                    st = controller.set_autostart(bool(body.get("enabled", True)), minimized=bool(body.get("minimized", True)))
                    self._send_json({"ok": True, "autostart": st})
                else:
                    self._send_json({"error": f"Unknown API endpoint: {path}"}, HTTPStatus.NOT_FOUND)
            except KeyError as exc:
                self._send_json({"error": f"Missing or unknown key: {exc}"}, HTTPStatus.BAD_REQUEST)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return K668HttpHandler


def start_http_server(
    controller: K668Controller,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    ui_dir: Path = UI_DIR,
) -> Tuple[ThreadingHTTPServer, int]:
    """Start local web server on `host:port` (pass port=0 for OS-chosen ephemeral port)."""
    server = ThreadingHTTPServer((host, port), make_http_handler(controller, ui_dir=ui_dir))
    actual_port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, name="k668-http", daemon=True)
    t.start()
    return server, actual_port


# ---------------------------------------------------------------------------
# Optional Zero-Dependency Windows System Tray Icon
# ---------------------------------------------------------------------------

def run_windows_tray(controller: K668Controller, url: str, on_open_ui, on_exit_cb) -> None:
    """Display a minimal Windows system tray icon with quick actions (blocking until Exit)."""
    if sys.platform != "win32":
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONDBLCLK = 0x0203
    WM_DESTROY = 0x0002
    NIM_ADD, NIM_DELETE = 0x00, 0x02
    NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04

    ID_OPEN, ID_LIVE, ID_MKEYS, ID_PANIC, ID_EXIT = 1001, 1002, 1003, 1004, 1005

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", ctypes.c_void_p),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", ctypes.c_void_p),
            ("szTip", ctypes.c_wchar * 128),
        ]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p), ("message", wintypes.UINT),
            ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
            ("time", wintypes.DWORD), ("pt", POINT),
        ]

    user32.DefWindowProcW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.LoadIconW.restype = ctypes.c_void_p
    user32.CreatePopupMenu.restype = ctypes.c_void_p
    user32.AppendMenuW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    user32.DestroyMenu.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = ctypes.c_void_p

    nid_ref: List[NOTIFYICONDATAW] = []

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            if lparam == WM_LBUTTONDBLCLK:
                on_open_ui(url)
            elif lparam == WM_RBUTTONUP:
                hmenu = user32.CreatePopupMenu()
                live_lbl = "Disable Live RGB Stream" if controller.live_engine.state.enabled else "Enable Live RGB Stream"
                user32.AppendMenuW(hmenu, 0, ID_OPEN, "Open Redragon K668 Studio")
                user32.AppendMenuW(hmenu, 0, ID_LIVE, live_lbl)
                user32.AppendMenuW(hmenu, 0, ID_MKEYS, "Remap M1..M4 -> F13..F16")
                user32.AppendMenuW(hmenu, 0, ID_PANIC, "Stop All Active Macros")
                user32.AppendMenuW(hmenu, 0x0800, 0, None)  # separator
                user32.AppendMenuW(hmenu, 0, ID_EXIT, "Exit Driver Daemon")
                pt = POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                cmd = user32.TrackPopupMenu(hmenu, 0x0100 | 0x0020, pt.x, pt.y, 0, hwnd, None)
                user32.DestroyMenu(hmenu)
                if cmd == ID_OPEN:
                    on_open_ui(url)
                elif cmd == ID_LIVE:
                    controller.update_live_config({"enabled": not controller.live_engine.state.enabled})
                elif cmd == ID_MKEYS:
                    try:
                        controller.apply_m_keys_action("f13_f16")
                    except Exception:
                        pass
                elif cmd == ID_PANIC:
                    controller.macro_engine.stop_all()
                elif cmd == ID_EXIT:
                    user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            if nid_ref:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid_ref[0]))
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = k32.GetModuleHandleW(None)
    cls_name = "RedragonK668TrayClass"
    proc_cb = WNDPROC(wnd_proc)
    wc = WNDCLASSW(lpfnWndProc=proc_cb, hInstance=hinst, lpszClassName=cls_name)
    user32.RegisterClassW(ctypes.byref(wc))
    hwnd = user32.CreateWindowExW(0, cls_name, "Redragon K668 Driver", 0, 0, 0, 0, 0, None, None, hinst, None)
    hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION

    nid = NOTIFYICONDATAW(
        cbSize=ctypes.sizeof(NOTIFYICONDATAW),
        hWnd=hwnd,
        uID=1,
        uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP,
        uCallbackMessage=WM_TRAYICON,
        hIcon=hicon,
        szTip="Redragon K668 Open Driver (RGB + Macros)",
    )
    nid_ref.append(nid)
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    msg = MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        on_exit_cb()
