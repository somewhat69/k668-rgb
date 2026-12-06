"""
Standard-library native desktop GUI (tkinter + tkinter.ttk) for Redragon K668 Trundle.

Zero third-party UI dependencies: uses Python's built-in tkinter, ttk, colorchooser,
messagebox, and Canvas for a crisp, fast, OS-native interface on Windows and Linux.
"""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, messagebox, simpledialog, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from .daemon import K668Controller
from .effects import LIVE_EFFECT_CATALOG, REACTIVE_CATALOG, parse_hex_color
from .protocol import (
    DEFAULT_PALETTE,
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_MATRIX,
    KEY_BY_VK,
    LED_MODES,
    PHOTO_H,
    PHOTO_W,
    remap_catalog,
)


def _enable_dpi_awareness() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _color_for_canvas(rgb_hex: str) -> str:
    s = (rgb_hex or "").strip()
    if len(s) == 7 and s.startswith("#"):
        return s
    return "#222938"


def _luminance(rgb_hex: str) -> float:
    c = parse_hex_color(rgb_hex, 0x222938)
    r, g, b = (c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


class KeyboardCanvas(ttk.Frame):
    """Responsive interactive 108-key ANSI Redragon K668 visual map."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_key_click: Callable[[str], None],
        on_key_drag: Callable[[str], None],
        on_hover: Callable[[Optional[str]], None],
    ) -> None:
        super().__init__(parent)
        self.on_key_click = on_key_click
        self.on_key_drag = on_key_drag
        self.on_hover = on_hover

        self.canvas = tk.Canvas(
            self,
            height=215,
            bg="#0f141e",
            highlightthickness=1,
            highlightbackground="#2b3448",
        )
        self.canvas.pack(fill="both", expand=True)

        self._rect_ids: Dict[str, int] = {}
        self._label_ids: Dict[str, int] = {}
        self._sub_ids: Dict[str, int] = {}
        self._dot_ids: Dict[str, int] = {}
        self._item_to_key: Dict[int, str] = {}
        self._colors: Dict[str, str] = {}
        self._sublabels: Dict[str, str] = {}
        self._dots: Dict[str, str] = {}
        self._selected_id: Optional[str] = None
        self._dragging = False
        self._last_drag_key: Optional[str] = None

        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self._handle_press)
        self.canvas.bind("<B1-Motion>", self._handle_drag)
        self.canvas.bind("<ButtonRelease-1>", self._handle_release)
        self.canvas.bind("<Motion>", self._handle_motion)
        self.canvas.bind("<Leave>", lambda _e: self.on_hover(None))
        self.canvas.after_idle(self.redraw)

    def _hit_test(self, x: int, y: int) -> Optional[str]:
        items = self.canvas.find_overlapping(x, y, x, y)
        for item in reversed(items):
            if item in self._item_to_key:
                return self._item_to_key[item]
        return None

    def _handle_press(self, event: tk.Event) -> None:
        self._dragging = True
        kid = self._hit_test(event.x, event.y)
        self._last_drag_key = kid
        if kid:
            self.on_key_click(kid)

    def _handle_drag(self, event: tk.Event) -> None:
        if not self._dragging:
            return
        kid = self._hit_test(event.x, event.y)
        if kid and kid != self._last_drag_key:
            self._last_drag_key = kid
            self.on_key_drag(kid)

    def _handle_release(self, _event: tk.Event) -> None:
        self._dragging = False
        self._last_drag_key = None

    def _handle_motion(self, event: tk.Event) -> None:
        self.on_hover(self._hit_test(event.x, event.y))

    def set_state(
        self,
        *,
        selected_id: Optional[str] = None,
        colors: Optional[Dict[str, str]] = None,
        sublabels: Optional[Dict[str, str]] = None,
        dots: Optional[Dict[str, str]] = None,
    ) -> None:
        self._selected_id = selected_id
        if colors is not None:
            self._colors = colors
        if sublabels is not None:
            self._sublabels = sublabels
        if dots is not None:
            self._dots = dots
        self._update_styles()

    def redraw(self) -> None:
        w = max(self.canvas.winfo_width(), 660)
        h = max(self.canvas.winfo_height(), 185)
        scale = min((w - 16) / PHOTO_W, (h - 14) / PHOTO_H)
        ox = (w - PHOTO_W * scale) / 2.0
        oy = (h - PHOTO_H * scale) / 2.0

        self.canvas.delete("all")
        self._rect_ids.clear()
        self._label_ids.clear()
        self._sub_ids.clear()
        self._dot_ids.clear()
        self._item_to_key.clear()

        font_sz = max(7, min(10, int(round(scale * 7.2))))
        sub_sz = max(6, font_sz - 2)

        for k in K668_KEYS:
            x1 = ox + k.x * scale
            y1 = oy + k.y * scale
            x2 = ox + (k.x + k.w) * scale
            y2 = oy + (k.y + k.h) * scale
            cx = (x1 + x2) / 2.0
            cy = (y1 + y2) / 2.0

            rid = self.canvas.create_rectangle(
                x1, y1, x2, y2, fill="#1f2737", outline="#38435c", width=1.5
            )
            tid = self.canvas.create_text(
                cx, cy - (4 * scale if self._sublabels.get(k.id) else 0),
                text=k.label, fill="#e2e8f0", font=("Segoe UI", font_sz, "bold"),
            )
            sid = self.canvas.create_text(
                cx, y2 - 5 * scale,
                text="", fill="#7dd3fc", font=("Segoe UI", sub_sz),
            )
            did = self.canvas.create_oval(
                x2 - 5.5 * scale, y1 + 2 * scale, x2 - 2 * scale, y1 + 5.5 * scale,
                fill="", outline="",
            )
            self._rect_ids[k.id] = rid
            self._label_ids[k.id] = tid
            self._sub_ids[k.id] = sid
            self._dot_ids[k.id] = did
            for item in (rid, tid, sid, did):
                self._item_to_key[item] = k.id

        self._update_styles()

    def _update_styles(self) -> None:
        if not self._rect_ids:
            return
        for k in K668_KEYS:
            kid = k.id
            rid = self._rect_ids[kid]
            tid = self._label_ids[kid]
            sid = self._sub_ids[kid]
            did = self._dot_ids[kid]

            col = self._colors.get(kid, "")
            fill = _color_for_canvas(col) if col and col != "#000000" else "#1f2737"
            is_sel = kid == self._selected_id
            outline = "#ffffff" if is_sel else (col if col and col != "#000000" else "#38435c")
            width = 2.6 if is_sel else 1.4
            txt_fill = "#0b0e14" if (col and col != "#000000" and _luminance(col) > 0.62) else "#f1f5f9"

            self.canvas.itemconfigure(rid, fill=fill, outline=outline, width=width)
            self.canvas.itemconfigure(tid, fill=txt_fill)

            sub = self._sublabels.get(kid, "")
            if len(sub) > 9:
                sub = sub[:8] + "…"
            self.canvas.itemconfigure(sid, text=sub)

            dot_col = self._dots.get(kid, "")
            self.canvas.itemconfigure(did, fill=dot_col, outline=dot_col)


_CAPTURE_IGNORED_KEYSYMS = {
    "Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R",
    "Super_L", "Super_R", "Win_L", "Win_R", "Meta_L", "Meta_R",
}

_CAPTURE_KEYSYM_ALIASES = {
    "Return": "Enter", "BackSpace": "Bksp", "Escape": "Esc", "space": "Space",
    "Delete": "Del", "Insert": "Ins", "Prior": "PgUp", "Next": "PgDn",
    "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
    "grave": "grave", "asciitilde": "grave", "Tab": "Tab", "Caps_Lock": "Caps",
    "Print": "PrtSc", "Scroll_Lock": "ScrLk", "Pause": "Pause",
    "bracketleft": "[", "bracketright": "]", "semicolon": ";", "apostrophe": "'",
    "comma": ",", "period": ".", "slash": "/", "backslash": "\\",
    "minus": "-", "equal": "=", "plus": "=", "underscore": "-",
    "KP_Enter": "kp_enter", "KP_Add": "kp_add", "KP_Subtract": "kp_sub",
    "KP_Multiply": "kp_mul", "KP_Divide": "kp_div", "Menu": "Menu", "App": "Menu",
}


def decode_tk_key_capture(
    keysym: str,
    keycode: int = 0,
    state: int = 0,
    *,
    platform_name: Optional[str] = None,
    win32_mods: Optional[Dict[str, bool]] = None,
) -> Optional[str]:
    """
    Decode a Tkinter `<KeyPress>` event into a canonical key/shortcut string (e.g. 'Ctrl+A').
    Carefully avoids the Windows Tkinter `0x0008` NumLock bitmask collision with X11 Mod1/Alt.
    """
    if keysym in _CAPTURE_IGNORED_KEYSYMS:
        return None

    plat = platform_name or sys.platform
    main = _CAPTURE_KEYSYM_ALIASES.get(keysym)
    if main is None:
        if plat == "win32" and keycode in KEY_BY_VK:
            main = KEY_BY_VK[keycode].label if len(KEY_BY_VK[keycode].label) == 1 else KEY_BY_VK[keycode].id
        elif len(keysym) == 1:
            main = keysym.upper()
        else:
            main = keysym

    mods: List[str] = []
    if plat == "win32":
        if win32_mods is not None:
            is_ctrl = bool(win32_mods.get("ctrl"))
            is_shift = bool(win32_mods.get("shift"))
            is_alt = bool(win32_mods.get("alt"))
            is_win = bool(win32_mods.get("win"))
        else:
            u32 = ctypes.windll.user32
            is_ctrl = bool(u32.GetKeyState(0x11) & 0x8000)
            is_shift = bool(u32.GetKeyState(0x10) & 0x8000)
            # Notice: on Windows Tkinter, 0x0008 is NumLock! Real Alt is GetKeyState(VK_MENU) or 0x20000.
            is_alt = bool((u32.GetKeyState(0x12) & 0x8000) or (state & 0x20000))
            is_win = bool((u32.GetKeyState(0x5B) & 0x8000) or (u32.GetKeyState(0x5C) & 0x8000))
        if is_ctrl:
            mods.append("Ctrl")
        if is_shift:
            mods.append("Shift")
        if is_alt:
            mods.append("Alt")
        if is_win:
            mods.append("Win")
    else:
        if state & 0x0004:
            mods.append("Ctrl")
        if state & 0x0001:
            mods.append("Shift")
        if state & 0x0008:
            mods.append("Alt")
        if state & 0x0040:
            mods.append("Win")

    return "+".join(mods + [main]) if mods else main


def _capture_key_combo_dialog(parent: tk.Misc, title: str = "Press Any Key or Shortcut") -> Optional[str]:
    """Modal dialog capturing a physical key or Ctrl/Shift/Alt/Win chord."""
    result: List[Optional[str]] = [None]
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.geometry("380x145")
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.grab_set()

    ttk.Label(
        dlg,
        text="Press the key or shortcut combo you want to assign\n(e.g. Ctrl+A, Ctrl+Shift+T, F13, Space):",
        justify="center",
        padding=16,
    ).pack(expand=True)
    ttk.Button(dlg, text="Cancel", command=dlg.destroy).pack(pady=(0, 12))

    def on_key(event: tk.Event) -> str:
        captured = decode_tk_key_capture(
            getattr(event, "keysym", ""),
            int(getattr(event, "keycode", 0) or 0),
            int(getattr(event, "state", 0) or 0),
        )
        if captured is None:
            return "break"
        result[0] = captured
        dlg.destroy()
        return "break"

    dlg.bind("<KeyPress>", on_key)
    dlg.focus_force()
    parent.wait_window(dlg)
    return result[0]


class K668DesktopApp:
    """Standard ttk desktop GUI driving K668Controller cleanly."""

    def __init__(self, controller: K668Controller, *, on_minimize_to_tray: Optional[Callable[[], None]] = None) -> None:
        self.ctrl = controller
        self.on_minimize_to_tray = on_minimize_to_tray
        self.full: Dict[str, Any] = {}
        self._bg_queue: "queue.Queue[Callable[[], None]]" = queue.Queue()

        self.root = tk.Tk()
        self.root.title("Redragon K668 Studio")
        self.root.geometry("1180x820")
        self.root.minsize(980, 680)
        self._configure_style()

        # Shared UI states
        self.var_conn = tk.StringVar(value="Connecting...")
        self.var_app = tk.StringVar(value="App: —")
        self.var_hover = tk.StringVar(value="Hover over any key to inspect Normal and Fn actions.")
        self.var_status = tk.StringVar(value="Ready.")
        self.var_light_source = tk.StringVar(value="hw")  # hw | live
        self.var_hw_mode = tk.IntVar(value=1)
        self.var_hw_speed = tk.IntVar(value=2)
        self.var_hw_bright = tk.IntVar(value=4)
        self.var_hw_rainbow = tk.BooleanVar(value=True)
        self.hw_color_slot = 0
        self.cm_slot_var = tk.IntVar(value=1)
        self.cm_brush = "#FF2E4C"
        self.cm_canvas: Dict[int, str] = {}

        # Live Studio state
        self.var_live_effect = tk.StringVar(value="rainbow_wave")
        self.var_live_reactive = tk.StringVar(value="ripple")
        self.var_live_speed = tk.DoubleVar(value=0.55)
        self.var_live_bright = tk.DoubleVar(value=0.90)
        self.var_live_rdur = tk.DoubleVar(value=0.75)
        self.var_live_fps = tk.IntVar(value=25)
        self.var_live_react_rainbow = tk.BooleanVar(value=True)
        self.live_c1 = "#FF3B30"
        self.live_c2 = "#00A8FF"
        self.live_rcolor = "#FFFFFF"
        self.live_paint_brush = "#00E5FF"

        # Remap state
        self.var_remap_layer = tk.StringVar(value="normal")
        self.var_fn_cap = tk.StringVar(value="Fn Slots: —")
        self.var_selected_key_title = tk.StringVar(value="Click any key above")
        self.var_selected_key_sub = tk.StringVar(value="Choose a Normal or Holding Fn + Key action below.")
        self.var_remap_preset = tk.StringVar()
        self.var_remap_custom = tk.StringVar()
        self.selected_key_id: Optional[str] = None
        self._preset_label_to_spec: Dict[str, str] = {}

        # Macro editor state
        self.selected_macro_id: Optional[str] = None
        self.draft_macro: Optional[Dict[str, Any]] = None
        self.var_m_name = tk.StringVar()
        self.var_m_trigger = tk.StringVar(value="f13")
        self.var_m_playmode = tk.StringVar(value="once")
        self.var_m_loops = tk.IntVar(value=1)
        self.var_m_appfilter = tk.StringVar()
        self.var_m_enabled = tk.BooleanVar(value=True)
        self.var_m_suppress = tk.BooleanVar(value=True)
        self.var_rec_mouse = tk.BooleanVar(value=False)
        self.var_rec_status = tk.StringVar(value="Press Esc anytime while recording to finish.")
        self.mod_vars = {m: tk.BooleanVar(value=False) for m in ("ctrl", "shift", "alt", "win")}
        self._was_recording = False

        # Shortcut glow state
        self.var_sc_enabled = tk.BooleanVar(value=True)
        self.var_sc_dim = tk.DoubleVar(value=0.22)
        self.selected_rule_idx: Optional[int] = None
        self.var_r_enabled = tk.BooleanVar(value=True)
        self.var_r_name = tk.StringVar()
        self.var_r_app = tk.StringVar()
        self.var_r_mods = tk.StringVar()
        self.var_r_keys = tk.StringVar()
        self.rule_color = "#00E5FF"

        # Profiles state
        self.var_prof_name = tk.StringVar()

        self._build_layout()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_state_async()
        self.root.after(180, self._poll_ui)

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        preferred = "vista" if ("vista" in style.theme_names() and sys.platform == "win32") else "clam"
        style.theme_use(preferred)
        style.configure("Header.TLabel", font=("Segoe UI", 13, "bold"))
        style.configure("Sub.TLabel", font=("Segoe UI", 9))
        style.configure("Section.TLabelframe.Label", font=("Segoe UI", 9, "bold"))

    def _run_bg(self, work: Callable[[], Any], on_done: Optional[Callable[[Any], None]] = None) -> None:
        def target():
            try:
                res = work()
                if on_done is not None:
                    self._bg_queue.put(lambda: on_done(res))
            except Exception as exc:
                msg = str(exc)
                self._bg_queue.put(lambda: self._show_error(msg))

        threading.Thread(target=target, daemon=True).start()

    def _show_error(self, msg: str) -> None:
        self.var_status.set(f"Error: {msg}")
        messagebox.showerror("Redragon K668", msg, parent=self.root)

    def _set_status(self, msg: str) -> None:
        self.var_status.set(msg)

    # ------------------------------------------------------------------ Layout

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        # Top Header Bar
        top = ttk.Frame(outer)
        top.pack(fill="x", pady=(0, 8))

        left_h = ttk.Frame(top)
        left_h.pack(side="left")
        ttk.Label(left_h, text="Redragon K668 Studio", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            left_h,
            text="Standard Desktop Controller · RGB Lighting · 48-Slot Fn Layer · Macros",
            style="Sub.TLabel",
        ).pack(anchor="w")

        right_h = ttk.Frame(top)
        right_h.pack(side="right")
        ttk.Label(right_h, textvariable=self.var_conn, padding=(0, 0, 12, 0)).pack(side="left")
        ttk.Label(right_h, textvariable=self.var_app, padding=(0, 0, 12, 0)).pack(side="left")
        ttk.Button(right_h, text="Stop All Macros", command=self._panic_stop).pack(side="left", padx=3)
        ttk.Button(right_h, text="Refresh", command=self._refresh_state_async).pack(side="left", padx=3)
        if self.on_minimize_to_tray:
            ttk.Button(right_h, text="Minimize to Tray", command=self.on_minimize_to_tray).pack(side="left", padx=3)

        # Interactive 108-Key Keyboard Canvas
        kbd_box = ttk.LabelFrame(outer, text="Interactive Keyboard Map", padding=6)
        kbd_box.pack(fill="x", pady=(0, 8))

        self.kbd = KeyboardCanvas(
            kbd_box,
            on_key_click=self._on_canvas_click,
            on_key_drag=self._on_canvas_drag,
            on_hover=self._on_canvas_hover,
        )
        self.kbd.pack(fill="x")
        ttk.Label(kbd_box, textvariable=self.var_hover, style="Sub.TLabel").pack(anchor="w", pady=(4, 0))

        # Main 5-Tab Notebook
        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill="both", expand=True)
        self.nb.bind("<<NotebookTabChanged>>", lambda _e: self._sync_keyboard_visuals())

        self.tab_light = ttk.Frame(self.nb, padding=8)
        self.tab_remap = ttk.Frame(self.nb, padding=8)
        self.tab_macros = ttk.Frame(self.nb, padding=8)
        self.tab_shortcuts = ttk.Frame(self.nb, padding=8)
        self.tab_backups = ttk.Frame(self.nb, padding=8)

        self.nb.add(self.tab_light, text="  Lighting  ")
        self.nb.add(self.tab_remap, text="  Keys & Fn Layer  ")
        self.nb.add(self.tab_macros, text="  Macros  ")
        self.nb.add(self.tab_shortcuts, text="  Shortcut Glow  ")
        self.nb.add(self.tab_backups, text="  Profiles & Backups  ")

        self._build_lighting_tab()
        self._build_remap_tab()
        self._build_macros_tab()
        self._build_shortcuts_tab()
        self._build_backups_tab()

        # Bottom Status Bar
        status_bar = ttk.Frame(outer)
        status_bar.pack(fill="x", pady=(6, 0))
        ttk.Label(status_bar, textvariable=self.var_status, style="Sub.TLabel").pack(side="left")

    # --------------------------------------------------------- Tab 1: Lighting

    def _build_lighting_tab(self) -> None:
        # Top source + Quick Scenes bar
        bar = ttk.Frame(self.tab_light)
        bar.pack(fill="x", pady=(0, 8))

        src_frame = ttk.LabelFrame(bar, text="Lighting Source", padding=6)
        src_frame.pack(side="left", padx=(0, 10))
        ttk.Radiobutton(
            src_frame, text="On-Board Memory (Offline)", value="hw",
            variable=self.var_light_source, command=self._on_light_source_change,
        ).pack(side="left", padx=6)
        ttk.Radiobutton(
            src_frame, text="Live Studio & Reactive (~25 FPS)", value="live",
            variable=self.var_light_source, command=self._on_light_source_change,
        ).pack(side="left", padx=6)

        sc_frame = ttk.LabelFrame(bar, text="Quick Scenes", padding=6)
        sc_frame.pack(side="left", fill="x", expand=True)
        for label, sid in (
            ("Rainbow Flow", "rainbow"),
            ("Reactive Ripple", "ripple"),
            ("Gaming WASD", "gaming"),
            ("Crimson Static", "crimson"),
            ("Clean White", "white"),
            ("Lights Off", "off"),
        ):
            ttk.Button(sc_frame, text=label, command=lambda s=sid: self._apply_quick_scene(s)).pack(side="left", padx=3)

        self.light_stack = ttk.Frame(self.tab_light)
        self.light_stack.pack(fill="both", expand=True)

        # --- Hardware Lighting Frame ---
        self.hw_frame = ttk.Frame(self.light_stack)
        self.hw_frame.pack(fill="both", expand=True)

        left = ttk.LabelFrame(self.hw_frame, text="22 Built-In Firmware Modes", padding=8)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))

        self.hw_modes_inner = ttk.Frame(left)
        self.hw_modes_inner.pack(fill="both", expand=True)
        for idx, m in enumerate(LED_MODES):
            r, c = divmod(idx, 3)
            ttk.Radiobutton(
                self.hw_modes_inner,
                text=m.name,
                value=m.hw,
                variable=self.var_hw_mode,
                command=self._apply_hw_mode_async,
            ).grid(row=r, column=c, sticky="w", padx=6, pady=3)

        right = ttk.Frame(self.hw_frame)
        right.pack(side="right", fill="both", expand=True)

        ctrl_box = ttk.LabelFrame(right, text="Controls & 7-Color Palette", padding=8)
        ctrl_box.pack(fill="x", pady=(0, 8))

        s_row = ttk.Frame(ctrl_box)
        s_row.pack(fill="x", pady=3)
        ttk.Label(s_row, text="Speed (0–4):", width=14).pack(side="left")
        sc_spd = ttk.Scale(
            s_row, from_=0, to=4, variable=self.var_hw_speed,
            command=lambda v: self.var_hw_speed.set(int(round(float(v)))),
        )
        sc_spd.pack(side="left", fill="x", expand=True, padx=6)
        sc_spd.bind("<ButtonRelease-1>", lambda _e: self._apply_hw_mode_async())
        ttk.Label(s_row, textvariable=self.var_hw_speed, width=3).pack(side="left")

        b_row = ttk.Frame(ctrl_box)
        b_row.pack(fill="x", pady=3)
        ttk.Label(b_row, text="Brightness (0–4):", width=14).pack(side="left")
        sc_brt = ttk.Scale(
            b_row, from_=0, to=4, variable=self.var_hw_bright,
            command=lambda v: self.var_hw_bright.set(int(round(float(v)))),
        )
        sc_brt.pack(side="left", fill="x", expand=True, padx=6)
        sc_brt.bind("<ButtonRelease-1>", lambda _e: self._apply_hw_mode_async())
        ttk.Label(b_row, textvariable=self.var_hw_bright, width=3).pack(side="left")

        r_row = ttk.Frame(ctrl_box)
        r_row.pack(fill="x", pady=4)
        ttk.Checkbutton(r_row, text="Rainbow / Multi-Color Mode", variable=self.var_hw_rainbow, command=self._apply_hw_mode_async).pack(side="left")
        ttk.Button(r_row, text="Apply to Keyboard", command=self._apply_hw_mode_async).pack(side="right")

        pal_row = ttk.Frame(ctrl_box)
        pal_row.pack(fill="x", pady=(6, 2))
        ttk.Label(pal_row, text="Palette Slots:").pack(side="left", padx=(0, 6))
        self.hw_pal_buttons: List[tk.Button] = []
        for slot in range(7):
            hex_c = f"#{DEFAULT_PALETTE[slot]:06X}"
            btn = tk.Button(
                pal_row, text=str(slot + 1), width=3, bg=hex_c, fg="#000" if _luminance(hex_c) > 0.5 else "#fff",
                relief="raised", command=lambda s=slot: self._pick_hw_palette_slot(s),
            )
            btn.pack(side="left", padx=3)
            self.hw_pal_buttons.append(btn)
        ttk.Button(pal_row, text="Save Palette", command=self._save_hw_palette_async).pack(side="right")

        cm_box = ttk.LabelFrame(right, text="On-Board Custom Per-Key Slots (CM1–CM4)", padding=8)
        cm_box.pack(fill="x")
        ttk.Label(
            cm_box,
            text="Pick a slot, choose Brush Color, click/drag keys on the map above, then Save & Activate.",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(0, 6))
        cm_row = ttk.Frame(cm_box)
        cm_row.pack(fill="x")
        ttk.Combobox(
            cm_row, width=10, state="readonly",
            textvariable=self.cm_slot_var, values=[1, 2, 3, 4],
        ).pack(side="left", padx=(0, 6))
        self.btn_cm_brush = tk.Button(
            cm_row, text="Brush", width=7, bg=self.cm_brush, fg="#fff", command=self._pick_cm_brush,
        )
        self.btn_cm_brush.pack(side="left", padx=3)
        ttk.Button(cm_row, text="Load", command=self._load_cm_slot).pack(side="left", padx=3)
        ttk.Button(cm_row, text="Clear", command=self._clear_cm_canvas).pack(side="left", padx=3)
        ttk.Button(cm_row, text="Save & Activate CM", command=self._save_cm_async).pack(side="right")

        # --- Live Studio Frame ---
        self.live_frame = ttk.Frame(self.light_stack)

        l_left = ttk.LabelFrame(self.live_frame, text="Live Animations & Reactive Typing", padding=8)
        l_left.pack(side="left", fill="both", expand=True, padx=(0, 8))

        g1 = ttk.Frame(l_left)
        g1.pack(fill="x", pady=3)
        ttk.Label(g1, text="Effect:", width=16).grid(row=0, column=0, sticky="w", pady=3)
        self.cmb_live_eff = ttk.Combobox(g1, state="readonly", values=[e["id"] for e in LIVE_EFFECT_CATALOG], textvariable=self.var_live_effect)
        self.cmb_live_eff.grid(row=0, column=1, sticky="ew", pady=3)
        self.cmb_live_eff.bind("<<ComboboxSelected>>", lambda _e: self._push_live_async())

        ttk.Label(g1, text="Reactive Typing:", width=16).grid(row=1, column=0, sticky="w", pady=3)
        self.cmb_live_react = ttk.Combobox(g1, state="readonly", values=[r["id"] for r in REACTIVE_CATALOG], textvariable=self.var_live_reactive)
        self.cmb_live_react.grid(row=1, column=1, sticky="ew", pady=3)
        self.cmb_live_react.bind("<<ComboboxSelected>>", lambda _e: self._push_live_async())
        g1.columnconfigure(1, weight=1)

        c_row = ttk.Frame(l_left)
        c_row.pack(fill="x", pady=6)
        self.btn_live_c1 = tk.Button(c_row, text="Color 1", width=9, bg=self.live_c1, fg="#fff", command=lambda: self._pick_live_color(1))
        self.btn_live_c1.pack(side="left", padx=3)
        self.btn_live_c2 = tk.Button(c_row, text="Color 2", width=9, bg=self.live_c2, fg="#fff", command=lambda: self._pick_live_color(2))
        self.btn_live_c2.pack(side="left", padx=3)
        ttk.Checkbutton(c_row, text="Rainbow Ripple", variable=self.var_live_react_rainbow, command=self._push_live_async).pack(side="left", padx=8)
        self.btn_live_rc = tk.Button(c_row, text="Ripple Color", width=11, bg=self.live_rcolor, fg="#000", command=lambda: self._pick_live_color(3))
        self.btn_live_rc.pack(side="left", padx=3)
        ttk.Button(c_row, text="Test Pulse", command=lambda: self.ctrl.live_engine.trigger_key("g")).pack(side="right")

        for lbl, var, lo, hi in (
            ("Speed", self.var_live_speed, 0.1, 2.5),
            ("Brightness", self.var_live_bright, 0.05, 1.0),
            ("Ripple Duration (s)", self.var_live_rdur, 0.2, 2.0),
            ("Frame Rate (FPS)", self.var_live_fps, 8, 35),
        ):
            r = ttk.Frame(l_left)
            r.pack(fill="x", pady=2)
            ttk.Label(r, text=lbl, width=18).pack(side="left")
            ttk.Scale(r, from_=lo, to=hi, variable=var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(l_left, text="Apply Live Effect Settings", command=self._push_live_async).pack(anchor="e", pady=(6, 0))

        l_right = ttk.LabelFrame(self.live_frame, text="108-Key Live Painter", padding=8)
        l_right.pack(side="right", fill="both", expand=True)
        ttk.Label(
            l_right,
            text="Use Custom Paint effect (or click Paint buttons) then click/drag directly across the keyboard above.",
            wraplength=420,
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(0, 8))
        p_row = ttk.Frame(l_right)
        p_row.pack(fill="x", pady=4)
        self.btn_live_brush = tk.Button(p_row, text="Paint Brush", width=11, bg=self.live_paint_brush, fg="#000", command=self._pick_live_brush)
        self.btn_live_brush.pack(side="left", padx=3)
        for text, keys in (
            ("Paint WASD", ["w", "a", "s", "d"]),
            ("Paint Arrows", ["up", "down", "left", "right"]),
            ("Paint M1–M4", ["m1", "m2", "m3", "m4"]),
        ):
            ttk.Button(p_row, text=text, command=lambda ks=keys: self._paint_live_cluster(ks)).pack(side="left", padx=3)
        ttk.Button(p_row, text="Clear Paint", command=self._clear_live_paint).pack(side="left", padx=3)

    # --------------------------------------------------------- Tab 2: Keys & Fn

    def _build_remap_tab(self) -> None:
        top_bar = ttk.Frame(self.tab_remap)
        top_bar.pack(fill="x", pady=(0, 8))

        layer_box = ttk.LabelFrame(top_bar, text="Editing Layer", padding=6)
        layer_box.pack(side="left", padx=(0, 10))
        ttk.Radiobutton(
            layer_box, text="Normal Key Press", value="normal",
            variable=self.var_remap_layer, command=self._refresh_remap_views,
        ).pack(side="left", padx=6)
        ttk.Radiobutton(
            layer_box, text="Holding Fn + Key (up to 48 keys!)", value="fn",
            variable=self.var_remap_layer, command=self._refresh_remap_views,
        ).pack(side="left", padx=6)
        ttk.Label(layer_box, textvariable=self.var_fn_cap, padding=(8, 0, 0, 0)).pack(side="left")

        m_box = ttk.Frame(top_bar)
        m_box.pack(side="right")
        ttk.Button(m_box, text="Unlock M1–M4 for Macros (F13–F16)", command=lambda: self._set_m_keys_async("f13_f16")).pack(side="left", padx=3)
        ttk.Button(m_box, text="Reset M1–M4 Factory", command=lambda: self._set_m_keys_async("factory")).pack(side="left", padx=3)

        body = ttk.Frame(self.tab_remap)
        body.pack(fill="both", expand=True)

        # Left Editor
        ed = ttk.LabelFrame(body, text="Selected Key Action", padding=8)
        ed.pack(side="left", fill="both", expand=True, padx=(0, 8))

        ttk.Label(ed, textvariable=self.var_selected_key_title, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(ed, textvariable=self.var_selected_key_sub, wraplength=470, style="Sub.TLabel").pack(anchor="w", pady=(2, 8))

        # 1-Click Fn+Key -> Macro Box
        self.fn_macro_frame = ttk.LabelFrame(ed, text="1-Click Fn + Key Macro Trigger", padding=6)
        self.fn_macro_frame.pack(fill="x", pady=(0, 8))
        ttk.Label(
            self.fn_macro_frame,
            text="Links holding Fn + this key to an unused F13–F24 trigger & opens a Macro cleanly.",
            style="Sub.TLabel",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(self.fn_macro_frame, text="Create Fn+Key Macro", command=self._create_fn_macro_async).pack(side="right")

        q_box = ttk.LabelFrame(ed, text="Quick Actions", padding=6)
        q_box.pack(fill="x", pady=(0, 8))
        quick_items = [
            ("Play/Pause", "Play/Pause"), ("Mute", "Mute"), ("Vol +", "Vol +"),
            ("Vol -", "Vol -"), ("Next", "Next Track"), ("Prev", "Prev Track"),
            ("Calc", "Calculator"), ("Browser", "Browser Home"), ("Mouse Left", "Mouse Left"),
            ("Disable", "Disabled"),
        ]
        for idx, (lbl, spec) in enumerate(quick_items):
            r, c = divmod(idx, 5)
            ttk.Button(q_box, text=lbl, width=10, command=lambda sp=spec: self._apply_quick_bind(sp)).grid(row=r, column=c, padx=2, pady=2, sticky="ew")

        form = ttk.Frame(ed)
        form.pack(fill="x", pady=4)
        ttk.Label(form, text="Choose From List:", width=18).grid(row=0, column=0, sticky="w", pady=3)
        self.cmb_remap_preset = ttk.Combobox(form, state="readonly", textvariable=self.var_remap_preset)
        self.cmb_remap_preset.grid(row=0, column=1, sticky="ew", pady=3, padx=4)
        ttk.Button(form, text="Capture Key...", command=self._capture_remap_binding).grid(row=0, column=2, pady=3)

        ttk.Label(form, text="Or Custom Combo:", width=18).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.var_remap_custom).grid(row=1, column=1, columnspan=2, sticky="ew", pady=3, padx=4)
        form.columnconfigure(1, weight=1)

        btns = ttk.Frame(ed)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text="Save Binding to Keyboard", command=self._save_remap_async).pack(side="left", padx=2)
        self.btn_fn_free = ttk.Button(btns, text="Remove Fn & Free Slot", command=self._clear_fn_slot_async)
        self.btn_fn_free.pack(side="left", padx=4)
        ttk.Button(btns, text="Reset Key Default", command=self._reset_key_default_async).pack(side="right")

        # Right Table of Active Bindings
        tbl_box = ttk.LabelFrame(body, text="Active Custom Keys & Fn Layer Map (Click row to edit)", padding=8)
        tbl_box.pack(side="right", fill="both", expand=True)
        cols = ("key", "action", "slot")
        self.tree_remap = ttk.Treeview(tbl_box, columns=cols, show="headings", height=12)
        self.tree_remap.heading("key", text="Key")
        self.tree_remap.heading("action", text="Action")
        self.tree_remap.heading("slot", text="Fn Slot")
        self.tree_remap.column("key", width=95)
        self.tree_remap.column("action", width=220)
        self.tree_remap.column("slot", width=70, anchor="center")
        ysb = ttk.Scrollbar(tbl_box, orient="vertical", command=self.tree_remap.yview)
        self.tree_remap.configure(yscrollcommand=ysb.set)
        self.tree_remap.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.tree_remap.bind("<<TreeviewSelect>>", self._on_remap_tree_select)

    # --------------------------------------------------------- Tab 3: Macros

    def _build_macros_tab(self) -> None:
        m_left = ttk.Frame(self.tab_macros, width=320)
        m_left.pack(side="left", fill="y", padx=(0, 8))
        m_left.pack_propagate(False)

        tpl_box = ttk.LabelFrame(m_left, text="Quick Create Template", padding=6)
        tpl_box.pack(fill="x", pady=(0, 6))
        for idx, (lbl, tkey) in enumerate((
            ("Blank", "blank"),
            ("Type Text", "text"),
            ("Hotkey", "combo"),
            ("Rapid Click", "clicker"),
            ("Open App/URL", "url"),
        )):
            r, c = divmod(idx, 2)
            ttk.Button(tpl_box, text=lbl, command=lambda k=tkey: self._new_macro_template(k)).grid(row=r, column=c, sticky="ew", padx=2, pady=2)
        tpl_box.columnconfigure(0, weight=1)
        tpl_box.columnconfigure(1, weight=1)

        list_box = ttk.LabelFrame(m_left, text="Saved Macros", padding=6)
        list_box.pack(fill="both", expand=True)
        self.tree_macros = ttk.Treeview(list_box, columns=("name", "trig", "state"), show="headings", height=10)
        self.tree_macros.heading("name", text="Macro")
        self.tree_macros.heading("trig", text="Trigger")
        self.tree_macros.heading("state", text="On")
        self.tree_macros.column("name", width=155)
        self.tree_macros.column("trig", width=65)
        self.tree_macros.column("state", width=45, anchor="center")
        self.tree_macros.pack(fill="both", expand=True)
        self.tree_macros.bind("<<TreeviewSelect>>", self._on_macro_select)

        m_right = ttk.LabelFrame(self.tab_macros, text="Macro Editor", padding=8)
        m_right.pack(side="right", fill="both", expand=True)

        top_m = ttk.Frame(m_right)
        top_m.pack(fill="x", pady=(0, 6))
        ttk.Label(top_m, text="Name:").pack(side="left")
        ttk.Entry(top_m, textvariable=self.var_m_name, width=24).pack(side="left", padx=6)
        ttk.Button(top_m, text="Save Macro", command=self._save_macro_async).pack(side="right", padx=2)
        ttk.Button(top_m, text="Test Run", command=self._run_macro_now).pack(side="right", padx=2)
        ttk.Button(top_m, text="Delete", command=self._delete_macro_async).pack(side="right", padx=2)

        cfg_g = ttk.Frame(m_right)
        cfg_g.pack(fill="x", pady=4)
        ttk.Label(cfg_g, text="Play Mode:").grid(row=0, column=0, sticky="w")
        ttk.Combobox(cfg_g, state="readonly", width=16, textvariable=self.var_m_playmode, values=("once", "loop", "while_held", "toggle")).grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(cfg_g, text="Loop Count:").grid(row=0, column=2, sticky="w", padx=(8, 0))
        ttk.Spinbox(cfg_g, from_=1, to=999, width=5, textvariable=self.var_m_loops).grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(cfg_g, text="App Filter:").grid(row=0, column=4, sticky="w", padx=(8, 0))
        ttk.Entry(cfg_g, textvariable=self.var_m_appfilter, width=18).grid(row=0, column=5, sticky="ew", padx=4)
        cfg_g.columnconfigure(5, weight=1)

        trig_box = ttk.LabelFrame(m_right, text="Trigger Key", padding=6)
        trig_box.pack(fill="x", pady=6)
        t1 = ttk.Frame(trig_box)
        t1.pack(fill="x")
        ttk.Entry(t1, textvariable=self.var_m_trigger, width=12).pack(side="left", padx=(0, 6))
        for m_lbl, f_key in (("M1(F13)", "f13"), ("M2(F14)", "f14"), ("M3(F15)", "f15"), ("M4(F16)", "f16")):
            ttk.Button(t1, text=m_lbl, width=8, command=lambda fk=f_key: self.var_m_trigger.set(fk)).pack(side="left", padx=2)
        ttk.Button(t1, text="Capture Key...", command=self._capture_macro_trigger).pack(side="left", padx=4)

        t2 = ttk.Frame(trig_box)
        t2.pack(fill="x", pady=(6, 0))
        ttk.Label(t2, text="Modifiers:").pack(side="left")
        for m in ("ctrl", "shift", "alt", "win"):
            ttk.Checkbutton(t2, text=m.capitalize(), variable=self.mod_vars[m]).pack(side="left", padx=4)
        ttk.Checkbutton(t2, text="Enabled", variable=self.var_m_enabled).pack(side="right", padx=6)
        ttk.Checkbutton(t2, text="Block Original Key", variable=self.var_m_suppress).pack(side="right", padx=6)

        rec_row = ttk.Frame(m_right)
        rec_row.pack(fill="x", pady=4)
        self.btn_rec_start = ttk.Button(rec_row, text="Record Live Keys", command=self._start_recording)
        self.btn_rec_start.pack(side="left", padx=2)
        self.btn_rec_stop = ttk.Button(rec_row, text="Stop Recording", state="disabled", command=self._stop_recording)
        self.btn_rec_stop.pack(side="left", padx=2)
        ttk.Checkbutton(rec_row, text="Include Mouse Clicks", variable=self.var_rec_mouse).pack(side="left", padx=8)
        ttk.Label(rec_row, textvariable=self.var_rec_status, style="Sub.TLabel").pack(side="left", padx=6)

        step_bar = ttk.Frame(m_right)
        step_bar.pack(fill="x", pady=4)
        for lbl, stype in (
            ("+ Key/Combo", "key_tap"),
            ("+ Type Text", "text"),
            ("+ Wait (ms)", "delay"),
            ("+ Mouse Click", "mouse_click"),
            ("+ App/URL", "command"),
            ("+ Hold Key", "key_down"),
            ("+ Release Key", "key_up"),
        ):
            ttk.Button(step_bar, text=lbl, command=lambda st=stype: self._add_macro_step_dialog(st)).pack(side="left", padx=2)

        tl_frame = ttk.Frame(m_right)
        tl_frame.pack(fill="both", expand=True)
        self.tree_steps = ttk.Treeview(tl_frame, columns=("num", "type", "detail"), show="headings", height=8)
        self.tree_steps.heading("num", text="#")
        self.tree_steps.heading("type", text="Action")
        self.tree_steps.heading("detail", text="Details")
        self.tree_steps.column("num", width=35, anchor="center")
        self.tree_steps.column("type", width=110)
        self.tree_steps.column("detail", width=340)
        self.tree_steps.pack(side="left", fill="both", expand=True)

        step_btns = ttk.Frame(tl_frame)
        step_btns.pack(side="right", fill="y", padx=(6, 0))
        ttk.Button(step_btns, text="Up", width=8, command=lambda: self._move_step(-1)).pack(pady=2)
        ttk.Button(step_btns, text="Down", width=8, command=lambda: self._move_step(1)).pack(pady=2)
        ttk.Button(step_btns, text="Delete", width=8, command=self._delete_step).pack(pady=2)

    # --------------------------------------------------------- Tab 4: Shortcut Glow

    def _build_shortcuts_tab(self) -> None:
        top = ttk.Frame(self.tab_shortcuts)
        top.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(top, text="Enable Shortcut & App Highlighting (requires Live Studio mode)", variable=self.var_sc_enabled, command=self._push_live_async).pack(side="left")
        ttk.Label(top, text="Dim Bg:", padding=(14, 0, 4, 0)).pack(side="left")
        ttk.Scale(top, from_=0.05, to=1.0, variable=self.var_sc_dim).pack(side="left", padx=4)
        ttk.Button(top, text="Apply Glow Settings", command=self._push_live_async).pack(side="left", padx=6)

        body = ttk.Frame(self.tab_shortcuts)
        body.pack(fill="both", expand=True)

        left = ttk.LabelFrame(body, text="Glow Rules", padding=6)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.tree_rules = ttk.Treeview(left, columns=("name", "mods", "app", "on"), show="headings", height=10)
        for c, t, w in (("name", "Rule Name", 160), ("mods", "Modifiers", 90), ("app", "App Filter", 120), ("on", "Active", 55)):
            self.tree_rules.heading(c, text=t)
            self.tree_rules.column(c, width=w)
        self.tree_rules.pack(fill="both", expand=True)
        self.tree_rules.bind("<<TreeviewSelect>>", self._on_rule_select)

        ed = ttk.LabelFrame(body, text="Edit Selected Rule", padding=8)
        ed.pack(side="right", fill="both", expand=True)
        g = ttk.Frame(ed)
        g.pack(fill="x")
        for r, (lbl, var) in enumerate((
            ("Rule Name:", self.var_r_name),
            ("App Pattern (e.g. code|wt):", self.var_r_app),
            ("Modifiers (ctrl,alt,win):", self.var_r_mods),
            ("Keys (c,v,x,z,f5):", self.var_r_keys),
        )):
            ttk.Label(g, text=lbl, width=22).grid(row=r, column=0, sticky="w", pady=4)
            ttk.Entry(g, textvariable=var).grid(row=r, column=1, sticky="ew", pady=4)
        g.columnconfigure(1, weight=1)

        c_row = ttk.Frame(ed)
        c_row.pack(fill="x", pady=6)
        ttk.Checkbutton(c_row, text="Rule Enabled", variable=self.var_r_enabled).pack(side="left")
        self.btn_rule_col = tk.Button(c_row, text="Glow Color", width=11, bg=self.rule_color, fg="#000", command=self._pick_rule_color)
        self.btn_rule_col.pack(side="right")

        r_btns = ttk.Frame(ed)
        r_btns.pack(fill="x", pady=8)
        ttk.Button(r_btns, text="Save Rule", command=self._save_rule).pack(side="left", padx=2)
        ttk.Button(r_btns, text="+ New Rule", command=self._new_rule).pack(side="left", padx=2)
        ttk.Button(r_btns, text="Delete Rule", command=self._delete_rule).pack(side="right")

    # --------------------------------------------------------- Tab 5: Profiles & Backups

    def _build_backups_tab(self) -> None:
        left = ttk.LabelFrame(self.tab_backups, text="Saved Profiles", padding=8)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))

        p_top = ttk.Frame(left)
        p_top.pack(fill="x", pady=(0, 6))
        ttk.Entry(p_top, textvariable=self.var_prof_name).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(p_top, text="Save Current Profile", command=self._save_profile_async).pack(side="left")

        self.tree_profiles = ttk.Treeview(left, columns=("name", "created"), show="headings", height=6)
        self.tree_profiles.heading("name", text="Profile Name")
        self.tree_profiles.heading("created", text="Created (UTC)")
        self.tree_profiles.pack(fill="both", expand=True, pady=(0, 6))
        p_btns = ttk.Frame(left)
        p_btns.pack(fill="x")
        ttk.Button(p_btns, text="Load Selected Profile", command=self._apply_profile_async).pack(side="left", padx=2)
        ttk.Button(p_btns, text="Delete Selected", command=self._delete_profile_async).pack(side="left", padx=2)

        right = ttk.LabelFrame(self.tab_backups, text="Hardware Flash Backups & Device Diagnostics", padding=8)
        right.pack(side="right", fill="both", expand=True)

        b_top = ttk.Frame(right)
        b_top.pack(fill="x", pady=(0, 6))
        ttk.Button(b_top, text="Create Flash Backup Now", command=self._create_backup_async).pack(side="left", padx=2)
        ttk.Button(b_top, text="Restore Selected Backup", command=self._restore_backup_async).pack(side="left", padx=2)

        self.tree_backups = ttk.Treeview(right, columns=("tag", "created", "path"), show="headings", height=6)
        self.tree_backups.heading("tag", text="Tag")
        self.tree_backups.heading("created", text="Timestamp")
        self.tree_backups.heading("path", text="File")
        self.tree_backups.column("tag", width=110)
        self.tree_backups.column("created", width=140)
        self.tree_backups.column("path", width=220)
        self.tree_backups.pack(fill="both", expand=True, pady=(0, 6))

        self.txt_diag = tk.Text(right, height=8, wrap="word", font=("Consolas", 9))
        self.txt_diag.pack(fill="x")

    # ------------------------------------------------------------------ Data Sync & Refresh

    def _refresh_state_async(self) -> None:
        self._set_status("Reading state from keyboard...")
        self._run_bg(lambda: self.ctrl.get_full_state(refresh=True), self._on_state_loaded)

    def _on_state_loaded(self, full: Dict[str, Any]) -> None:
        self.full = full
        hw = full.get("hardware") or {}
        dev = hw.get("device") or {}
        if full.get("connected"):
            self.var_conn.set(f"Connected: {dev.get('product', 'K668')} ({dev.get('vid', '0x258A')}:{dev.get('pid', '0x0049')})")
        else:
            self.var_conn.set("Disconnected (click Refresh after plugging USB)")

        # Populate lighting values
        live_cfg = (full.get("live") or {}).get("config") or {}
        self.var_light_source.set("live" if live_cfg.get("enabled") else "hw")
        self._toggle_lighting_subpanel()

        lighting = hw.get("lighting") or {}
        if lighting:
            ahw = int(lighting.get("active_hw", 1))
            self.var_hw_mode.set(ahw)
            ms = (lighting.get("modes") or {}).get(str(ahw), {"speed": 2, "brightness": 4, "color": 0, "rainbow": 1})
            self.var_hw_speed.set(ms.get("speed", 2))
            self.var_hw_bright.set(ms.get("brightness", 4))
            self.var_hw_rainbow.set(bool(ms.get("rainbow", False)))
            self.hw_color_slot = ms.get("color", 0)
            self._refresh_hw_palette_buttons()

        if live_cfg:
            self.var_live_effect.set(live_cfg.get("effect", "rainbow_wave"))
            self.var_live_reactive.set(live_cfg.get("reactive_mode", "ripple"))
            self.var_live_speed.set(live_cfg.get("speed", 0.55))
            self.var_live_bright.set(live_cfg.get("brightness", 0.90))
            self.var_live_rdur.set(live_cfg.get("reactive_duration", 0.75))
            self.var_live_fps.set(live_cfg.get("fps", 25))
            self.var_live_react_rainbow.set(bool(live_cfg.get("reactive_rainbow", True)))
            self.live_c1 = live_cfg.get("color1", "#FF3B30")
            self.live_c2 = live_cfg.get("color2", "#00A8FF")
            self.live_rcolor = live_cfg.get("reactive_color", "#FFFFFF")
            self.btn_live_c1.configure(bg=self.live_c1)
            self.btn_live_c2.configure(bg=self.live_c2)
            self.btn_live_rc.configure(bg=self.live_rcolor)
            self.var_sc_enabled.set(bool(live_cfg.get("shortcut_highlighting", True)))
            self.var_sc_dim.set(live_cfg.get("shortcut_dim_bg", 0.22))

        # Populate remap preset combobox once
        if not self._preset_label_to_spec and "remap_catalog" in full:
            cat = full["remap_catalog"]
            labels = []
            for sec in ("f13_f24", "media", "mouse", "special", "standard"):
                for item in cat.get(sec, []):
                    lbl = f"{item['label']} ({item['spec']})" if item["label"].lower() != item["spec"].lower() else item["label"]
                    self._preset_label_to_spec[lbl] = item["spec"]
                    labels.append(lbl)
            self.cmb_remap_preset.configure(values=labels)
            if labels:
                self.var_remap_preset.set(labels[0])

        self._refresh_remap_views()
        self._refresh_macros_list()
        self._refresh_rules_tree()
        self._refresh_profiles_and_backups()
        self._sync_keyboard_visuals()
        self._set_status("Ready.")

    def _poll_ui(self) -> None:
        try:
            while True:
                fn = self._bg_queue.get_nowait()
                fn()
        except queue.Empty:
            pass

        try:
            prev = self.ctrl.get_live_preview()
            live = prev.get("live") or {}
            mods = live.get("active_modifiers") or []
            app = live.get("active_app") or "—"
            self.var_app.set(f"[{'+'.join(m.upper() for m in mods)}] {app}" if mods else f"App: {app}")

            rec = prev.get("recording") or {}
            if rec.get("recording"):
                self._was_recording = True
                self.btn_rec_start.configure(state="disabled")
                self.btn_rec_stop.configure(state="normal")
                self.var_rec_status.set(f"Recording... ({len(rec.get('steps', []))} events captured — press Esc to finish)")
            elif self._was_recording:
                self._was_recording = False
                self.btn_rec_start.configure(state="normal")
                self.btn_rec_stop.configure(state="disabled")
                steps = rec.get("steps") or []
                self.var_rec_status.set(f"Captured {len(steps)} steps!")
                if self.draft_macro is None:
                    self._new_macro_template("blank")
                self.draft_macro["steps"].extend(steps)
                self._refresh_steps_tree()

            # Refresh keyboard live colors if currently showing Lighting or Shortcut Glow live preview
            active_tab_idx = self.nb.index(self.nb.select())
            if (active_tab_idx == 0 and self.var_light_source.get() == "live") or active_tab_idx == 3:
                colors = live.get("preview") or {}
                self.kbd.set_state(selected_id=self.selected_key_id, colors=colors)
        except Exception:
            pass
        self.root.after(180, self._poll_ui)

    # ------------------------------------------------------------------ Canvas Interactions

    def _sync_keyboard_visuals(self) -> None:
        hw = self.full.get("hardware") or {}
        keys = hw.get("keys") or []
        dots: Dict[str, str] = {}
        sublabels: Dict[str, str] = {}
        colors: Dict[str, str] = {}

        tab_idx = self.nb.index(self.nb.select()) if self.nb.tabs() else 0
        is_fn_view = (tab_idx == 1 and self.var_remap_layer.get() == "fn")

        _macro_f_labels = {f"F{n}" for n in range(13, 25)}
        for hk in keys:
            kid = hk["id"]
            fn_obj = hk.get("fn")
            if fn_obj and fn_obj.get("code", 0) != 0:
                lbl = fn_obj.get("label", "")
                dots[kid] = "#f59e0b" if lbl in _macro_f_labels else "#22c55e"
            if tab_idx == 1:
                obj = fn_obj if is_fn_view else hk.get("normal")
                if obj and obj.get("code", 0) != 0:
                    sublabels[kid] = obj.get("label", "")

        if tab_idx == 0:
            if self.var_light_source.get() == "live":
                live_st = self.full.get("live") or {}
                colors = dict(live_st.get("preview") or ((live_st.get("config") or {}).get("per_key") or {}))
            else:
                if self.var_hw_mode.get() == 21 or self.cm_canvas:
                    for mtx, hex_c in self.cm_canvas.items():
                        kdef = KEY_BY_MATRIX.get(mtx)
                        if kdef:
                            colors[kdef.id] = hex_c
                else:
                    pal = (hw.get("palettes") or {}).get(str(self.var_hw_mode.get())) or []
                    if not self.var_hw_rainbow.get() and pal and self.hw_color_slot < len(pal):
                        col = pal[self.hw_color_slot]
                        colors = {k.id: col for k in K668_KEYS}

        self.kbd.set_state(selected_id=self.selected_key_id, colors=colors, sublabels=sublabels, dots=dots)

    def _on_canvas_click(self, kid: str) -> None:
        tab_idx = self.nb.index(self.nb.select())
        if tab_idx == 0:
            if self.var_light_source.get() == "live":
                self.ctrl.live_engine.trigger_key(kid)
                if self.var_live_effect.get() == "static_paint":
                    self._paint_live_single(kid)
            else:
                kdef = KEY_BY_ID.get(kid)
                if kdef:
                    self.cm_canvas[kdef.matrix_idx] = self.cm_brush
                    self._sync_keyboard_visuals()
        elif tab_idx == 1:
            self.selected_key_id = kid
            self._update_selected_key_box()
            self._sync_keyboard_visuals()
        elif tab_idx == 2:
            self.var_m_trigger.set(kid)
            self._set_status(f"Macro trigger set to {kid.upper()}")

    def _on_canvas_drag(self, kid: str) -> None:
        if self.nb.index(self.nb.select()) != 0:
            return
        if self.var_light_source.get() == "live" and self.var_live_effect.get() == "static_paint":
            self._paint_live_single(kid)
        elif self.var_light_source.get() == "hw":
            kdef = KEY_BY_ID.get(kid)
            if kdef:
                self.cm_canvas[kdef.matrix_idx] = self.cm_brush
                self._sync_keyboard_visuals()

    def _on_canvas_hover(self, kid: Optional[str]) -> None:
        if not kid:
            self.var_hover.set("Hover over any key to inspect its Normal press and Holding Fn+Key action.")
            return
        keys = (self.full.get("hardware") or {}).get("keys") or []
        hk = next((k for k in keys if k["id"] == kid), None)
        if hk:
            norm = hk["normal"]["label"]
            fn_lbl = hk["fn"]["label"] if (hk.get("fn") and hk["fn"]["code"] != 0) else "Free (click in Keys & Fn tab to add)"
            self.var_hover.set(f"{hk['label']}  |  Normal: {norm}  |  Holding Fn + {hk['label']}: {fn_lbl}")

    # ------------------------------------------------------------------ Lighting Handlers

    def _toggle_lighting_subpanel(self) -> None:
        if self.var_light_source.get() == "live":
            self.hw_frame.pack_forget()
            self.live_frame.pack(fill="both", expand=True)
        else:
            self.live_frame.pack_forget()
            self.hw_frame.pack(fill="both", expand=True)

    def _on_light_source_change(self) -> None:
        self._toggle_lighting_subpanel()
        is_live = self.var_light_source.get() == "live"
        self._run_bg(
            lambda: self.ctrl.update_live_config({"enabled": is_live}),
            lambda st: (self.full.update({"live": st}), self._sync_keyboard_visuals(), self._set_status("Live stream active" if is_live else "Switched to on-board memory")),
        )

    def _apply_quick_scene(self, scene: str) -> None:
        if scene == "rainbow":
            self.var_light_source.set("hw"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.apply_hw_mode({"hw": 13, "speed": 3, "brightness": 4, "rainbow": True, "pause_live": True}), lambda _h: self._refresh_state_async())
        elif scene == "crimson":
            self.var_light_source.set("hw"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.apply_hw_mode({"hw": 1, "brightness": 4, "color": 0, "rainbow": False, "pause_live": True}), lambda _h: self._refresh_state_async())
        elif scene == "white":
            self.var_light_source.set("hw"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.apply_hw_mode({"hw": 1, "brightness": 4, "color": 6, "rainbow": False, "pause_live": True}), lambda _h: self._refresh_state_async())
        elif scene == "off":
            self.var_light_source.set("hw"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.apply_hw_mode({"hw": 0, "pause_live": True}), lambda _h: self._refresh_state_async())
        elif scene == "ripple":
            self.var_light_source.set("live"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.update_live_config({"enabled": True, "effect": "ocean", "reactive_mode": "ripple", "reactive_rainbow": True, "brightness": 0.9}), lambda _s: self._refresh_state_async())
        elif scene == "gaming":
            self.var_light_source.set("live"); self._toggle_lighting_subpanel()
            self._run_bg(lambda: self.ctrl.update_live_config({
                "enabled": True, "effect": "static_paint", "reactive_mode": "highlight",
                "per_key": {"w": "#FF2E4C", "a": "#FF2E4C", "s": "#FF2E4C", "d": "#FF2E4C", "space": "#00D2FF", "lshift": "#00D2FF", "m1": "#F59E0B", "m2": "#F59E0B", "m3": "#F59E0B", "m4": "#F59E0B"},
            }), lambda _s: self._refresh_state_async())

    def _refresh_hw_palette_buttons(self) -> None:
        hw = self.full.get("hardware") or {}
        pal = (hw.get("palettes") or {}).get(str(self.var_hw_mode.get())) or [f"#{c:06X}" for c in DEFAULT_PALETTE]
        for idx, btn in enumerate(self.hw_pal_buttons):
            c = pal[idx] if idx < len(pal) else "#FFFFFF"
            btn.configure(bg=c, fg="#000" if _luminance(c) > 0.5 else "#fff", relief="sunken" if idx == self.hw_color_slot else "raised")

    def _pick_hw_palette_slot(self, slot: int) -> None:
        self.hw_color_slot = slot
        self.var_hw_rainbow.set(False)
        cur = self.hw_pal_buttons[slot].cget("bg")
        chosen = colorchooser.askcolor(color=cur, title=f"Choose Color for Slot {slot + 1}", parent=self.root)
        if chosen and chosen[1]:
            c = chosen[1].upper()
            self.hw_pal_buttons[slot].configure(bg=c, fg="#000" if _luminance(c) > 0.5 else "#fff")
        self._apply_hw_mode_async()

    def _save_hw_palette_async(self) -> None:
        cols = [b.cget("bg") for b in self.hw_pal_buttons]
        hw_id = self.var_hw_mode.get()
        self._run_bg(
            lambda: self.ctrl.apply_hw_palette({"hw": hw_id, "colors": cols}),
            lambda h: (self.full.update({"hardware": h}), self._refresh_hw_palette_buttons(), self._set_status("Palette saved to keyboard flash!")),
        )

    def _apply_hw_mode_async(self) -> None:
        cols = [b.cget("bg") for b in self.hw_pal_buttons]
        body = {
            "hw": self.var_hw_mode.get(),
            "speed": self.var_hw_speed.get(),
            "brightness": self.var_hw_bright.get(),
            "color": self.hw_color_slot,
            "rainbow": self.var_hw_rainbow.get(),
            "palette": cols,
            "pause_live": True,
        }
        self._run_bg(
            lambda: self.ctrl.apply_hw_mode(body),
            lambda h: (self.full.update({"hardware": h}), self._refresh_hw_palette_buttons(), self._sync_keyboard_visuals(), self._set_status("Hardware RGB updated!")),
        )

    def _pick_cm_brush(self) -> None:
        c = colorchooser.askcolor(color=self.cm_brush, title="Select Custom Key Brush Color", parent=self.root)
        if c and c[1]:
            self.cm_brush = c[1].upper()
            self.btn_cm_brush.configure(bg=self.cm_brush, fg="#000" if _luminance(self.cm_brush) > 0.5 else "#fff")

    def _load_cm_slot(self) -> None:
        slot = str(self.cm_slot_var.get())
        preset = ((self.full.get("hardware") or {}).get("custom_presets") or {}).get(slot) or {}
        self.cm_canvas = {int(k): v for k, v in preset.items()}
        self._sync_keyboard_visuals()
        self._set_status(f"Loaded Custom Slot {slot} ({len(self.cm_canvas)} lit keys)")

    def _clear_cm_canvas(self) -> None:
        self.cm_canvas.clear()
        self._sync_keyboard_visuals()

    def _save_cm_async(self) -> None:
        slot = int(self.cm_slot_var.get())
        cmap = {str(k): v for k, v in self.cm_canvas.items()}
        self._run_bg(
            lambda: self.ctrl.apply_hw_custom_preset({"preset": slot, "colors": cmap, "activate": True}),
            lambda h: (self.full.update({"hardware": h}), self.var_hw_mode.set(21), self._sync_keyboard_visuals(), self._set_status(f"Saved & activated Custom Slot {slot}!")),
        )

    def _pick_live_color(self, which: int) -> None:
        cur = self.live_c1 if which == 1 else (self.live_c2 if which == 2 else self.live_rcolor)
        c = colorchooser.askcolor(color=cur, title="Choose Live Effect Color", parent=self.root)
        if c and c[1]:
            col = c[1].upper()
            if which == 1:
                self.live_c1 = col; self.btn_live_c1.configure(bg=col)
            elif which == 2:
                self.live_c2 = col; self.btn_live_c2.configure(bg=col)
            else:
                self.live_rcolor = col; self.btn_live_rc.configure(bg=col)
            self._push_live_async()

    def _pick_live_brush(self) -> None:
        c = colorchooser.askcolor(color=self.live_paint_brush, title="Live Painter Brush", parent=self.root)
        if c and c[1]:
            self.live_paint_brush = c[1].upper()
            self.btn_live_brush.configure(bg=self.live_paint_brush, fg="#000" if _luminance(self.live_paint_brush) > 0.5 else "#fff")

    def _paint_live_single(self, kid: str) -> None:
        col = self.live_paint_brush
        self._run_bg(
            lambda: self.ctrl.paint_live_keys({"colors": {kid: col}, "switch_to_paint": True}),
            lambda st: (self.full.update({"live": st}), self.var_live_effect.set("static_paint"), self._sync_keyboard_visuals()),
        )

    def _paint_live_cluster(self, keys: List[str]) -> None:
        col = self.live_paint_brush
        cmap = {k: col for k in keys}
        self._run_bg(
            lambda: self.ctrl.paint_live_keys({"colors": cmap, "switch_to_paint": True}),
            lambda st: (self.full.update({"live": st}), self.var_live_effect.set("static_paint"), self._sync_keyboard_visuals(), self._set_status("Painted key cluster!")),
        )

    def _clear_live_paint(self) -> None:
        self._run_bg(lambda: self.ctrl.update_live_config({"per_key": {}}), lambda st: (self.full.update({"live": st}), self._sync_keyboard_visuals()))

    def _push_live_async(self) -> None:
        patch = {
            "enabled": self.var_light_source.get() == "live",
            "effect": self.var_live_effect.get(),
            "reactive_mode": self.var_live_reactive.get(),
            "speed": round(float(self.var_live_speed.get()), 2),
            "brightness": round(float(self.var_live_bright.get()), 2),
            "reactive_duration": round(float(self.var_live_rdur.get()), 2),
            "fps": int(self.var_live_fps.get()),
            "color1": self.live_c1,
            "color2": self.live_c2,
            "reactive_rainbow": self.var_live_react_rainbow.get(),
            "reactive_color": self.live_rcolor,
            "shortcut_highlighting": self.var_sc_enabled.get(),
            "shortcut_dim_bg": round(float(self.var_sc_dim.get()), 2),
        }
        self._run_bg(
            lambda: self.ctrl.update_live_config(patch),
            lambda st: (self.full.update({"live": st}), self._set_status("Live settings updated!")),
        )

    # ------------------------------------------------------------------ Remap & Fn Layer Handlers

    def _refresh_remap_views(self) -> None:
        hw = self.full.get("hardware") or {}
        fn_slots = hw.get("fn_slots") or {"used": 31, "total": 48, "free": 17}
        self.var_fn_cap.set(f"{fn_slots.get('used', 0)}/{fn_slots.get('total', 48)} slots used ({fn_slots.get('free', 0)} free)")

        self.tree_remap.delete(*self.tree_remap.get_children())
        keys = hw.get("keys") or []
        is_fn = self.var_remap_layer.get() == "fn"
        for k in keys:
            if is_fn:
                fn_obj = k.get("fn")
                if fn_obj and fn_obj.get("code", 0) != 0:
                    slot = k.get("indirection_slot")
                    self.tree_remap.insert("", "end", iid=k["id"], values=(f"Fn + {k['label']}", fn_obj["label"], f"#{slot}" if slot is not None else "—"))
            else:
                if k["normal"]["code"] != k["default_code"]:
                    self.tree_remap.insert("", "end", iid=k["id"], values=(k["label"], k["normal"]["label"], "Normal"))

        self._update_selected_key_box()
        self._sync_keyboard_visuals()

    def _on_remap_tree_select(self, _evt: tk.Event) -> None:
        sel = self.tree_remap.selection()
        if sel:
            self.selected_key_id = sel[0]
            self._update_selected_key_box()
            self._sync_keyboard_visuals()

    def _update_selected_key_box(self) -> None:
        is_fn = self.var_remap_layer.get() == "fn"
        keys = (self.full.get("hardware") or {}).get("keys") or []
        hk = next((k for k in keys if k["id"] == self.selected_key_id), None)

        if is_fn and (not hk or hk["id"] != "fn"):
            self.fn_macro_frame.pack(fill="x", pady=(0, 8))
        else:
            self.fn_macro_frame.pack_forget()

        if not hk:
            self.var_selected_key_title.set("Click any key on the keyboard above")
            self.var_selected_key_sub.set("In Holding Fn + Key mode, clicking ANY key can add a new Fn action using the 17 free hardware slots.")
            self.btn_fn_free.configure(state="disabled")
            return

        if is_fn:
            self.var_selected_key_title.set(f"Holding Fn + {hk['label']}")
            if hk["id"] == "fn":
                self.var_selected_key_sub.set("The Fn key itself switches layers and cannot carry an Fn-layer action.")
                self.btn_fn_free.configure(state="disabled")
            elif hk.get("fn") and hk["fn"]["code"] != 0:
                self.var_selected_key_sub.set(f"Current Fn action: {hk['fn']['label']} (Hardware Fn Slot #{hk.get('indirection_slot')})")
                self.btn_fn_free.configure(state="normal")
            else:
                self.var_selected_key_sub.set("No Fn action yet — pick a quick action, capture a key, or save below to auto-allocate a free Fn slot!")
                self.btn_fn_free.configure(state="normal" if hk.get("indirection_slot") is not None else "disabled")
        else:
            self.var_selected_key_title.set(f"Key: {hk['label']}")
            self.var_selected_key_sub.set(f"Normal press output: {hk['normal']['label']}")
            self.btn_fn_free.configure(state="disabled")

    def _capture_remap_binding(self) -> None:
        cap = _capture_key_combo_dialog(self.root, "Capture Replacement Key or Combo")
        if cap:
            self.var_remap_custom.set(cap)

    def _apply_quick_bind(self, spec: str) -> None:
        if not self.selected_key_id:
            messagebox.showinfo("Select a Key", "Click any key on the keyboard map above first.", parent=self.root)
            return
        self.var_remap_custom.set(spec)
        self._save_remap_async()

    def _save_remap_async(self) -> None:
        if not self.selected_key_id:
            messagebox.showinfo("Select a Key", "Click any key on the keyboard map above first.", parent=self.root)
            return
        spec = self.var_remap_custom.get().strip() or self._preset_label_to_spec.get(self.var_remap_preset.get(), "")
        if not spec:
            return
        kid = self.selected_key_id
        layer = self.var_remap_layer.get()
        self._run_bg(
            lambda: self.ctrl.apply_hw_keymap({"layer": layer, "bindings": {kid: spec}}),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self._set_status(f"Saved {layer}: {kid} -> {spec}")),
        )

    def _clear_fn_slot_async(self) -> None:
        if not self.selected_key_id:
            return
        kid = self.selected_key_id
        self._run_bg(
            lambda: self.ctrl.clear_fn_slot(kid),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self._set_status(f"Removed Fn action & freed slot on {kid}")),
        )

    def _reset_key_default_async(self) -> None:
        if not self.selected_key_id:
            return
        keys = (self.full.get("hardware") or {}).get("keys") or []
        hk = next((k for k in keys if k["id"] == self.selected_key_id), None)
        if not hk:
            return
        self._run_bg(
            lambda: self.ctrl.apply_hw_keymap({"layer": "normal", "bindings": {hk["id"]: hk["default_code"]}}),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self._set_status(f"Reset {hk['label']} to factory default")),
        )

    def _create_fn_macro_async(self) -> None:
        if not self.selected_key_id:
            messagebox.showinfo("Select a Key", "Click any key on the keyboard map above first.", parent=self.root)
            return
        kid = self.selected_key_id

        def on_done(out: Dict[str, Any]) -> None:
            self.full["hardware"] = out["hardware"]
            self.full["macros"] = out["macros"]
            self._refresh_remap_views()
            self._refresh_macros_list()
            if out.get("macro"):
                self._load_macro_into_editor(out["macro"])
                self.nb.select(self.tab_macros)
            self._set_status(f"Bound Fn+{kid.upper()} -> {out['binding']['trigger_key'].upper()} macro!")

        self._run_bg(lambda: self.ctrl.bind_fn_macro({"key_id": kid, "create_macro": True}), on_done)

    def _set_m_keys_async(self, action: str) -> None:
        self._run_bg(
            lambda: self.ctrl.apply_m_keys_action(action),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self._set_status("Updated top-right M1–M4 hardware keys!")),
        )

    # ------------------------------------------------------------------ Macros Handlers

    def _refresh_macros_list(self) -> None:
        self.tree_macros.delete(*self.tree_macros.get_children())
        macros = self.full.get("macros") or []
        for m in macros:
            self.tree_macros.insert("", "end", iid=m["id"], values=(m["name"], (m.get("trigger_key") or "").upper(), "Yes" if m.get("enabled") else "No"))
        if self.draft_macro is None and macros:
            self._load_macro_into_editor(macros[0])

    def _on_macro_select(self, _evt: tk.Event) -> None:
        sel = self.tree_macros.selection()
        if not sel:
            return
        m = next((x for x in (self.full.get("macros") or []) if x["id"] == sel[0]), None)
        if m:
            self._load_macro_into_editor(m)

    def _load_macro_into_editor(self, m: Dict[str, Any]) -> None:
        self.selected_macro_id = m["id"]
        self.draft_macro = json.loads(json.dumps(m))
        self.var_m_name.set(m.get("name", ""))
        self.var_m_trigger.set(m.get("trigger_key", ""))
        self.var_m_playmode.set(m.get("play_mode", "once"))
        self.var_m_loops.set(m.get("loop_count", 1))
        self.var_m_appfilter.set(m.get("app_filter", ""))
        self.var_m_enabled.set(bool(m.get("enabled", True)))
        self.var_m_suppress.set(bool(m.get("suppress_trigger", True)))
        mods = set(m.get("trigger_modifiers") or [])
        for k, v in self.mod_vars.items():
            v.set(k in mods)
        self._refresh_steps_tree()

    def _refresh_steps_tree(self) -> None:
        self.tree_steps.delete(*self.tree_steps.get_children())
        steps = (self.draft_macro or {}).get("steps") or []
        for idx, s in enumerate(steps):
            st = s.get("type", "")
            if st == "delay":
                detail = f"{s.get('ms', 25)} ms"
            elif st == "text":
                detail = repr(s.get("text", ""))
            elif st == "command":
                detail = s.get("command", "")
            elif st.startswith("mouse"):
                detail = s.get("button", "left")
            else:
                detail = s.get("key", "")
            self.tree_steps.insert("", "end", iid=str(idx), values=(idx + 1, st, detail))

    def _new_macro_template(self, tpl: str) -> None:
        import time as _t
        tpls = {
            "blank": ("New Macro", "once", [{"type": "key_tap", "key": "Ctrl+C"}]),
            "text": ("Quick Text Snippet", "once", [{"type": "text", "text": "Hello from K668!"}, {"type": "key_tap", "key": "enter"}]),
            "combo": ("Quick Hotkey", "once", [{"type": "key_tap", "key": "Ctrl+Shift+T"}]),
            "clicker": ("Rapid Left Clicker", "while_held", [{"type": "mouse_click", "button": "left"}, {"type": "delay", "ms": 40}]),
            "url": ("Launch Website / App", "once", [{"type": "command", "command": "https://github.com"}]),
        }
        name, mode, steps = tpls.get(tpl, tpls["blank"])
        self._load_macro_into_editor({
            "id": f"m_{int(_t.time() * 1000) % 10_000_000}",
            "name": name, "enabled": True, "trigger_key": "f13", "trigger_modifiers": [],
            "app_filter": "", "play_mode": mode, "loop_count": 1, "suppress_trigger": True, "steps": steps,
        })

    def _capture_macro_trigger(self) -> None:
        cap = _capture_key_combo_dialog(self.root, "Press Macro Trigger Key / Chord")
        if not cap:
            return
        parts = cap.split("+")
        self.var_m_trigger.set(parts[-1].lower())
        mset = {p.lower() for p in parts[:-1]}
        for m, v in self.mod_vars.items():
            v.set(m in mset)

    def _add_macro_step_dialog(self, stype: str) -> None:
        if self.draft_macro is None:
            self._new_macro_template("blank")
        if stype in ("key_tap", "key_down", "key_up"):
            val = _capture_key_combo_dialog(self.root, f"Press Key for {stype}")
            if not val:
                val = simpledialog.askstring("Key / Combo", "Enter key or combo (e.g. Ctrl+C, enter, a):", parent=self.root)
            if not val:
                return
            self.draft_macro["steps"].append({"type": stype, "key": val})
        elif stype == "delay":
            ms = simpledialog.askinteger("Wait Delay", "Wait time in milliseconds:", initialvalue=50, minvalue=0, maxvalue=60000, parent=self.root)
            if ms is None:
                return
            self.draft_macro["steps"].append({"type": "delay", "ms": ms})
        elif stype == "text":
            txt = simpledialog.askstring("Type Text", "Enter text to type:", parent=self.root)
            if txt is None:
                return
            self.draft_macro["steps"].append({"type": "text", "text": txt})
        elif stype == "command":
            cmd = simpledialog.askstring("Launch App or URL", "Enter URL (https://...) or executable path:", parent=self.root)
            if not cmd:
                return
            self.draft_macro["steps"].append({"type": "command", "command": cmd})
        elif stype == "mouse_click":
            btn = simpledialog.askstring("Mouse Button", "Button (left, right, middle):", initialvalue="left", parent=self.root)
            if not btn:
                return
            self.draft_macro["steps"].append({"type": "mouse_click", "button": btn.strip().lower()})
        self._refresh_steps_tree()

    def _move_step(self, delta: int) -> None:
        if not self.draft_macro:
            return
        sel = self.tree_steps.selection()
        if not sel:
            return
        idx = int(sel[0])
        steps = self.draft_macro["steps"]
        new_i = idx + delta
        if 0 <= new_i < len(steps):
            steps[idx], steps[new_i] = steps[new_i], steps[idx]
            self._refresh_steps_tree()
            self.tree_steps.selection_set(str(new_i))

    def _delete_step(self) -> None:
        if not self.draft_macro:
            return
        sel = self.tree_steps.selection()
        if not sel:
            return
        del self.draft_macro["steps"][int(sel[0])]
        self._refresh_steps_tree()

    def _save_macro_async(self) -> None:
        if self.draft_macro is None:
            return
        payload = {
            "id": self.draft_macro.get("id", ""),
            "name": self.var_m_name.get(),
            "trigger_key": self.var_m_trigger.get().strip().lower(),
            "trigger_modifiers": [m for m, v in self.mod_vars.items() if v.get()],
            "app_filter": self.var_m_appfilter.get(),
            "play_mode": self.var_m_playmode.get(),
            "loop_count": int(self.var_m_loops.get()),
            "enabled": self.var_m_enabled.get(),
            "suppress_trigger": self.var_m_suppress.get(),
            "steps": self.draft_macro.get("steps", []),
        }
        m = self.ctrl.macro_engine.upsert_macro(payload)
        self.full["macros"] = self.ctrl.macro_engine.list_macros()
        self._load_macro_into_editor(m.to_dict())
        self._refresh_macros_list()
        self._set_status(f"Saved macro '{m.name}'")

    def _delete_macro_async(self) -> None:
        if not self.selected_macro_id:
            return
        self.ctrl.macro_engine.delete_macro(self.selected_macro_id)
        self.full["macros"] = self.ctrl.macro_engine.list_macros()
        self.selected_macro_id = None
        self.draft_macro = None
        self._refresh_macros_list()
        self._refresh_steps_tree()
        self._set_status("Macro deleted.")

    def _run_macro_now(self) -> None:
        if self.selected_macro_id:
            self.ctrl.macro_engine.run_macro(self.selected_macro_id)
            self._set_status("Executed macro!")

    def _panic_stop(self) -> None:
        self.ctrl.macro_engine.stop_all()
        self._set_status("Stopped all active macros.")

    def _start_recording(self) -> None:
        self.ctrl.macro_engine.start_recording(include_mouse=self.var_rec_mouse.get(), stop_key="esc")
        self.btn_rec_start.configure(state="disabled")
        self.btn_rec_stop.configure(state="normal")
        self.var_rec_status.set("Recording... press Esc to stop.")

    def _stop_recording(self) -> None:
        steps = self.ctrl.macro_engine.stop_recording()
        self.btn_rec_start.configure(state="normal")
        self.btn_rec_stop.configure(state="disabled")
        self._was_recording = False
        if self.draft_macro is None:
            self._new_macro_template("blank")
        self.draft_macro["steps"].extend(steps)
        self._refresh_steps_tree()
        self.var_rec_status.set(f"Added {len(steps)} steps.")

    # ------------------------------------------------------------------ Shortcut Glow Handlers

    def _refresh_rules_tree(self) -> None:
        self.tree_rules.delete(*self.tree_rules.get_children())
        rules = ((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []
        for idx, r in enumerate(rules):
            self.tree_rules.insert("", "end", iid=str(idx), values=(r.get("name", ""), ",".join(r.get("modifiers") or []), r.get("app_pattern", ""), "Yes" if r.get("enabled", True) else "No"))

    def _on_rule_select(self, _evt: tk.Event) -> None:
        sel = self.tree_rules.selection()
        if not sel:
            return
        idx = int(sel[0])
        rules = ((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []
        if idx >= len(rules):
            return
        self.selected_rule_idx = idx
        r = rules[idx]
        self.var_r_enabled.set(bool(r.get("enabled", True)))
        self.var_r_name.set(r.get("name", ""))
        self.var_r_app.set(r.get("app_pattern", ""))
        self.var_r_mods.set(",".join(r.get("modifiers") or []))
        self.var_r_keys.set(",".join(r.get("keys") or []))
        self.rule_color = r.get("color", "#00E5FF")
        self.btn_rule_col.configure(bg=self.rule_color)

    def _pick_rule_color(self) -> None:
        c = colorchooser.askcolor(color=self.rule_color, title="Pick Shortcut Highlight Color", parent=self.root)
        if c and c[1]:
            self.rule_color = c[1].upper()
            self.btn_rule_col.configure(bg=self.rule_color, fg="#000" if _luminance(self.rule_color) > 0.5 else "#fff")

    def _save_rule(self) -> None:
        rules = list(((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or [])
        item = {
            "id": f"rule_{self.selected_rule_idx if self.selected_rule_idx is not None else len(rules)}",
            "enabled": self.var_r_enabled.get(),
            "name": self.var_r_name.get().strip() or "Rule",
            "app_pattern": self.var_r_app.get().strip(),
            "modifiers": [s.strip().lower() for s in self.var_r_mods.get().split(",") if s.strip()],
            "keys": [s.strip().lower() for s in self.var_r_keys.get().split(",") if s.strip()],
            "color": self.rule_color,
        }
        if self.selected_rule_idx is not None and self.selected_rule_idx < len(rules):
            rules[self.selected_rule_idx] = item
        else:
            rules.append(item)
        self._run_bg(
            lambda: self.ctrl.update_live_config({"shortcut_rules": rules}),
            lambda st: (self.full.update({"live": st}), self._refresh_rules_tree(), self._set_status("Saved shortcut glow rule!")),
        )

    def _new_rule(self) -> None:
        self.selected_rule_idx = None
        self.var_r_enabled.set(True)
        self.var_r_name.set("New App / Shortcut Glow")
        self.var_r_app.set("")
        self.var_r_mods.set("ctrl")
        self.var_r_keys.set("c,v,x,z")

    def _delete_rule(self) -> None:
        if self.selected_rule_idx is None:
            return
        rules = [r for i, r in enumerate(((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []) if i != self.selected_rule_idx]
        self.selected_rule_idx = None
        self._run_bg(
            lambda: self.ctrl.update_live_config({"shortcut_rules": rules}),
            lambda st: (self.full.update({"live": st}), self._refresh_rules_tree(), self._set_status("Deleted rule")),
        )

    # ------------------------------------------------------------------ Profiles & Backups Handlers

    def _refresh_profiles_and_backups(self) -> None:
        self.tree_profiles.delete(*self.tree_profiles.get_children())
        for p in self.full.get("profiles") or []:
            self.tree_profiles.insert("", "end", iid=p["name"], values=(p["name"], p.get("created_utc", "")))

        self.tree_backups.delete(*self.tree_backups.get_children())
        for b in self.full.get("backups") or []:
            self.tree_backups.insert("", "end", iid=b["path"], values=(b.get("tag", "backup"), b.get("created_utc", ""), b.get("name", "")))

        hw = self.full.get("hardware") or {}
        diag = {
            "device": hw.get("device"),
            "password_hex": hw.get("password_hex"),
            "lighting_active": (hw.get("lighting") or {}).get("active_name"),
            "fn_slots": hw.get("fn_slots"),
            "direct_stats": hw.get("direct_stats"),
            "hooks_running": self.full.get("hooks_running"),
        }
        self.txt_diag.configure(state="normal")
        self.txt_diag.delete("1.0", "end")
        self.txt_diag.insert("1.0", json.dumps(diag, indent=2))
        self.txt_diag.configure(state="disabled")

    def _save_profile_async(self) -> None:
        name = self.var_prof_name.get().strip()
        if not name:
            return
        self._run_bg(
            lambda: self.ctrl.save_profile(name),
            lambda profs: (self.full.update({"profiles": profs}), self.var_prof_name.set(""), self._refresh_profiles_and_backups(), self._set_status(f"Saved profile '{name}'")),
        )

    def _apply_profile_async(self) -> None:
        sel = self.tree_profiles.selection()
        if not sel:
            return
        self._run_bg(lambda: self.ctrl.apply_profile(sel[0]), self._on_state_loaded)

    def _delete_profile_async(self) -> None:
        sel = self.tree_profiles.selection()
        if not sel:
            return
        self._run_bg(
            lambda: self.ctrl.delete_profile(sel[0]),
            lambda profs: (self.full.update({"profiles": profs}), self._refresh_profiles_and_backups()),
        )

    def _create_backup_async(self) -> None:
        self._run_bg(
            lambda: (self.ctrl.device.create_backup("manual"), self.ctrl.device.list_backups())[1],
            lambda baks: (self.full.update({"backups": baks}), self._refresh_profiles_and_backups(), self._set_status("Backup created!")),
        )

    def _restore_backup_async(self) -> None:
        sel = self.tree_backups.selection()
        if not sel:
            return
        if not messagebox.askyesno("Confirm Restore", "Restore keyboard RGB and key bindings from this backup snapshot?", parent=self.root):
            return
        self._run_bg(
            lambda: (self.ctrl.device.restore_backup(sel[0]), self.ctrl._refresh_hw_state())[1],
            lambda _h: self._refresh_state_async(),
        )

    # ------------------------------------------------------------------ Lifecycle

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide_window(self) -> None:
        self.root.withdraw()

    def _on_close(self) -> None:
        if self.on_minimize_to_tray:
            self.on_minimize_to_tray()
        else:
            self.quit_app()

    def quit_app(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(*, mock: bool = False, enable_hooks: bool = True, with_tray: bool = False) -> None:
    """Launch the standard tkinter/ttk Redragon K668 Desktop Studio."""
    _enable_dpi_awareness()
    ctrl = K668Controller(mock=mock, enable_hooks=enable_hooks)
    ctrl.start()

    tray_stop = None
    app_ref: List[K668DesktopApp] = []

    def _show_from_tray(_url: str = "") -> None:
        if app_ref:
            app_ref[0].root.after(0, app_ref[0].show_window)

    def _minimize() -> None:
        if app_ref:
            app_ref[0].hide_window()

    app = K668DesktopApp(ctrl, on_minimize_to_tray=_minimize if (with_tray and sys.platform == "win32") else None)
    app_ref.append(app)

    if with_tray and sys.platform == "win32":
        from .daemon import run_windows_tray

        def _tray_exit():
            app.root.after(0, app.quit_app)

        threading.Thread(
            target=lambda: run_windows_tray(ctrl, "", _show_from_tray, _tray_exit),
            name="k668-tray",
            daemon=True,
        ).start()

    try:
        app.run()
    finally:
        ctrl.stop()
        _ = tray_stop
