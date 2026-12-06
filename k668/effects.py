"""
Live per-key RGB animation, reactive keypress, and shortcut highlighting engine for K668.

Streams 382-byte Report 0x08 frames through K668Device's FrameCoalescer:
- Base layer: 12 real-time animations & custom 108-key painter (`static_paint`)
- Reactive layer: per-key highlight/fade, radial ripple wave, meteor beam, column flash
- Shortcut/App layer: Sinodragon-style foreground-app lighting & live modifier-hold shortcut keys
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
import math
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from .protocol import (
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_MATRIX,
    MATRIX_COLS,
    MATRIX_ROWS,
    MATRIX_SLOTS,
    PHOTO_H,
    PHOTO_W,
)


def parse_hex_color(value: object, default: int = 0xFFFFFF) -> int:
    """Parse '#RRGGBB', '0xRRGGBB', [r,g,b], or int into 24-bit 0xRRGGBB."""
    if isinstance(value, int):
        return value & 0xFFFFFF
    if isinstance(value, (list, tuple)) and len(value) == 3:
        r, g, b = (max(0, min(255, int(c))) for c in value)
        return (r << 16) | (g << 8) | b
    if isinstance(value, str):
        s = value.strip()
        if s.startswith("#"):
            s = s[1:]
        elif s.lower().startswith("0x"):
            s = s[2:]
        if len(s) == 6:
            try:
                return int(s, 16) & 0xFFFFFF
            except ValueError:
                pass
    return default & 0xFFFFFF


def fmt_hex(rgb: int) -> str:
    return f"#{rgb & 0xFFFFFF:06X}"


def hsv_to_rgb_int(h: float, s: float, v: float) -> int:
    """Convert normalized HSV in [0,1] to 24-bit 0xRRGGBB."""
    h = h % 1.0
    s = max(0.0, min(1.0, s))
    v = max(0.0, min(1.0, v))
    if s <= 0.0:
        c = int(v * 255)
        return (c << 16) | (c << 8) | c
    h6 = h * 6.0
    i = int(h6)
    f = h6 - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i %= 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return (int(r * 255) << 16) | (int(g * 255) << 8) | int(b * 255)


def lerp_rgb(c1: int, c2: int, t: float) -> int:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = (c1 >> 16) & 0xFF, (c1 >> 8) & 0xFF, c1 & 0xFF
    r2, g2, b2 = (c2 >> 16) & 0xFF, (c2 >> 8) & 0xFF, c2 & 0xFF
    r = int(r1 + (r2 - r1) * t)
    g = int(g1 + (g2 - g1) * t)
    b = int(b1 + (b2 - b1) * t)
    return (r << 16) | (g << 8) | b


def scale_rgb(c: int, factor: float) -> int:
    f = max(0.0, min(1.0, factor))
    r = int(((c >> 16) & 0xFF) * f)
    g = int(((c >> 8) & 0xFF) * f)
    b = int((c & 0xFF) * f)
    return (r << 16) | (g << 8) | b


def max_blend_rgb(base: int, overlay: int) -> int:
    br, bg, bb = (base >> 16) & 0xFF, (base >> 8) & 0xFF, base & 0xFF
    or_, og, ob = (overlay >> 16) & 0xFF, (overlay >> 8) & 0xFF, overlay & 0xFF
    return (max(br, or_) << 16) | (max(bg, og) << 8) | max(bb, ob)


# Precomputed normalized positions and perimeter path for 108 K668 keys
_KEY_NORM: Dict[int, Tuple[float, float]] = {
    k.matrix_idx: ((k.x + k.w * 0.5) / PHOTO_W, (k.y + k.h * 0.5) / PHOTO_H)
    for k in K668_KEYS
}
_ORDERED_KEYS = sorted(K668_KEYS, key=lambda k: (k.row, k.col))
_CHASE_INDEX: Dict[int, int] = {k.matrix_idx: i for i, k in enumerate(_ORDERED_KEYS)}


LIVE_EFFECT_CATALOG: Tuple[Dict[str, str], ...] = (
    {"id": "static_paint", "name": "Custom Paint"},
    {"id": "solid", "name": "Solid Color"},
    {"id": "rainbow_wave", "name": "Rainbow Wave"},
    {"id": "breathing", "name": "Breathing"},
    {"id": "gradient", "name": "Gradient"},
    {"id": "chase", "name": "Chase"},
    {"id": "marquee", "name": "Perimeter Marquee"},
    {"id": "matrix_rain", "name": "Matrix Rain"},
    {"id": "fire", "name": "Ember Fire"},
    {"id": "ocean", "name": "Ocean Tide"},
    {"id": "sunset", "name": "Warm Sunset"},
    {"id": "starlight", "name": "Starlight Twinkle"},
)

REACTIVE_CATALOG: Tuple[Dict[str, str], ...] = (
    {"id": "none", "name": "Disabled"},
    {"id": "highlight", "name": "Key Fade Highlight"},
    {"id": "ripple", "name": "Shockwave Ripple"},
    {"id": "meteor", "name": "Row/Col Beam"},
    {"id": "column_flash", "name": "Column Flash"},
)


def default_shortcut_rules() -> List[Dict[str, Any]]:
    """Built-in Sinodragon-inspired modifier & app shortcut highlighting rules."""
    return [
        {
            "id": "mod_ctrl",
            "name": "Ctrl Productivity",
            "enabled": True,
            "app_pattern": "",
            "modifiers": ["ctrl"],
            "color": "#00E5FF",
            "keys": ["c", "v", "x", "z", "y", "a", "s", "f", "p", "n", "w", "t", "tab"],
        },
        {
            "id": "mod_win",
            "name": "Windows Shortcuts",
            "enabled": True,
            "app_pattern": "",
            "modifiers": ["win"],
            "color": "#38BDF8",
            "keys": ["d", "e", "l", "r", "v", "i", "s", "tab", "left", "right", "up", "down"],
        },
        {
            "id": "mod_alt",
            "name": "Alt Switching",
            "enabled": True,
            "app_pattern": "",
            "modifiers": ["alt"],
            "color": "#F59E0B",
            "keys": ["tab", "f4", "enter", "left", "right"],
        },
        {
            "id": "app_code",
            "name": "Code Editor / Terminal",
            "enabled": True,
            "app_pattern": "code|cursor|pycharm|idea|terminal|powershell|wt",
            "modifiers": [],
            "color": "#22C55E",
            "keys": ["f5", "f9", "f10", "f11", "f12", "lctrl", "lshift", "m1", "m2", "m3", "m4"],
        },
        {
            "id": "app_gaming",
            "name": "Gaming WASD Cluster",
            "enabled": False,
            "app_pattern": "",
            "modifiers": [],
            "color": "#FF2E63",
            "keys": ["w", "a", "s", "d", "space", "lshift", "lctrl", "r", "e", "f", "1", "2", "3", "4"],
        },
    ]


@dataclass
class LiveEffectState:
    """Configuration for software live COL08 streaming."""

    enabled: bool = False
    effect: str = "rainbow_wave"
    speed: float = 0.55            # 0.05 .. 2.0
    brightness: float = 0.90       # 0.0 .. 1.0
    fps: int = 25                  # 5 .. 35 (25 prevents HID stutter)
    color1: str = "#FF3B30"
    color2: str = "#00A8FF"
    rainbow_breathing: bool = False
    per_key: Dict[str, str] = field(default_factory=dict)  # key_id -> #RRGGBB

    reactive_mode: str = "ripple"  # none, highlight, ripple, meteor, column_flash
    reactive_color: str = "#FFFFFF"
    reactive_rainbow: bool = True
    reactive_duration: float = 0.75

    shortcut_highlighting: bool = True
    shortcut_dim_bg: float = 0.22
    shortcut_rules: List[Dict[str, Any]] = field(default_factory=default_shortcut_rules)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LiveEffectState":
        base = cls()
        for k in (
            "enabled", "effect", "speed", "brightness", "fps", "color1", "color2",
            "rainbow_breathing", "per_key", "reactive_mode", "reactive_color",
            "reactive_rainbow", "reactive_duration", "shortcut_highlighting",
            "shortcut_dim_bg", "shortcut_rules",
        ):
            if k in data and data[k] is not None:
                setattr(base, k, data[k])
        return base


@dataclass
class _KeyPulse:
    matrix_idx: int
    nx: float
    ny: float
    col: int
    row: int
    created_at: float
    color: int


class LiveEffectEngine:
    """
    Renders per-key RGB frames cleanly and streams to K668Device when enabled.
    """

    def __init__(
        self,
        device,
        *,
        active_app_provider: Optional[Callable[[], str]] = None,
        active_mods_provider: Optional[Callable[[], Set[str]]] = None,
    ) -> None:
        self.device = device
        self.state = LiveEffectState()
        self._active_app_provider = active_app_provider or (lambda: "")
        self._active_mods_provider = active_mods_provider or (lambda: set())

        self._lock = threading.RLock()
        self._pulses: List[_KeyPulse] = []
        self._rng = random.Random(668)
        self._matrix_drops = [
            {"col": c, "y": self._rng.uniform(-6.0, 6.0), "speed": self._rng.uniform(2.5, 6.5)}
            for c in range(MATRIX_COLS)
        ]
        self._star_seeds = {
            k.matrix_idx: (self._rng.uniform(0.0, 6.28), self._rng.uniform(0.6, 2.1), self._rng.random())
            for k in K668_KEYS
        }
        self._last_frame_colors: Dict[int, int] = {k.matrix_idx: 0 for k in K668_KEYS}
        self._last_app_name = ""
        self._last_mods: Set[str] = set()

        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._t0 = time.monotonic()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._run_loop, name="k668-live-rgb", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None

    def set_enabled(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            self.state.enabled = bool(enabled)
            if self.state.enabled:
                self.device.reset_coalescer()
        if enabled:
            self.start()
        return self.get_state()

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for key in (
                "enabled", "effect", "speed", "brightness", "fps", "color1", "color2",
                "rainbow_breathing", "reactive_mode", "reactive_color", "reactive_rainbow",
                "reactive_duration", "shortcut_highlighting", "shortcut_dim_bg",
            ):
                if key in patch and patch[key] is not None:
                    setattr(self.state, key, patch[key])
            if "per_key" in patch and isinstance(patch["per_key"], dict):
                self.state.per_key = {
                    str(k): fmt_hex(parse_hex_color(v))
                    for k, v in patch["per_key"].items()
                }
            if "shortcut_rules" in patch and isinstance(patch["shortcut_rules"], list):
                self.state.shortcut_rules = patch["shortcut_rules"]
            was_enabled = self.state.enabled
            self.state.fps = max(5, min(35, int(self.state.fps)))
            self.state.speed = max(0.05, min(3.0, float(self.state.speed)))
            self.state.brightness = max(0.0, min(1.0, float(self.state.brightness)))
        if was_enabled:
            self.start()
        return self.get_state()

    def paint_keys(self, colors_by_key: Dict[str, str], *, switch_to_paint: bool = True) -> Dict[str, Any]:
        """Update per-key paint map (`{key_id_or_matrix: '#RRGGBB'}`)."""
        with self._lock:
            for kref, col in colors_by_key.items():
                if str(kref).isdigit() and int(kref) in KEY_BY_MATRIX:
                    kid = KEY_BY_MATRIX[int(kref)].id
                else:
                    kid = str(kref).lower()
                if kid in KEY_BY_ID:
                    self.state.per_key[kid] = fmt_hex(parse_hex_color(col))
            if switch_to_paint:
                self.state.effect = "static_paint"
        return self.get_state()

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "config": self.state.to_dict(),
                "active_app": self._last_app_name,
                "active_modifiers": sorted(self._last_mods),
                "preview": {KEY_BY_MATRIX[m].id: fmt_hex(rgb) for m, rgb in self._last_frame_colors.items() if m in KEY_BY_MATRIX},
            }

    def trigger_key(self, key_ref: str | int) -> None:
        """Register a physical/simulated keypress for reactive lighting."""
        kdef = None
        if isinstance(key_ref, int):
            kdef = KEY_BY_MATRIX.get(key_ref)
        elif str(key_ref).isdigit():
            kdef = KEY_BY_MATRIX.get(int(key_ref))
        else:
            kdef = KEY_BY_ID.get(str(key_ref).lower())
        if kdef is None:
            return
        with self._lock:
            if self.state.reactive_mode == "none":
                return
            nx, ny = _KEY_NORM[kdef.matrix_idx]
            if self.state.reactive_rainbow:
                hue = ((kdef.col / MATRIX_COLS) + (time.monotonic() - self._t0) * 0.25) % 1.0
                col = hsv_to_rgb_int(hue, 1.0, 1.0)
            else:
                col = parse_hex_color(self.state.reactive_color, 0xFFFFFF)
            self._pulses.append(
                _KeyPulse(kdef.matrix_idx, nx, ny, kdef.col, kdef.row, time.monotonic(), col)
            )
            if len(self._pulses) > 28:
                self._pulses = self._pulses[-28:]

    def render_frame(self, now: Optional[float] = None, app_name: Optional[str] = None, active_mods: Optional[Set[str]] = None) -> Dict[int, int]:
        """
        Compute one complete frame {matrix_idx: 0xRRGGBB} deterministically (without HID I/O).
        """
        t_now = time.monotonic() if now is None else now
        t = (t_now - self._t0)

        with self._lock:
            st = self.state
            speed = st.speed
            c1 = parse_hex_color(st.color1, 0xFF3B30)
            c2 = parse_hex_color(st.color2, 0x00A8FF)
            effect = st.effect
            per_key = dict(st.per_key)
            reactive_mode = st.reactive_mode
            reactive_dur = max(0.15, float(st.reactive_duration))
            shortcut_on = st.shortcut_highlighting
            dim_bg = max(0.05, min(1.0, float(st.shortcut_dim_bg)))
            rules = list(st.shortcut_rules)

            # Prune expired pulses
            cutoff = t_now - reactive_dur
            self._pulses = [p for p in self._pulses if p.created_at >= cutoff]
            pulses = list(self._pulses)

        if app_name is None:
            try:
                app_name = self._active_app_provider() or ""
            except Exception:
                app_name = ""
        if active_mods is None:
            try:
                active_mods = set(self._active_mods_provider())
            except Exception:
                active_mods = set()

        # 1. Base animation layer
        frame: Dict[int, int] = {}
        phase = t * speed

        if effect == "static_paint":
            for k in K668_KEYS:
                frame[k.matrix_idx] = parse_hex_color(per_key.get(k.id, "#111827"), 0x000000)

        elif effect == "solid":
            for k in K668_KEYS:
                frame[k.matrix_idx] = c1

        elif effect == "breathing":
            level = 0.5 - 0.5 * math.cos(phase * 2.2)
            col = hsv_to_rgb_int((phase * 0.12) % 1.0, 1.0, 1.0) if st.rainbow_breathing else c1
            val = scale_rgb(col, 0.08 + 0.92 * level)
            for k in K668_KEYS:
                frame[k.matrix_idx] = val

        elif effect == "gradient":
            for k in K668_KEYS:
                nx, _ = _KEY_NORM[k.matrix_idx]
                mix = 0.5 + 0.5 * math.sin((nx * math.pi) + phase * 1.4)
                frame[k.matrix_idx] = lerp_rgb(c1, c2, mix)

        elif effect == "chase":
            total = len(_ORDERED_KEYS)
            head = (phase * 28.0) % total
            tail = 10.0
            for k in K668_KEYS:
                idx = _CHASE_INDEX[k.matrix_idx]
                dist = (head - idx) % total
                if dist < tail:
                    lvl = 1.0 - (dist / tail)
                    frame[k.matrix_idx] = lerp_rgb(scale_rgb(c2, 0.15), c1, lvl * lvl)
                else:
                    frame[k.matrix_idx] = scale_rgb(c2, 0.12)

        elif effect == "marquee":
            cx, cy = 0.5, 0.5
            for k in K668_KEYS:
                nx, ny = _KEY_NORM[k.matrix_idx]
                is_edge = k.row in (0, 5) or k.col in (0, 20)
                ang = (math.atan2(ny - cy, nx - cx) / (2.0 * math.pi)) + phase * 0.35
                hue_rgb = hsv_to_rgb_int(ang % 1.0, 1.0, 1.0)
                frame[k.matrix_idx] = hue_rgb if is_edge else scale_rgb(hue_rgb, 0.25)

        elif effect == "matrix_rain":
            # Step virtual drop positions deterministically using phase
            drop_y = {}
            for d in self._matrix_drops:
                col_i = int(d["col"])
                head_y = (d["y"] + phase * d["speed"]) % 9.5
                drop_y[col_i] = head_y
            for k in K668_KEYS:
                dist = drop_y[k.col] - k.row
                if 0.0 <= dist <= 3.5:
                    intensity = max(0.0, 1.0 - dist / 3.5)
                    col = c1 if c1 != 0 else 0x00FF55
                    if dist < 0.7:
                        col = lerp_rgb(col, 0xCCFFDD, 0.6)
                    frame[k.matrix_idx] = scale_rgb(col, intensity)
                else:
                    frame[k.matrix_idx] = 0x001006

        elif effect == "fire":
            for k in K668_KEYS:
                nx, ny = _KEY_NORM[k.matrix_idx]
                flicker = (
                    0.5
                    + 0.3 * math.sin(nx * 14.0 + phase * 5.5)
                    + 0.2 * math.cos(ny * 9.0 - phase * 7.2 + k.col)
                )
                heat = max(0.0, min(1.0, (0.35 + 0.65 * ny) * flicker * 1.15))
                if heat > 0.72:
                    frame[k.matrix_idx] = lerp_rgb(0xFF4500, 0xFFD000, (heat - 0.72) / 0.28)
                elif heat > 0.35:
                    frame[k.matrix_idx] = lerp_rgb(0x660800, 0xFF4500, (heat - 0.35) / 0.37)
                else:
                    frame[k.matrix_idx] = scale_rgb(0x4A0500, heat / 0.35)

        elif effect == "ocean":
            for k in K668_KEYS:
                nx, ny = _KEY_NORM[k.matrix_idx]
                w = 0.5 + 0.5 * math.sin(nx * 6.5 - phase * 2.0 + math.cos(ny * 4.0 + phase))
                frame[k.matrix_idx] = lerp_rgb(0x021B4D, 0x00F5D4, w)

        elif effect == "sunset":
            for k in K668_KEYS:
                nx, ny = _KEY_NORM[k.matrix_idx]
                w = 0.5 + 0.5 * math.sin(ny * 3.5 + nx * 2.0 + phase * 1.1)
                frame[k.matrix_idx] = lerp_rgb(0xFF2E63, 0xFFB703, w)

        elif effect == "starlight":
            for k in K668_KEYS:
                p_off, freq, hue_jit = self._star_seeds[k.matrix_idx]
                tw = max(0.0, math.sin(phase * freq * 2.5 + p_off)) ** 3
                star_col = lerp_rgb(c1, c2, hue_jit)
                frame[k.matrix_idx] = max_blend_rgb(scale_rgb(c2, 0.08), scale_rgb(star_col, tw))

        else:  # rainbow_wave default
            for k in K668_KEYS:
                nx, ny = _KEY_NORM[k.matrix_idx]
                hue = (nx * 0.85 + ny * 0.15 - phase * 0.28) % 1.0
                frame[k.matrix_idx] = hsv_to_rgb_int(hue, 1.0, 1.0)

        # 2. Reactive Keypress Overlay
        if reactive_mode != "none" and pulses:
            for pulse in pulses:
                age = t_now - pulse.created_at
                prog = age / reactive_dur
                if prog < 0.0 or prog > 1.0:
                    continue
                fade = (1.0 - prog) ** 1.4

                if reactive_mode == "highlight":
                    ov = scale_rgb(pulse.color, fade)
                    frame[pulse.matrix_idx] = max_blend_rgb(frame[pulse.matrix_idx], ov)

                elif reactive_mode == "ripple":
                    radius = prog * 0.95
                    band = 0.13
                    for k in K668_KEYS:
                        kx, ky = _KEY_NORM[k.matrix_idx]
                        dist = math.hypot((kx - pulse.nx), (ky - pulse.ny) * 0.55)
                        delta = abs(dist - radius)
                        if delta < band:
                            w = (1.0 - delta / band) * fade
                            ov = scale_rgb(pulse.color, w)
                            frame[k.matrix_idx] = max_blend_rgb(frame[k.matrix_idx], ov)

                elif reactive_mode == "meteor":
                    beam_span = prog * 21.0
                    for k in K668_KEYS:
                        if k.row == pulse.row:
                            d = abs(k.col - pulse.col)
                            if d <= beam_span:
                                w = max(0.0, 1.0 - d / max(1.0, beam_span + 0.5)) * fade
                                frame[k.matrix_idx] = max_blend_rgb(frame[k.matrix_idx], scale_rgb(pulse.color, w))
                        elif k.col == pulse.col:
                            d = abs(k.row - pulse.row)
                            w = max(0.0, 1.0 - d / 5.0) * fade * 0.7
                            frame[k.matrix_idx] = max_blend_rgb(frame[k.matrix_idx], scale_rgb(pulse.color, w))

                elif reactive_mode == "column_flash":
                    for k in K668_KEYS:
                        if k.col == pulse.col:
                            d = abs(k.row - pulse.row)
                            w = max(0.0, (1.0 - d * 0.16)) * fade
                            frame[k.matrix_idx] = max_blend_rgb(frame[k.matrix_idx], scale_rgb(pulse.color, w))

        # 3. Sinodragon Foreground-App & Modifier-Combo Shortcut Highlighting
        if shortcut_on and rules:
            app_low = app_name.lower()
            mod_set = {m.lower() for m in active_mods}
            highlights: Dict[int, int] = {}
            any_mod_rule_matched = False

            for rule in rules:
                if not rule.get("enabled", True):
                    continue
                req_mods = {str(m).lower() for m in rule.get("modifiers", []) if str(m).strip()}
                if req_mods and not req_mods.issubset(mod_set):
                    continue
                pat = str(rule.get("app_pattern", "")).strip().lower()
                if pat:
                    tokens = [tok.strip() for tok in pat.split("|") if tok.strip()]
                    if not any(tok in app_low for tok in tokens):
                        continue
                if req_mods:
                    any_mod_rule_matched = True
                hl_col = parse_hex_color(rule.get("color", "#00E5FF"), 0x00E5FF)
                for key_id in rule.get("keys", []):
                    kdef = KEY_BY_ID.get(str(key_id).lower())
                    if kdef is not None:
                        highlights[kdef.matrix_idx] = hl_col

            if any_mod_rule_matched and dim_bg < 0.99:
                for mtx in frame:
                    frame[mtx] = scale_rgb(frame[mtx], dim_bg)
            for mtx, col in highlights.items():
                frame[mtx] = col

        with self._lock:
            self._last_frame_colors = dict(frame)
            self._last_app_name = app_name
            self._last_mods = set(active_mods)

        return frame

    def _run_loop(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                enabled = self.state.enabled
                fps = self.state.fps
                brightness = self.state.brightness

            if not enabled:
                self._stop_evt.wait(0.15)
                continue

            t_start = time.monotonic()
            try:
                if self.device.is_open:
                    colors = self.render_frame(now=t_start)
                    self.device.send_direct_colors(colors, master_brightness=brightness)
            except Exception:
                # Avoid crashing background stream loop on transient USB suspend/sleep
                self._stop_evt.wait(0.25)
                continue

            elapsed = time.monotonic() - t_start
            interval = 1.0 / max(1, fps)
            sleep_for = max(0.005, interval - elapsed)
            self._stop_evt.wait(sleep_for)
