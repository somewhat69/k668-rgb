"""
Native cross-platform PyQt6 Desktop Studio for Redragon K668 Trundle.

Works on Windows, Linux, and macOS using Fusion dark theme, QPainter 108-key map,
native QColorDialog/QKeyEvent capture, QSystemTrayIcon, 48-slot hardware Fn editor,
and Unlimited Layer-2 (Hyper key) macro support.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QKeyEvent, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QSystemTrayIcon,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .daemon import K668Controller
from .effects import LIVE_EFFECT_CATALOG, REACTIVE_CATALOG, parse_hex_color
from .protocol import (
    DEFAULT_PALETTE,
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_MATRIX,
    LED_MODES,
    PHOTO_H,
    PHOTO_W,
)


def _luminance(hex_c: str) -> float:
    c = parse_hex_color(hex_c, 0x222938)
    r, g, b = (c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def _find_icon_path() -> Optional[Path]:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    for name in ("assets/k668.ico", "assets/k668.png"):
        cand = base / name
        if cand.exists():
            return cand
    return None


def build_app_icon() -> QIcon:
    """Load the bundled multi-size K668 icon or draw a crisp fallback badge."""
    icon_path = _find_icon_path()
    if icon_path is not None:
        ic = QIcon(str(icon_path))
        if not ic.isNull():
            return ic
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#E11D48"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(4, 4, 56, 56), 14, 14)
    p.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI")
    font.setWeight(QFont.Weight.Bold)
    font.setPixelSize(16)
    p.setFont(font)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "K668")
    p.end()
    return QIcon(pm)


def apply_dark_fusion_palette(app: QApplication) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#141821"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#ECEFF4"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#0F131B"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#181E2B"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1E2636"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#ECEFF4"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#ECEFF4"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#21293B"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#ECEFF4"))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#E11D48"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    app.setPalette(pal)


# ---------------------------------------------------------------------------
# Pure Qt Key Capture Helper (immune to Windows NumLock 0x0008 quirk)
# ---------------------------------------------------------------------------

_QT_IGNORED_KEYS = {
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_AltGr),
    int(Qt.Key.Key_Meta),
    int(Qt.Key.Key_Super_L),
    int(Qt.Key.Key_Super_R),
}

_QT_KEY_NAMES: Dict[int, str] = {
    int(Qt.Key.Key_Escape): "Esc",
    int(Qt.Key.Key_Return): "Enter",
    int(Qt.Key.Key_Enter): "kp_enter",
    int(Qt.Key.Key_Backspace): "Bksp",
    int(Qt.Key.Key_Tab): "Tab",
    int(Qt.Key.Key_Space): "Space",
    int(Qt.Key.Key_CapsLock): "Caps",
    int(Qt.Key.Key_Insert): "Ins",
    int(Qt.Key.Key_Delete): "Del",
    int(Qt.Key.Key_Home): "Home",
    int(Qt.Key.Key_End): "End",
    int(Qt.Key.Key_PageUp): "PgUp",
    int(Qt.Key.Key_PageDown): "PgDn",
    int(Qt.Key.Key_Up): "Up",
    int(Qt.Key.Key_Down): "Down",
    int(Qt.Key.Key_Left): "Left",
    int(Qt.Key.Key_Right): "Right",
    int(Qt.Key.Key_Print): "PrtSc",
    int(Qt.Key.Key_ScrollLock): "ScrLk",
    int(Qt.Key.Key_Pause): "Pause",
    int(Qt.Key.Key_Menu): "Menu",
    int(Qt.Key.Key_QuoteLeft): "grave",
    int(Qt.Key.Key_AsciiTilde): "grave",
    int(Qt.Key.Key_BracketLeft): "[",
    int(Qt.Key.Key_BraceLeft): "[",
    int(Qt.Key.Key_BracketRight): "]",
    int(Qt.Key.Key_BraceRight): "]",
    int(Qt.Key.Key_Backslash): "\\",
    int(Qt.Key.Key_Semicolon): ";",
    int(Qt.Key.Key_Colon): ";",
    int(Qt.Key.Key_Apostrophe): "'",
    int(Qt.Key.Key_QuoteDbl): "'",
    int(Qt.Key.Key_Comma): ",",
    int(Qt.Key.Key_Period): ".",
    int(Qt.Key.Key_Slash): "/",
    int(Qt.Key.Key_Minus): "-",
    int(Qt.Key.Key_Equal): "=",
    int(Qt.Key.Key_Plus): "=",
}
for _fn in range(1, 25):
    _QT_KEY_NAMES[int(getattr(Qt.Key, f"Key_F{_fn}"))] = f"F{_fn}"


def decode_qt_key_capture(key: int, modifiers: Qt.KeyboardModifier, text: str = "") -> Optional[str]:
    """Convert Qt QKeyEvent fields cleanly into canonical shortcut text (e.g. 'Ctrl+A')."""
    key_int = int(key)
    if key_int in _QT_IGNORED_KEYS:
        return None

    main = _QT_KEY_NAMES.get(key_int)
    if main is None:
        if int(Qt.Key.Key_A) <= key_int <= int(Qt.Key.Key_Z):
            main = chr(ord("A") + (key_int - int(Qt.Key.Key_A)))
        elif int(Qt.Key.Key_0) <= key_int <= int(Qt.Key.Key_9):
            main = chr(ord("0") + (key_int - int(Qt.Key.Key_0)))
        elif text and len(text) == 1 and 32 < ord(text) < 127:
            main = text.upper()
        else:
            return None

    mods: List[str] = []
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        mods.append("Ctrl")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        mods.append("Shift")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        mods.append("Alt")
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        mods.append("Win")
    return "+".join(mods + [main]) if mods else main


class KeyCaptureDialog(QDialog):
    """Modal PyQt6 dialog capturing a single key or modifier combo cleanly."""

    def __init__(self, parent: Optional[QWidget] = None, title: str = "Press Any Key or Shortcut") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(380, 140)
        self.captured: Optional[str] = None

        lay = QVBoxLayout(self)
        lbl = QLabel("Press the key or shortcut combo you want to assign\n(e.g. Ctrl+A, Ctrl+Shift+T, F13, Space):")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl, 1)
        btn = QPushButton("Cancel")
        btn.clicked.connect(self.reject)
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        res = decode_qt_key_capture(event.key(), event.modifiers(), event.text())
        if res is None:
            event.accept()
            return
        self.captured = res
        self.accept()


# ---------------------------------------------------------------------------
# QPainter 108-Key Interactive Keyboard Widget
# ---------------------------------------------------------------------------

class KeyboardWidget(QWidget):
    """Crisp hardware-accelerated QPainter map of all 108 ANSI K668 keys."""

    keyClicked = pyqtSignal(str)
    keyDragged = pyqtSignal(str)
    keyHovered = pyqtSignal(str)  # empty string when pointer leaves

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(210)
        self.setMouseTracking(True)
        self._colors: Dict[str, str] = {}
        self._sublabels: Dict[str, str] = {}
        self._dots: Dict[str, str] = {}
        self._selected_id: Optional[str] = None
        self._hover_id: Optional[str] = None
        self._dragging = False
        self._last_drag: Optional[str] = None

    def set_visual_state(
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
        self.update()

    def _transform(self):
        w = max(self.width(), 650)
        h = max(self.height(), 190)
        scale = min((w - 20) / PHOTO_W, (h - 16) / PHOTO_H)
        ox = (w - PHOTO_W * scale) / 2.0
        oy = (h - PHOTO_H * scale) / 2.0
        return ox, oy, scale

    def _key_rect(self, k, ox: float, oy: float, scale: float) -> QRectF:
        return QRectF(ox + k.x * scale, oy + k.y * scale, k.w * scale, k.h * scale)

    def _hit_test(self, pos: QPointF) -> Optional[str]:
        ox, oy, scale = self._transform()
        for k in K668_KEYS:
            if self._key_rect(k, ox, oy, scale).contains(pos):
                return k.id
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            kid = self._hit_test(event.position())
            self._last_drag = kid
            if kid:
                self.keyClicked.emit(kid)

    def mouseMoveEvent(self, event) -> None:
        kid = self._hit_test(event.position())
        if kid != self._hover_id:
            self._hover_id = kid
            self.keyHovered.emit(kid or "")
            self.update()
        if self._dragging and kid and kid != self._last_drag:
            self._last_drag = kid
            self.keyDragged.emit(kid)

    def mouseReleaseEvent(self, _event) -> None:
        self._dragging = False
        self._last_drag = None

    def leaveEvent(self, _event) -> None:
        self._hover_id = None
        self.keyHovered.emit("")
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#0B0E14"))
        p.setPen(QPen(QColor("#242C3D"), 1.2))
        p.drawRoundedRect(QRectF(2, 2, self.width() - 4, self.height() - 4), 10, 10)

        ox, oy, scale = self._transform()
        main_font = QFont("Segoe UI", max(7, min(10, int(round(scale * 6.8)))), QFont.Weight.DemiBold)
        sub_font = QFont("Segoe UI", max(5, min(8, int(round(scale * 5.0)))))

        for k in K668_KEYS:
            rect = self._key_rect(k, ox, oy, scale)
            kid = k.id
            col_hex = self._colors.get(kid, "")
            has_rgb = bool(col_hex and col_hex != "#000000")
            fill = QColor(col_hex) if has_rgb else QColor("#1D2434")
            is_sel = kid == self._selected_id
            is_hov = kid == self._hover_id

            if is_sel:
                border = QColor("#FFFFFF")
                pen_w = 2.4
            elif has_rgb:
                border = QColor(col_hex).lighter(125)
                pen_w = 1.4
            elif is_hov:
                border = QColor("#94A3B8")
                pen_w = 1.6
            else:
                border = QColor("#334155")
                pen_w = 1.2

            p.setBrush(fill)
            p.setPen(QPen(border, pen_w))
            p.drawRoundedRect(rect, 4.5, 4.5)

            txt_col = QColor("#0B0E14") if (has_rgb and _luminance(col_hex) > 0.62) else QColor("#F1F5F9")
            p.setPen(txt_col)
            p.setFont(main_font)

            sub = self._sublabels.get(kid, "")
            if sub:
                top_r = QRectF(rect.x() + 1, rect.y() + 1, rect.width() - 2, rect.height() * 0.56)
                bot_r = QRectF(rect.x() + 1, rect.y() + rect.height() * 0.50, rect.width() - 2, rect.height() * 0.46)
                p.drawText(top_r, Qt.AlignmentFlag.AlignCenter, k.label)
                p.setFont(sub_font)
                p.setPen(QColor("#0F172A") if (has_rgb and _luminance(col_hex) > 0.62) else QColor("#7DD3FC"))
                short = sub if len(sub) <= 8 else sub[:7] + "…"
                p.drawText(bot_r, Qt.AlignmentFlag.AlignCenter, short)
            else:
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, k.label)

            dot_hex = self._dots.get(kid)
            if dot_hex:
                d = max(3.5, scale * 3.0)
                p.setBrush(QColor(dot_hex))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QRectF(rect.right() - d - 2.5, rect.top() + 2.5, d, d))


# ---------------------------------------------------------------------------
# Thread Signal Bridge for Async Hardware I/O
# ---------------------------------------------------------------------------

class _BgBridge(QObject):
    result = pyqtSignal(object, object)  # (callback, value)
    error = pyqtSignal(str)


# ---------------------------------------------------------------------------
# Main PyQt6 Studio Window
# ---------------------------------------------------------------------------

class K668MainWindow(QMainWindow):
    """Main PyQt6 control studio wrapping K668Controller."""

    def __init__(self, controller: K668Controller, *, with_tray: bool = True, minimized: bool = False) -> None:
        super().__init__()
        self.ctrl = controller
        self.with_tray = bool(with_tray or minimized)
        self.started_minimized = bool(minimized)
        self.full: Dict[str, Any] = {}

        self._bridge = _BgBridge()
        self._bridge.result.connect(lambda cb, val: cb(val))
        self._bridge.error.connect(self._on_bg_error)

        self.setWindowTitle("Redragon K668 Studio")
        self.setWindowIcon(build_app_icon())
        self.resize(1200, 840)

        # Transient UI state
        self.hw_color_slot = 0
        self.hw_palette_hex: List[str] = [f"#{c:06X}" for c in DEFAULT_PALETTE]
        self.cm_brush = "#FF2E4C"
        self.cm_canvas: Dict[int, str] = {}
        self.live_c1 = "#FF3B30"
        self.live_c2 = "#00A8FF"
        self.live_rcolor = "#FFFFFF"
        self.live_paint_brush = "#00E5FF"
        self.selected_key_id: Optional[str] = None
        self._preset_label_to_spec: Dict[str, str] = {}
        self.selected_macro_id: Optional[str] = None
        self.draft_macro: Optional[Dict[str, Any]] = None
        self._was_recording = False
        self.selected_rule_idx: Optional[int] = None
        self.rule_color = "#00E5FF"
        self._quitting = False

        self._build_ui()
        if self.with_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._setup_tray()
        else:
            self.tray: Optional[QSystemTrayIcon] = None
            self.act_tray_autostart = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(180)
        self._poll_timer.timeout.connect(self._poll_live_ui)
        self._poll_timer.start()

        self._refresh_state_async()

    def _run_bg(self, fn: Callable[[], Any], on_done: Optional[Callable[[Any], None]] = None) -> None:
        def worker():
            try:
                res = fn()
                if on_done is not None:
                    self._bridge.result.emit(on_done, res)
            except Exception as exc:
                self._bridge.error.emit(str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_bg_error(self, msg: str) -> None:
        self.statusBar().showMessage(f"Error: {msg}", 5000)
        QMessageBox.critical(self, "Redragon K668 Studio", msg)

    # ------------------------------------------------------------------ UI Construction

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        t_lbl = QLabel("Redragon K668 Studio")
        t_lbl.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
        s_lbl = QLabel("Cross-Platform PyQt6 Driver · 48-Slot Hardware Fn Layer · Unlimited Layer-2 · Macros")
        s_lbl.setStyleSheet("color: #94A3B8;")
        title_box.addWidget(t_lbl)
        title_box.addWidget(s_lbl)
        hdr.addLayout(title_box, 1)

        self.lbl_conn = QLabel("Connecting...")
        self.lbl_app = QLabel("App: —")
        btn_panic = QPushButton("Stop All Macros")
        btn_panic.clicked.connect(self._panic_stop)
        btn_ref = QPushButton("Refresh")
        btn_ref.clicked.connect(self._refresh_state_async)
        hdr.addWidget(self.lbl_conn)
        hdr.addSpacing(12)
        hdr.addWidget(self.lbl_app)
        hdr.addSpacing(8)
        hdr.addWidget(btn_panic)
        hdr.addWidget(btn_ref)
        root.addLayout(hdr)

        # Interactive Keyboard Deck
        kbd_grp = QGroupBox("Interactive Keyboard Map")
        kbd_lay = QVBoxLayout(kbd_grp)
        self.kbd = KeyboardWidget()
        self.kbd.keyClicked.connect(self._on_canvas_click)
        self.kbd.keyDragged.connect(self._on_canvas_drag)
        self.kbd.keyHovered.connect(self._on_canvas_hover)
        kbd_lay.addWidget(self.kbd)
        self.lbl_hover = QLabel("Hover over any key to inspect Normal, Fn, and Layer-2 actions.")
        self.lbl_hover.setStyleSheet("color: #94A3B8;")
        kbd_lay.addWidget(self.lbl_hover)
        root.addWidget(kbd_grp)

        # Main 5-Tab Studio
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_lighting_tab()
        self._build_remap_tab()
        self._build_macros_tab()
        self._build_shortcuts_tab()
        self._build_backups_tab()
        self.tabs.currentChanged.connect(lambda _i: self._sync_keyboard_visuals())

        self.statusBar().showMessage("Ready.")

    # --------------------------------------------------------- Tab 1: Lighting

    def _build_lighting_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        top = QHBoxLayout()
        src_grp = QGroupBox("Lighting Source")
        src_lay = QHBoxLayout(src_grp)
        self.rb_src_hw = QRadioButton("On-Board Memory (Offline)")
        self.rb_src_live = QRadioButton("Live Studio & Reactive (~25 FPS)")
        self.rb_src_hw.setChecked(True)
        self.rb_src_hw.toggled.connect(self._on_light_source_toggled)
        src_lay.addWidget(self.rb_src_hw)
        src_lay.addWidget(self.rb_src_live)
        top.addWidget(src_grp)

        sc_grp = QGroupBox("Quick Scenes")
        sc_lay = QHBoxLayout(sc_grp)
        for lbl, sid in (
            ("Rainbow Flow", "rainbow"),
            ("Reactive Ripple", "ripple"),
            ("Gaming WASD", "gaming"),
            ("Crimson Static", "crimson"),
            ("Clean White", "white"),
            ("Lights Off", "off"),
        ):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _c=False, s=sid: self._apply_quick_scene(s))
            sc_lay.addWidget(b)
        top.addWidget(sc_grp, 1)
        lay.addLayout(top)

        # Hardware subpanel
        self.hw_panel = QWidget()
        hw_lay = QHBoxLayout(self.hw_panel)
        hw_lay.setContentsMargins(0, 0, 0, 0)

        modes_grp = QGroupBox("22 Built-In Firmware Modes")
        modes_grid = QGridLayout(modes_grp)
        self.hw_mode_group = QButtonGroup(self)
        for idx, m in enumerate(LED_MODES):
            rb = QRadioButton(m.name)
            self.hw_mode_group.addButton(rb, m.hw)
            modes_grid.addWidget(rb, idx // 3, idx % 3)
        self.hw_mode_group.idClicked.connect(lambda _id: self._apply_hw_mode_async())
        hw_lay.addWidget(modes_grp, 1)

        right_col = QVBoxLayout()
        ctrl_grp = QGroupBox("Controls & 7-Color Palette")
        c_lay = QVBoxLayout(ctrl_grp)

        s_row = QHBoxLayout()
        s_row.addWidget(QLabel("Speed (0–4):"))
        self.sl_hw_speed = QSlider(Qt.Orientation.Horizontal)
        self.sl_hw_speed.setRange(0, 4)
        self.sl_hw_speed.sliderReleased.connect(self._apply_hw_mode_async)
        self.lbl_hw_speed = QLabel("2")
        self.sl_hw_speed.valueChanged.connect(lambda v: self.lbl_hw_speed.setText(str(v)))
        s_row.addWidget(self.sl_hw_speed, 1)
        s_row.addWidget(self.lbl_hw_speed)
        c_lay.addLayout(s_row)

        b_row = QHBoxLayout()
        b_row.addWidget(QLabel("Brightness (0–4):"))
        self.sl_hw_bright = QSlider(Qt.Orientation.Horizontal)
        self.sl_hw_bright.setRange(0, 4)
        self.sl_hw_bright.sliderReleased.connect(self._apply_hw_mode_async)
        self.lbl_hw_bright = QLabel("4")
        self.sl_hw_bright.valueChanged.connect(lambda v: self.lbl_hw_bright.setText(str(v)))
        b_row.addWidget(self.sl_hw_bright, 1)
        b_row.addWidget(self.lbl_hw_bright)
        c_lay.addLayout(b_row)

        rb_row = QHBoxLayout()
        self.chk_hw_rainbow = QCheckBox("Rainbow / Multi-Color Mode")
        self.chk_hw_rainbow.toggled.connect(lambda _c: self._apply_hw_mode_async())
        btn_hw_apply = QPushButton("Apply to Keyboard")
        btn_hw_apply.clicked.connect(self._apply_hw_mode_async)
        rb_row.addWidget(self.chk_hw_rainbow)
        rb_row.addStretch(1)
        rb_row.addWidget(btn_hw_apply)
        c_lay.addLayout(rb_row)

        pal_row = QHBoxLayout()
        pal_row.addWidget(QLabel("Palette:"))
        self.hw_pal_btns: List[QPushButton] = []
        for s in range(7):
            btn = QPushButton(str(s + 1))
            btn.setFixedWidth(36)
            btn.clicked.connect(lambda _c=False, idx=s: self._pick_hw_palette_slot(idx))
            pal_row.addWidget(btn)
            self.hw_pal_btns.append(btn)
        btn_save_pal = QPushButton("Save Palette")
        btn_save_pal.clicked.connect(self._save_hw_palette_async)
        pal_row.addStretch(1)
        pal_row.addWidget(btn_save_pal)
        c_lay.addLayout(pal_row)
        right_col.addWidget(ctrl_grp)

        cm_grp = QGroupBox("On-Board Per-Key Custom Presets (CM1–CM4)")
        cm_lay = QVBoxLayout(cm_grp)
        cm_info = QLabel("Pick a slot, pick a Brush Color, click/drag keys above, then click Save & Activate.")
        cm_info.setStyleSheet("color: #94A3B8;")
        cm_lay.addWidget(cm_info)
        cm_row = QHBoxLayout()
        self.cmb_cm_slot = QComboBox()
        self.cmb_cm_slot.addItems(["1", "2", "3", "4"])
        self.btn_cm_brush = QPushButton("Brush Color")
        self.btn_cm_brush.clicked.connect(self._pick_cm_brush)
        b_cm_load = QPushButton("Load")
        b_cm_load.clicked.connect(self._load_cm_slot)
        b_cm_clr = QPushButton("Clear")
        b_cm_clr.clicked.connect(self._clear_cm_canvas)
        b_cm_save = QPushButton("Save & Activate")
        b_cm_save.clicked.connect(self._save_cm_async)
        for w in (self.cmb_cm_slot, self.btn_cm_brush, b_cm_load, b_cm_clr, b_cm_save):
            cm_row.addWidget(w)
        cm_lay.addLayout(cm_row)
        right_col.addWidget(cm_grp)
        hw_lay.addLayout(right_col, 1)
        lay.addWidget(self.hw_panel, 1)

        # Live Studio subpanel
        self.live_panel = QWidget()
        lv_lay = QHBoxLayout(self.live_panel)
        lv_lay.setContentsMargins(0, 0, 0, 0)

        lv_left = QGroupBox("Live Animations & Reactive Keypresses")
        l_form = QFormLayout(lv_left)
        self.cmb_live_eff = QComboBox()
        self.cmb_live_eff.addItems([e["id"] for e in LIVE_EFFECT_CATALOG])
        self.cmb_live_eff.currentIndexChanged.connect(lambda _i: self._push_live_async())
        self.cmb_live_react = QComboBox()
        self.cmb_live_react.addItems([r["id"] for r in REACTIVE_CATALOG])
        self.cmb_live_react.currentIndexChanged.connect(lambda _i: self._push_live_async())
        l_form.addRow("Effect:", self.cmb_live_eff)
        l_form.addRow("Reactive Typing:", self.cmb_live_react)

        col_row = QHBoxLayout()
        self.btn_live_c1 = QPushButton("Color 1")
        self.btn_live_c1.clicked.connect(lambda: self._pick_live_color(1))
        self.btn_live_c2 = QPushButton("Color 2")
        self.btn_live_c2.clicked.connect(lambda: self._pick_live_color(2))
        self.chk_react_rainbow = QCheckBox("Rainbow Ripple")
        self.chk_react_rainbow.setChecked(True)
        self.chk_react_rainbow.toggled.connect(lambda _c: self._push_live_async())
        self.btn_live_rc = QPushButton("Ripple Color")
        self.btn_live_rc.clicked.connect(lambda: self._pick_live_color(3))
        b_pulse = QPushButton("Test Wave")
        b_pulse.clicked.connect(lambda: self.ctrl.live_engine.trigger_key("g"))
        for w in (self.btn_live_c1, self.btn_live_c2, self.chk_react_rainbow, self.btn_live_rc, b_pulse):
            col_row.addWidget(w)
        l_form.addRow("Colors:", col_row)

        self.sl_live_speed = QSlider(Qt.Orientation.Horizontal); self.sl_live_speed.setRange(10, 250); self.sl_live_speed.setValue(55)
        self.sl_live_bright = QSlider(Qt.Orientation.Horizontal); self.sl_live_bright.setRange(5, 100); self.sl_live_bright.setValue(90)
        self.sl_live_rdur = QSlider(Qt.Orientation.Horizontal); self.sl_live_rdur.setRange(20, 200); self.sl_live_rdur.setValue(75)
        self.sl_live_fps = QSlider(Qt.Orientation.Horizontal); self.sl_live_fps.setRange(8, 35); self.sl_live_fps.setValue(25)
        for lbl, sl in (("Speed:", self.sl_live_speed), ("Brightness (%):", self.sl_live_bright), ("Ripple Fade (cs):", self.sl_live_rdur), ("Frame Rate (FPS):", self.sl_live_fps)):
            sl.sliderReleased.connect(self._push_live_async)
            l_form.addRow(lbl, sl)
        btn_lv_apply = QPushButton("Apply Live Settings")
        btn_lv_apply.clicked.connect(self._push_live_async)
        l_form.addRow("", btn_lv_apply)
        lv_lay.addWidget(lv_left, 1)

        lv_right = QGroupBox("108-Key Live Painter")
        pr_lay = QVBoxLayout(lv_right)
        pr_lay.addWidget(QLabel("Choose Brush Color, select Custom Paint (or click cluster buttons), then click/drag keys above."))
        pr_row = QHBoxLayout()
        self.btn_live_brush = QPushButton("Brush Color")
        self.btn_live_brush.clicked.connect(self._pick_live_brush)
        pr_row.addWidget(self.btn_live_brush)
        for lbl, ks in (("WASD", ["w", "a", "s", "d"]), ("Arrows", ["up", "down", "left", "right"]), ("M1–M4", ["m1", "m2", "m3", "m4"])):
            b = QPushButton(f"Paint {lbl}")
            b.clicked.connect(lambda _c=False, keys=ks: self._paint_live_cluster(keys))
            pr_row.addWidget(b)
        b_clr = QPushButton("Clear Paint")
        b_clr.clicked.connect(self._clear_live_paint)
        pr_row.addWidget(b_clr)
        pr_lay.addLayout(pr_row)
        pr_lay.addStretch(1)
        lv_lay.addWidget(lv_right, 1)

        self.live_panel.hide()
        lay.addWidget(self.live_panel, 1)

        self.tabs.addTab(tab, "Lighting")

    # --------------------------------------------------------- Tab 2: Keys, Fn & Layer-2

    def _build_remap_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        top = QHBoxLayout()
        lyr_grp = QGroupBox("Editing Layer")
        lyr_lay = QHBoxLayout(lyr_grp)
        self.rb_layer_norm = QRadioButton("Normal Key Press")
        self.rb_layer_fn = QRadioButton("Holding Fn + Key (Hardware 48-Slot Limit)")
        self.rb_layer_l2 = QRadioButton("Unlimited Layer-2 (108 Software Keys)")
        self.rb_layer_norm.setChecked(True)
        for rb in (self.rb_layer_norm, self.rb_layer_fn, self.rb_layer_l2):
            rb.toggled.connect(lambda _c: self._refresh_remap_views())
            lyr_lay.addWidget(rb)
        self.lbl_fn_cap = QLabel("Fn: 31/48")
        lyr_lay.addWidget(self.lbl_fn_cap)
        top.addWidget(lyr_grp, 1)

        btn_m_f13 = QPushButton("Unlock M1–M4 (F13–F16)")
        btn_m_f13.clicked.connect(lambda: self._set_m_keys_async("f13_f16"))
        btn_m_rst = QPushButton("Reset M1–M4")
        btn_m_rst.clicked.connect(lambda: self._set_m_keys_async("factory"))
        top.addWidget(btn_m_f13)
        top.addWidget(btn_m_rst)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)

        # Left Editor Card
        ed = QGroupBox("Selected Key Action")
        ed_lay = QVBoxLayout(ed)
        self.lbl_sel_title = QLabel("Click any key on the keyboard map above")
        self.lbl_sel_title.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.lbl_sel_sub = QLabel("Pick a Normal press, hardware Fn action (48 max), or Unlimited Layer-2 macro.")
        self.lbl_sel_sub.setWordWrap(True)
        self.lbl_sel_sub.setStyleSheet("color: #94A3B8;")
        ed_lay.addWidget(self.lbl_sel_title)
        ed_lay.addWidget(self.lbl_sel_sub)

        # Dynamic Fn+Key Macro box
        self.fn_macro_grp = QGroupBox("1-Click Fn + Key Macro")
        fm_lay = QHBoxLayout(self.fn_macro_grp)
        fm_lay.addWidget(QLabel("Bind holding Fn + this key to an F13–F24 Macro automatically:"), 1)
        b_fn_mac = QPushButton("Create Fn+Key Macro")
        b_fn_mac.clicked.connect(self._create_fn_macro_async)
        fm_lay.addWidget(b_fn_mac)
        self.fn_macro_grp.hide()
        ed_lay.addWidget(self.fn_macro_grp)

        # Dynamic Unlimited Layer-2 Setup box
        self.l2_setup_grp = QGroupBox("Unlimited Layer-2 Activation Key (Uses 0 Hardware Fn Slots!)")
        l2_lay = QHBoxLayout(self.l2_setup_grp)
        l2_lay.addWidget(QLabel("Assign spare key as Layer-2 Hold Key (F24):"))
        for lbl, kid in (("Menu Key", "menu"), ("Right Alt", "ralt"), ("CapsLock", "caps"), ("M4", "m4"), ("Disable L2", "off")):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _c=False, k=kid: self._bind_layer2_key_async(k))
            l2_lay.addWidget(b)
        self.l2_setup_grp.hide()
        ed_lay.addWidget(self.l2_setup_grp)

        # Quick Actions Grid
        self.qbind_grp = QGroupBox("Quick Actions")
        qg = QGridLayout(self.qbind_grp)
        quick_items = [
            ("Play/Pause", "Play/Pause"), ("Mute", "Mute"), ("Vol +", "Vol +"),
            ("Vol -", "Vol -"), ("Next", "Next Track"), ("Prev", "Prev Track"),
            ("Calc", "Calculator"), ("Browser", "Browser Home"), ("Mouse Left", "Mouse Left"),
            ("Disable", "Disabled"),
        ]
        for i, (lbl, spec) in enumerate(quick_items):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _c=False, sp=spec: self._apply_quick_bind(sp))
            qg.addWidget(b, i // 5, i % 5)
        ed_lay.addWidget(self.qbind_grp)

        form = QFormLayout()
        row_p = QHBoxLayout()
        self.cmb_remap_preset = QComboBox()
        b_cap = QPushButton("Capture Key...")
        b_cap.clicked.connect(self._capture_remap_binding)
        row_p.addWidget(self.cmb_remap_preset, 1)
        row_p.addWidget(b_cap)
        self.ed_remap_custom = QLineEdit()
        self.ed_remap_custom.setPlaceholderText("e.g. Ctrl+A, Ctrl+Shift+T, F13, Disabled")
        form.addRow("Choose Action:", row_p)
        form.addRow("Custom Combo:", self.ed_remap_custom)
        ed_lay.addLayout(form)

        act_row = QHBoxLayout()
        self.btn_remap_save = QPushButton("Save Binding")
        self.btn_remap_save.clicked.connect(self._save_remap_async)
        self.btn_fn_free = QPushButton("Remove Fn & Free Slot")
        self.btn_fn_free.clicked.connect(self._clear_fn_slot_async)
        b_rst = QPushButton("Reset Key Default")
        b_rst.clicked.connect(self._reset_key_default_async)
        act_row.addWidget(self.btn_remap_save)
        act_row.addWidget(self.btn_fn_free)
        act_row.addStretch(1)
        act_row.addWidget(b_rst)
        ed_lay.addLayout(act_row)
        ed_lay.addStretch(1)
        split.addWidget(ed)

        # Right Table
        tbl_grp = QGroupBox("Active Layer Map (Click row to select key)")
        tbl_lay = QVBoxLayout(tbl_grp)
        self.tbl_remap = QTableWidget(0, 3)
        self.tbl_remap.setHorizontalHeaderLabels(["Key", "Action", "Slot / Trigger"])
        self.tbl_remap.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_remap.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_remap.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_remap.itemSelectionChanged.connect(self._on_remap_table_select)
        tbl_lay.addWidget(self.tbl_remap)
        split.addWidget(tbl_grp)
        split.setSizes([560, 480])

        lay.addWidget(split, 1)
        self.tabs.addTab(tab, "Keys && Fn Layer")

    # --------------------------------------------------------- Tab 3: Macros

    def _build_macros_tab(self) -> None:
        tab = QWidget()
        lay = QHBoxLayout(tab)

        left = QWidget()
        left.setFixedWidth(340)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 0, 0)

        tpl_grp = QGroupBox("Quick Create Template")
        tg = QGridLayout(tpl_grp)
        for i, (lbl, tkey) in enumerate((("Blank", "blank"), ("Type Text", "text"), ("Hotkey", "combo"), ("Rapid Click", "clicker"), ("Open URL/App", "url"))):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _c=False, k=tkey: self._new_macro_template(k))
            tg.addWidget(b, i // 2, i % 2)
        l_lay.addWidget(tpl_grp)

        list_grp = QGroupBox("Saved Macros")
        ll = QVBoxLayout(list_grp)
        self.tbl_macros = QTableWidget(0, 3)
        self.tbl_macros.setHorizontalHeaderLabels(["Macro", "Trigger", "On"])
        self.tbl_macros.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_macros.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_macros.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_macros.itemSelectionChanged.connect(self._on_macro_select)
        ll.addWidget(self.tbl_macros)
        l_lay.addWidget(list_grp, 1)
        lay.addWidget(left)

        right = QGroupBox("Macro Editor")
        r_lay = QVBoxLayout(right)

        top_m = QHBoxLayout()
        top_m.addWidget(QLabel("Name:"))
        self.ed_m_name = QLineEdit()
        top_m.addWidget(self.ed_m_name, 1)
        b_run = QPushButton("Test Run"); b_run.clicked.connect(self._run_macro_now)
        b_sav = QPushButton("Save Macro"); b_sav.clicked.connect(self._save_macro_async)
        b_del = QPushButton("Delete"); b_del.clicked.connect(self._delete_macro_async)
        for w in (b_run, b_sav, b_del):
            top_m.addWidget(w)
        r_lay.addLayout(top_m)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Play Mode:"))
        self.cmb_m_mode = QComboBox()
        self.cmb_m_mode.addItems(["once", "loop", "while_held", "toggle"])
        mode_row.addWidget(self.cmb_m_mode)
        mode_row.addWidget(QLabel("Repeats:"))
        self.sp_m_loops = QSpinBox(); self.sp_m_loops.setRange(1, 999); self.sp_m_loops.setValue(1)
        mode_row.addWidget(self.sp_m_loops)
        mode_row.addWidget(QLabel("App Filter:"))
        self.ed_m_app = QLineEdit(); self.ed_m_app.setPlaceholderText("Optional e.g. code|chrome")
        mode_row.addWidget(self.ed_m_app, 1)
        r_lay.addLayout(mode_row)

        trig_grp = QGroupBox("Trigger Binding")
        tl = QVBoxLayout(trig_grp)
        t1 = QHBoxLayout()
        self.ed_m_trig = QLineEdit("f13"); self.ed_m_trig.setFixedWidth(95)
        t1.addWidget(QLabel("Key:")); t1.addWidget(self.ed_m_trig)
        for lbl, fk in (("M1", "f13"), ("M2", "f14"), ("M3", "f15"), ("M4", "f16")):
            b = QPushButton(lbl); b.setFixedWidth(44); b.clicked.connect(lambda _c=False, f=fk: self.ed_m_trig.setText(f))
            t1.addWidget(b)
        b_tcap = QPushButton("Capture Key..."); b_tcap.clicked.connect(self._capture_macro_trigger)
        t1.addWidget(b_tcap)
        t1.addStretch(1)
        tl.addLayout(t1)

        t2 = QHBoxLayout()
        t2.addWidget(QLabel("Modifiers:"))
        self.mod_chks: Dict[str, QCheckBox] = {}
        for m, title in (("ctrl", "Ctrl"), ("shift", "Shift"), ("alt", "Alt"), ("win", "Win"), ("layer2", "Layer-2")):
            chk = QCheckBox(title)
            t2.addWidget(chk)
            self.mod_chks[m] = chk
        t2.addStretch(1)
        self.chk_m_en = QCheckBox("Enabled"); self.chk_m_en.setChecked(True)
        self.chk_m_sup = QCheckBox("Block Original Key"); self.chk_m_sup.setChecked(True)
        t2.addWidget(self.chk_m_en); t2.addWidget(self.chk_m_sup)
        tl.addLayout(t2)
        r_lay.addWidget(trig_grp)

        rec_row = QHBoxLayout()
        self.btn_rec_start = QPushButton("Record Live Keys"); self.btn_rec_start.clicked.connect(self._start_recording)
        self.btn_rec_stop = QPushButton("Stop Recording"); self.btn_rec_stop.setEnabled(False); self.btn_rec_stop.clicked.connect(self._stop_recording)
        self.chk_rec_mouse = QCheckBox("Include Mouse")
        self.lbl_rec_status = QLabel("Press Esc anytime while recording to stop.")
        self.lbl_rec_status.setStyleSheet("color: #94A3B8;")
        for w in (self.btn_rec_start, self.btn_rec_stop, self.chk_rec_mouse, self.lbl_rec_status):
            rec_row.addWidget(w)
        rec_row.addStretch(1)
        r_lay.addLayout(rec_row)

        st_bar = QHBoxLayout()
        for lbl, st in (("+ Key/Combo", "key_tap"), ("+ Type Text", "text"), ("+ Wait (ms)", "delay"), ("+ Click", "mouse_click"), ("+ App/URL", "command"), ("+ Hold Key", "key_down"), ("+ Release", "key_up")):
            b = QPushButton(lbl); b.clicked.connect(lambda _c=False, t=st: self._add_step_dialog(t))
            st_bar.addWidget(b)
        r_lay.addLayout(st_bar)

        tl_row = QHBoxLayout()
        self.tbl_steps = QTableWidget(0, 3)
        self.tbl_steps.setHorizontalHeaderLabels(["#", "Action", "Details"])
        self.tbl_steps.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_steps.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_steps.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tl_row.addWidget(self.tbl_steps, 1)
        mv_col = QVBoxLayout()
        b_up = QPushButton("Up"); b_up.clicked.connect(lambda: self._move_step(-1))
        b_dn = QPushButton("Down"); b_dn.clicked.connect(lambda: self._move_step(1))
        b_rm = QPushButton("Delete"); b_rm.clicked.connect(self._delete_step)
        for w in (b_up, b_dn, b_rm):
            mv_col.addWidget(w)
        mv_col.addStretch(1)
        tl_row.addLayout(mv_col)
        r_lay.addLayout(tl_row, 1)

        lay.addWidget(right, 1)
        self.tabs.addTab(tab, "Macros")

    # --------------------------------------------------------- Tab 4: Shortcut Glow

    def _build_shortcuts_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        top = QHBoxLayout()
        self.chk_sc_en = QCheckBox("Enable Shortcut & App Highlighting (requires Live Studio mode)")
        self.chk_sc_en.toggled.connect(lambda _c: self._push_live_async())
        top.addWidget(self.chk_sc_en)
        top.addWidget(QLabel("Background Dim:"))
        self.sl_sc_dim = QSlider(Qt.Orientation.Horizontal); self.sl_sc_dim.setRange(5, 100); self.sl_sc_dim.setValue(22)
        self.sl_sc_dim.sliderReleased.connect(self._push_live_async)
        top.addWidget(self.sl_sc_dim, 1)
        b_apply = QPushButton("Apply Glow Settings"); b_apply.clicked.connect(self._push_live_async)
        top.addWidget(b_apply)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.tbl_rules = QTableWidget(0, 4)
        self.tbl_rules.setHorizontalHeaderLabels(["Rule Name", "Modifiers", "App", "Active"])
        self.tbl_rules.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_rules.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_rules.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_rules.itemSelectionChanged.connect(self._on_rule_select)
        split.addWidget(self.tbl_rules)

        ed = QGroupBox("Edit Rule")
        f = QFormLayout(ed)
        self.ed_r_name = QLineEdit()
        self.ed_r_app = QLineEdit()
        self.ed_r_mods = QLineEdit()
        self.ed_r_keys = QLineEdit()
        self.chk_r_en = QCheckBox("Enabled"); self.chk_r_en.setChecked(True)
        self.btn_r_col = QPushButton("Highlight Color")
        self.btn_r_col.clicked.connect(self._pick_rule_color)
        f.addRow("Name:", self.ed_r_name)
        f.addRow("App Pattern:", self.ed_r_app)
        f.addRow("Modifiers (ctrl,alt,win,layer2):", self.ed_r_mods)
        f.addRow("Keys (c,v,x,z,f5):", self.ed_r_keys)
        f.addRow(self.chk_r_en, self.btn_r_col)

        r_btns = QHBoxLayout()
        b_rs = QPushButton("Save Rule"); b_rs.clicked.connect(self._save_rule)
        b_rn = QPushButton("+ New Rule"); b_rn.clicked.connect(self._new_rule)
        b_rd = QPushButton("Delete"); b_rd.clicked.connect(self._delete_rule)
        for w in (b_rs, b_rn, b_rd):
            r_btns.addWidget(w)
        f.addRow(r_btns)
        split.addWidget(ed)
        split.setSizes([520, 480])
        lay.addWidget(split, 1)

        self.tabs.addTab(tab, "Shortcut Glow")

    # --------------------------------------------------------- Tab 5: Profiles & Backups

    def _build_backups_tab(self) -> None:
        tab = QWidget()
        root_lay = QVBoxLayout(tab)

        boot_grp = QGroupBox("Auto-Start & System Tray")
        boot_lay = QVBoxLayout(boot_grp)
        boot_top = QHBoxLayout()
        self.chk_autostart = QCheckBox("Start automatically when you log in (minimized to system tray)")
        self.chk_autostart.toggled.connect(self._on_autostart_toggled)
        boot_top.addWidget(self.chk_autostart)
        boot_top.addStretch(1)
        boot_lay.addLayout(boot_top)
        self.lbl_autostart_info = QLabel("Startup target: checking...")
        self.lbl_autostart_info.setStyleSheet("color: #94A3B8; font-size: 11px;")
        self.lbl_autostart_info.setWordWrap(True)
        boot_lay.addWidget(self.lbl_autostart_info)
        root_lay.addWidget(boot_grp)

        lay = QHBoxLayout()
        root_lay.addLayout(lay, 1)

        left = QGroupBox("Saved Profiles")
        ll = QVBoxLayout(left)
        prow = QHBoxLayout()
        self.ed_prof_name = QLineEdit(); self.ed_prof_name.setPlaceholderText("e.g. Gaming, Coding, Work")
        b_psav = QPushButton("Save Current"); b_psav.clicked.connect(self._save_profile_async)
        prow.addWidget(self.ed_prof_name, 1); prow.addWidget(b_psav)
        ll.addLayout(prow)
        self.tbl_profiles = QTableWidget(0, 2)
        self.tbl_profiles.setHorizontalHeaderLabels(["Profile Name", "Created (UTC)"])
        self.tbl_profiles.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_profiles.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        ll.addWidget(self.tbl_profiles, 1)
        pbtns = QHBoxLayout()
        b_pl = QPushButton("Load Selected"); b_pl.clicked.connect(self._apply_profile_async)
        b_pd = QPushButton("Delete"); b_pd.clicked.connect(self._delete_profile_async)
        pbtns.addWidget(b_pl); pbtns.addWidget(b_pd)
        ll.addLayout(pbtns)
        lay.addWidget(left, 1)

        right = QGroupBox("Safety Flash Backups & Hardware Diagnostics")
        rl = QVBoxLayout(right)
        b_top = QHBoxLayout()
        b_bn = QPushButton("Create Backup Now"); b_bn.clicked.connect(self._create_backup_async)
        b_br = QPushButton("Restore Selected Backup"); b_br.clicked.connect(self._restore_backup_async)
        b_top.addWidget(b_bn); b_top.addWidget(b_br)
        rl.addLayout(b_top)
        self.tbl_backups = QTableWidget(0, 3)
        self.tbl_backups.setHorizontalHeaderLabels(["Tag", "Timestamp", "File"])
        self.tbl_backups.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_backups.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        rl.addWidget(self.tbl_backups, 1)
        self.txt_diag = QTextEdit(); self.txt_diag.setReadOnly(True); self.txt_diag.setFont(QFont("Consolas", 9))
        rl.addWidget(self.txt_diag, 1)
        lay.addWidget(right, 1)

        self.tabs.addTab(tab, "Profiles && Startup")

    # ------------------------------------------------------------------ State Sync & Polling

    def _refresh_state_async(self) -> None:
        self.statusBar().showMessage("Reading state from keyboard...")
        self._run_bg(lambda: self.ctrl.get_full_state(refresh=True), self._on_state_loaded)

    def _on_state_loaded(self, full: Dict[str, Any]) -> None:
        self.full = full
        hw = full.get("hardware") or {}
        dev = hw.get("device") or {}
        if full.get("connected"):
            self.lbl_conn.setText(f"● Connected: {dev.get('product', 'K668')} ({dev.get('vid', '0x258A')}:{dev.get('pid', '0x0049')})")
            self.lbl_conn.setStyleSheet("color: #4ADE80; font-weight: bold;")
        else:
            self.lbl_conn.setText("○ Disconnected")
            self.lbl_conn.setStyleSheet("color: #FBBF24; font-weight: bold;")

        live_cfg = (full.get("live") or {}).get("config") or {}
        is_live = bool(live_cfg.get("enabled"))
        self.rb_src_live.blockSignals(True); self.rb_src_hw.blockSignals(True)
        self.rb_src_live.setChecked(is_live); self.rb_src_hw.setChecked(not is_live)
        self.rb_src_live.blockSignals(False); self.rb_src_hw.blockSignals(False)
        self.hw_panel.setVisible(not is_live)
        self.live_panel.setVisible(is_live)

        lighting = hw.get("lighting") or {}
        if lighting:
            ahw = int(lighting.get("active_hw", 1))
            btn = self.hw_mode_group.button(ahw)
            if btn:
                btn.setChecked(True)
            ms = (lighting.get("modes") or {}).get(str(ahw), {"speed": 2, "brightness": 4, "color": 0, "rainbow": 1})
            self.sl_hw_speed.blockSignals(True); self.sl_hw_speed.setValue(ms.get("speed", 2)); self.sl_hw_speed.blockSignals(False)
            self.lbl_hw_speed.setText(str(ms.get("speed", 2)))
            self.sl_hw_bright.blockSignals(True); self.sl_hw_bright.setValue(ms.get("brightness", 4)); self.sl_hw_bright.blockSignals(False)
            self.lbl_hw_bright.setText(str(ms.get("brightness", 4)))
            self.chk_hw_rainbow.blockSignals(True); self.chk_hw_rainbow.setChecked(bool(ms.get("rainbow", False))); self.chk_hw_rainbow.blockSignals(False)
            self.hw_color_slot = ms.get("color", 0)
            self._refresh_hw_palette_buttons()

        if live_cfg:
            self.cmb_live_eff.blockSignals(True); self.cmb_live_eff.setCurrentText(live_cfg.get("effect", "rainbow_wave")); self.cmb_live_eff.blockSignals(False)
            self.cmb_live_react.blockSignals(True); self.cmb_live_react.setCurrentText(live_cfg.get("reactive_mode", "ripple")); self.cmb_live_react.blockSignals(False)
            self.sl_live_speed.setValue(int(round(live_cfg.get("speed", 0.55) * 100)))
            self.sl_live_bright.setValue(int(round(live_cfg.get("brightness", 0.90) * 100)))
            self.sl_live_rdur.setValue(int(round(live_cfg.get("reactive_duration", 0.75) * 100)))
            self.sl_live_fps.setValue(int(live_cfg.get("fps", 25)))
            self.chk_react_rainbow.blockSignals(True); self.chk_react_rainbow.setChecked(bool(live_cfg.get("reactive_rainbow", True))); self.chk_react_rainbow.blockSignals(False)
            self.live_c1 = live_cfg.get("color1", "#FF3B30")
            self.live_c2 = live_cfg.get("color2", "#00A8FF")
            self.live_rcolor = live_cfg.get("reactive_color", "#FFFFFF")
            self._style_color_btn(self.btn_live_c1, self.live_c1)
            self._style_color_btn(self.btn_live_c2, self.live_c2)
            self._style_color_btn(self.btn_live_rc, self.live_rcolor)
            self._style_color_btn(self.btn_live_brush, self.live_paint_brush)
            self._style_color_btn(self.btn_cm_brush, self.cm_brush)
            self.chk_sc_en.blockSignals(True); self.chk_sc_en.setChecked(bool(live_cfg.get("shortcut_highlighting", True))); self.chk_sc_en.blockSignals(False)
            self.sl_sc_dim.setValue(int(round(live_cfg.get("shortcut_dim_bg", 0.22) * 100)))

        if not self._preset_label_to_spec and "remap_catalog" in full:
            cat = full["remap_catalog"]
            self.cmb_remap_preset.clear()
            for sec in ("f13_f24", "media", "mouse", "special", "standard"):
                for item in cat.get(sec, []):
                    lbl = f"{item['label']} ({item['spec']})" if item["label"].lower() != item["spec"].lower() else item["label"]
                    self._preset_label_to_spec[lbl] = item["spec"]
                    self.cmb_remap_preset.addItem(lbl)

        self._refresh_remap_views()
        self._refresh_macros_list()
        self._refresh_rules_table()
        self._refresh_profiles_and_backups()
        self._sync_keyboard_visuals()
        self.statusBar().showMessage("Ready.", 2500)

    def _poll_live_ui(self) -> None:
        try:
            prev = self.ctrl.get_live_preview()
            live = prev.get("live") or {}
            mods = live.get("active_modifiers") or []
            app = live.get("active_app") or "—"
            self.lbl_app.setText(f"[{'+'.join(m.upper() for m in mods)}] {app}" if mods else f"App: {app}")

            rec = prev.get("recording") or {}
            if rec.get("recording"):
                self._was_recording = True
                self.btn_rec_start.setEnabled(False)
                self.btn_rec_stop.setEnabled(True)
                self.lbl_rec_status.setText(f"Recording... ({len(rec.get('steps', []))} events — press Esc to finish)")
            elif self._was_recording:
                self._was_recording = False
                self.btn_rec_start.setEnabled(True)
                self.btn_rec_stop.setEnabled(False)
                steps = rec.get("steps") or []
                self.lbl_rec_status.setText(f"Captured {len(steps)} steps!")
                if self.draft_macro is None:
                    self._new_macro_template("blank")
                self.draft_macro["steps"].extend(steps)
                self._refresh_steps_table()

            tab_idx = self.tabs.currentIndex()
            if (tab_idx == 0 and self.rb_src_live.isChecked()) or tab_idx == 3:
                self.kbd.set_visual_state(selected_id=self.selected_key_id, colors=live.get("preview") or {})
        except Exception:
            pass

    @staticmethod
    def _style_color_btn(btn: QPushButton, hex_c: str) -> None:
        fg = "#0B0E14" if _luminance(hex_c) > 0.6 else "#FFFFFF"
        btn.setStyleSheet(f"background-color: {hex_c}; color: {fg}; font-weight: bold;")

    # ------------------------------------------------------------------ Canvas Events

    def _sync_keyboard_visuals(self) -> None:
        hw = self.full.get("hardware") or {}
        keys = hw.get("keys") or []
        dots: Dict[str, str] = {}
        sublabels: Dict[str, str] = {}
        colors: Dict[str, str] = {}

        tab_idx = self.tabs.currentIndex()
        is_fn = self.rb_layer_fn.isChecked()
        is_l2 = self.rb_layer_l2.isChecked()
        f_macro_labels = {f"F{n}" for n in range(13, 25)}

        l2_by_key = {
            m.get("trigger_key"): m.get("name", "Macro")
            for m in (self.full.get("macros") or [])
            if m.get("enabled") and "layer2" in (m.get("trigger_modifiers") or [])
        }

        for hk in keys:
            kid = hk["id"]
            fn_obj = hk.get("fn")
            if kid in l2_by_key:
                dots[kid] = "#00D2FF"
            elif fn_obj and fn_obj.get("code", 0) != 0:
                dots[kid] = "#F59E0B" if fn_obj.get("label", "") in f_macro_labels else "#22C55E"

            if tab_idx == 1:
                if is_l2:
                    if kid in l2_by_key:
                        sublabels[kid] = l2_by_key[kid]
                elif is_fn:
                    if fn_obj and fn_obj.get("code", 0) != 0:
                        sublabels[kid] = fn_obj.get("label", "")
                else:
                    if hk.get("normal") and hk["normal"].get("code", 0) != 0:
                        sublabels[kid] = hk["normal"].get("label", "")

        if tab_idx == 0:
            if self.rb_src_live.isChecked():
                live_st = self.full.get("live") or {}
                colors = dict(live_st.get("preview") or ((live_st.get("config") or {}).get("per_key") or {}))
            else:
                checked_id = self.hw_mode_group.checkedId()
                if checked_id == 21 or self.cm_canvas:
                    for mtx, hc in self.cm_canvas.items():
                        kd = KEY_BY_MATRIX.get(mtx)
                        if kd:
                            colors[kd.id] = hc
                elif not self.chk_hw_rainbow.isChecked() and self.hw_color_slot < len(self.hw_palette_hex):
                    c = self.hw_palette_hex[self.hw_color_slot]
                    colors = {k.id: c for k in K668_KEYS}

        self.kbd.set_visual_state(selected_id=self.selected_key_id, colors=colors, sublabels=sublabels, dots=dots)

    def _on_canvas_click(self, kid: str) -> None:
        tab_idx = self.tabs.currentIndex()
        if tab_idx == 0:
            if self.rb_src_live.isChecked():
                self.ctrl.live_engine.trigger_key(kid)
                if self.cmb_live_eff.currentText() == "static_paint":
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
            self.ed_m_trig.setText(kid)
            self.statusBar().showMessage(f"Macro trigger set to {kid.upper()}", 2500)

    def _on_canvas_drag(self, kid: str) -> None:
        if self.tabs.currentIndex() != 0:
            return
        if self.rb_src_live.isChecked() and self.cmb_live_eff.currentText() == "static_paint":
            self._paint_live_single(kid)
        elif self.rb_src_hw.isChecked():
            kdef = KEY_BY_ID.get(kid)
            if kdef:
                self.cm_canvas[kdef.matrix_idx] = self.cm_brush
                self._sync_keyboard_visuals()

    def _on_canvas_hover(self, kid: str) -> None:
        if not kid:
            self.lbl_hover.setText("Hover over any key to inspect Normal, Fn, and Layer-2 actions.")
            return
        hk = next((k for k in ((self.full.get("hardware") or {}).get("keys") or []) if k["id"] == kid), None)
        if hk:
            norm = hk["normal"]["label"]
            fn_lbl = hk["fn"]["label"] if (hk.get("fn") and hk["fn"]["code"] != 0) else "Free"
            self.lbl_hover.setText(f"{hk['label']}  |  Normal: {norm}  |  Fn + {hk['label']}: {fn_lbl}")

    # ------------------------------------------------------------------ Lighting Handlers

    def _on_light_source_toggled(self, hw_checked: bool) -> None:
        is_live = not hw_checked
        self.hw_panel.setVisible(not is_live)
        self.live_panel.setVisible(is_live)
        self._run_bg(
            lambda: self.ctrl.update_live_config({"enabled": is_live}),
            lambda st: (self.full.update({"live": st}), self._sync_keyboard_visuals()),
        )

    def _apply_quick_scene(self, scene: str) -> None:
        if scene in ("rainbow", "crimson", "white", "off"):
            self.rb_src_hw.setChecked(True)
            payload = {
                "rainbow": {"hw": 13, "speed": 3, "brightness": 4, "rainbow": True, "pause_live": True},
                "crimson": {"hw": 1, "brightness": 4, "color": 0, "rainbow": False, "pause_live": True},
                "white": {"hw": 1, "brightness": 4, "color": 6, "rainbow": False, "pause_live": True},
                "off": {"hw": 0, "pause_live": True},
            }[scene]
            self._run_bg(lambda: self.ctrl.apply_hw_mode(payload), lambda _h: self._refresh_state_async())
        else:
            self.rb_src_live.setChecked(True)
            if scene == "ripple":
                patch = {"enabled": True, "effect": "ocean", "reactive_mode": "ripple", "reactive_rainbow": True, "brightness": 0.9}
            else:
                patch = {
                    "enabled": True, "effect": "static_paint", "reactive_mode": "highlight",
                    "per_key": {"w": "#FF2E4C", "a": "#FF2E4C", "s": "#FF2E4C", "d": "#FF2E4C", "space": "#00D2FF", "lshift": "#00D2FF", "m1": "#F59E0B", "m2": "#F59E0B", "m3": "#F59E0B", "m4": "#F59E0B"},
                }
            self._run_bg(lambda: self.ctrl.update_live_config(patch), lambda _s: self._refresh_state_async())

    def _refresh_hw_palette_buttons(self) -> None:
        hw = self.full.get("hardware") or {}
        ahw = self.hw_mode_group.checkedId()
        if ahw < 0:
            ahw = 1
        pal = (hw.get("palettes") or {}).get(str(ahw)) or [f"#{c:06X}" for c in DEFAULT_PALETTE]
        self.hw_palette_hex = list(pal)
        for idx, btn in enumerate(self.hw_pal_btns):
            c = pal[idx] if idx < len(pal) else "#FFFFFF"
            self._style_color_btn(btn, c)
            btn.setFlat(idx != self.hw_color_slot)

    def _pick_hw_palette_slot(self, slot: int) -> None:
        self.hw_color_slot = slot
        self.chk_hw_rainbow.setChecked(False)
        chosen = QColorDialog.getColor(QColor(self.hw_palette_hex[slot]), self, f"Color Slot {slot + 1}")
        if chosen.isValid():
            self.hw_palette_hex[slot] = chosen.name().upper()
            self._style_color_btn(self.hw_pal_btns[slot], self.hw_palette_hex[slot])
        self._apply_hw_mode_async()

    def _save_hw_palette_async(self) -> None:
        hw_id = max(1, self.hw_mode_group.checkedId())
        cols = list(self.hw_palette_hex)
        self._run_bg(
            lambda: self.ctrl.apply_hw_palette({"hw": hw_id, "colors": cols}),
            lambda h: (self.full.update({"hardware": h}), self._refresh_hw_palette_buttons(), self.statusBar().showMessage("Palette saved to keyboard!", 2500)),
        )

    def _apply_hw_mode_async(self) -> None:
        hw_id = self.hw_mode_group.checkedId()
        if hw_id < 0:
            hw_id = 1
        body = {
            "hw": hw_id,
            "speed": self.sl_hw_speed.value(),
            "brightness": self.sl_hw_bright.value(),
            "color": self.hw_color_slot,
            "rainbow": self.chk_hw_rainbow.isChecked(),
            "palette": list(self.hw_palette_hex),
            "pause_live": True,
        }
        self._run_bg(
            lambda: self.ctrl.apply_hw_mode(body),
            lambda h: (self.full.update({"hardware": h}), self._refresh_hw_palette_buttons(), self._sync_keyboard_visuals(), self.statusBar().showMessage("Hardware RGB updated!", 2500)),
        )

    def _pick_cm_brush(self) -> None:
        c = QColorDialog.getColor(QColor(self.cm_brush), self, "Select Brush Color")
        if c.isValid():
            self.cm_brush = c.name().upper()
            self._style_color_btn(self.btn_cm_brush, self.cm_brush)

    def _load_cm_slot(self) -> None:
        slot = self.cmb_cm_slot.currentText()
        preset = ((self.full.get("hardware") or {}).get("custom_presets") or {}).get(slot) or {}
        self.cm_canvas = {int(k): v for k, v in preset.items()}
        self._sync_keyboard_visuals()
        self.statusBar().showMessage(f"Loaded Custom Slot {slot} ({len(self.cm_canvas)} keys)", 2500)

    def _clear_cm_canvas(self) -> None:
        self.cm_canvas.clear()
        self._sync_keyboard_visuals()

    def _save_cm_async(self) -> None:
        slot = int(self.cmb_cm_slot.currentText())
        cmap = {str(k): v for k, v in self.cm_canvas.items()}
        self._run_bg(
            lambda: self.ctrl.apply_hw_custom_preset({"preset": slot, "colors": cmap, "activate": True}),
            lambda h: (self.full.update({"hardware": h}), self.hw_mode_group.button(21).setChecked(True), self._sync_keyboard_visuals(), self.statusBar().showMessage(f"Custom Slot {slot} saved & active!", 2500)),
        )

    def _pick_live_color(self, which: int) -> None:
        cur = self.live_c1 if which == 1 else (self.live_c2 if which == 2 else self.live_rcolor)
        c = QColorDialog.getColor(QColor(cur), self, "Pick Live Color")
        if c.isValid():
            hx = c.name().upper()
            if which == 1:
                self.live_c1 = hx; self._style_color_btn(self.btn_live_c1, hx)
            elif which == 2:
                self.live_c2 = hx; self._style_color_btn(self.btn_live_c2, hx)
            else:
                self.live_rcolor = hx; self._style_color_btn(self.btn_live_rc, hx)
            self._push_live_async()

    def _pick_live_brush(self) -> None:
        c = QColorDialog.getColor(QColor(self.live_paint_brush), self, "Pick Painter Brush")
        if c.isValid():
            self.live_paint_brush = c.name().upper()
            self._style_color_btn(self.btn_live_brush, self.live_paint_brush)

    def _paint_live_single(self, kid: str) -> None:
        col = self.live_paint_brush
        self._run_bg(
            lambda: self.ctrl.paint_live_keys({"colors": {kid: col}, "switch_to_paint": True}),
            lambda st: (self.full.update({"live": st}), self.cmb_live_eff.setCurrentText("static_paint"), self._sync_keyboard_visuals()),
        )

    def _paint_live_cluster(self, keys: List[str]) -> None:
        col = self.live_paint_brush
        cmap = {k: col for k in keys}
        self._run_bg(
            lambda: self.ctrl.paint_live_keys({"colors": cmap, "switch_to_paint": True}),
            lambda st: (self.full.update({"live": st}), self.cmb_live_eff.setCurrentText("static_paint"), self._sync_keyboard_visuals()),
        )

    def _clear_live_paint(self) -> None:
        self._run_bg(lambda: self.ctrl.update_live_config({"per_key": {}}), lambda st: (self.full.update({"live": st}), self._sync_keyboard_visuals()))

    def _push_live_async(self) -> None:
        patch = {
            "enabled": self.rb_src_live.isChecked(),
            "effect": self.cmb_live_eff.currentText(),
            "reactive_mode": self.cmb_live_react.currentText(),
            "speed": round(self.sl_live_speed.value() / 100.0, 2),
            "brightness": round(self.sl_live_bright.value() / 100.0, 2),
            "reactive_duration": round(self.sl_live_rdur.value() / 100.0, 2),
            "fps": self.sl_live_fps.value(),
            "color1": self.live_c1,
            "color2": self.live_c2,
            "reactive_rainbow": self.chk_react_rainbow.isChecked(),
            "reactive_color": self.live_rcolor,
            "shortcut_highlighting": self.chk_sc_en.isChecked(),
            "shortcut_dim_bg": round(self.sl_sc_dim.value() / 100.0, 2),
        }
        self._run_bg(
            lambda: self.ctrl.update_live_config(patch),
            lambda st: (self.full.update({"live": st}), self.statusBar().showMessage("Live settings updated!", 2000)),
        )

    # ------------------------------------------------------------------ Keys, Fn & Layer-2

    def _refresh_remap_views(self) -> None:
        hw = self.full.get("hardware") or {}
        fn_slots = hw.get("fn_slots") or {"used": 31, "total": 48, "free": 17}
        self.lbl_fn_cap.setText(f"Fn: {fn_slots.get('used', 0)}/{fn_slots.get('total', 48)} ({fn_slots.get('free', 0)} free)")

        self.tbl_remap.setRowCount(0)
        keys = hw.get("keys") or []
        is_fn = self.rb_layer_fn.isChecked()
        is_l2 = self.rb_layer_l2.isChecked()

        rows: List[tuple] = []
        if is_l2:
            for m in self.full.get("macros") or []:
                if "layer2" in (m.get("trigger_modifiers") or []):
                    rows.append((m.get("trigger_key", ""), f"Layer-2 + {m.get('trigger_key', '').upper()}", m.get("name", ""), m.get("play_mode", "once")))
        elif is_fn:
            for k in keys:
                fn_obj = k.get("fn")
                if fn_obj and fn_obj.get("code", 0) != 0:
                    rows.append((k["id"], f"Fn + {k['label']}", fn_obj["label"], f"Slot #{k.get('indirection_slot')}"))
        else:
            for k in keys:
                if k["normal"]["code"] != k["default_code"]:
                    rows.append((k["id"], k["label"], k["normal"]["label"], "Normal"))

        for r_idx, (kid, col0, col1, col2) in enumerate(rows):
            self.tbl_remap.insertRow(r_idx)
            it0 = QTableWidgetItem(col0)
            it0.setData(Qt.ItemDataRole.UserRole, kid)
            self.tbl_remap.setItem(r_idx, 0, it0)
            self.tbl_remap.setItem(r_idx, 1, QTableWidgetItem(col1))
            self.tbl_remap.setItem(r_idx, 2, QTableWidgetItem(col2))

        self._update_selected_key_box()
        self._sync_keyboard_visuals()

    def _on_remap_table_select(self) -> None:
        items = self.tbl_remap.selectedItems()
        if items:
            kid = items[0].data(Qt.ItemDataRole.UserRole)
            if kid:
                self.selected_key_id = kid
                self._update_selected_key_box()
                self._sync_keyboard_visuals()

    def _update_selected_key_box(self) -> None:
        is_fn = self.rb_layer_fn.isChecked()
        is_l2 = self.rb_layer_l2.isChecked()
        keys = (self.full.get("hardware") or {}).get("keys") or []
        hk = next((k for k in keys if k["id"] == self.selected_key_id), None)

        self.l2_setup_grp.setVisible(is_l2)
        self.fn_macro_grp.setVisible(is_fn and (not hk or hk["id"] != "fn"))

        if not hk:
            self.lbl_sel_title.setText("Click any key on the keyboard map above")
            self.lbl_sel_sub.setText(
                "Hardware Fn layer supports 48 slots total. For unlimited keys (all 108!), use Unlimited Layer-2."
            )
            self.btn_fn_free.setEnabled(False)
            return

        if is_l2:
            self.lbl_sel_title.setText(f"Unlimited Layer-2 + {hk['label']}")
            self.lbl_sel_sub.setText(
                "Pick any Quick Action or enter a combo (e.g. Ctrl+A) below and click Save Binding — "
                "creates an enabled Layer-2 macro triggered while holding your Layer-2 key (uses 0 hardware Fn slots!)."
            )
            self.btn_fn_free.setEnabled(False)
        elif is_fn:
            self.lbl_sel_title.setText(f"Holding Fn + {hk['label']}")
            if hk["id"] == "fn":
                self.lbl_sel_sub.setText("The Fn key itself switches hardware layers and cannot hold an Fn action.")
                self.btn_fn_free.setEnabled(False)
            elif hk.get("fn") and hk["fn"]["code"] != 0:
                self.lbl_sel_sub.setText(f"Current Fn action: {hk['fn']['label']} (Hardware Fn Slot #{hk.get('indirection_slot')})")
                self.btn_fn_free.setEnabled(True)
            else:
                self.lbl_sel_sub.setText("Free! Assigning an action auto-allocates 1 of your 48 hardware Fn slots.")
                self.btn_fn_free.setEnabled(hk.get("indirection_slot") is not None)
        else:
            self.lbl_sel_title.setText(f"Key: {hk['label']}")
            self.lbl_sel_sub.setText(f"Normal press output: {hk['normal']['label']}")
            self.btn_fn_free.setEnabled(False)

    def _capture_remap_binding(self) -> None:
        dlg = KeyCaptureDialog(self, "Capture Replacement Key or Shortcut")
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.captured:
            self.ed_remap_custom.setText(dlg.captured)

    def _apply_quick_bind(self, spec: str) -> None:
        if not self.selected_key_id:
            QMessageBox.information(self, "Select a Key", "Click a key on the keyboard diagram first.")
            return
        self.ed_remap_custom.setText(spec)
        self._save_remap_async()

    def _save_remap_async(self) -> None:
        if not self.selected_key_id:
            QMessageBox.information(self, "Select a Key", "Click a key on the keyboard diagram first.")
            return
        spec = self.ed_remap_custom.text().strip() or self._preset_label_to_spec.get(self.cmb_remap_preset.currentText(), "")
        if not spec:
            return
        kid = self.selected_key_id

        if self.rb_layer_l2.isChecked():
            # Store as Unlimited Software Layer-2 macro cleanly
            step = {"type": "key_tap", "key": spec}
            m = self.ctrl.macro_engine.upsert_macro({
                "id": f"l2_{kid}",
                "name": f"L2+{kid.upper()}: {spec}",
                "enabled": True,
                "trigger_key": kid,
                "trigger_modifiers": ["layer2"],
                "play_mode": "once",
                "suppress_trigger": True,
                "steps": [step],
            })
            self.full["macros"] = self.ctrl.macro_engine.list_macros()
            self._refresh_remap_views()
            self._refresh_macros_list()
            self.statusBar().showMessage(f"Saved Layer-2: {m.name}", 2500)
            return

        layer = "fn" if self.rb_layer_fn.isChecked() else "normal"
        self._run_bg(
            lambda: self.ctrl.apply_hw_keymap({"layer": layer, "bindings": {kid: spec}}),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self.statusBar().showMessage(f"Saved {layer}: {kid} -> {spec}", 2500)),
        )

    def _clear_fn_slot_async(self) -> None:
        if not self.selected_key_id:
            return
        kid = self.selected_key_id
        self._run_bg(
            lambda: self.ctrl.clear_fn_slot(kid),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self.statusBar().showMessage(f"Freed Fn slot on {kid}", 2500)),
        )

    def _reset_key_default_async(self) -> None:
        if not self.selected_key_id:
            return
        if self.rb_layer_l2.isChecked():
            self.ctrl.macro_engine.delete_macro(f"l2_{self.selected_key_id}")
            self.full["macros"] = self.ctrl.macro_engine.list_macros()
            self._refresh_remap_views()
            self._refresh_macros_list()
            return
        hk = next((k for k in ((self.full.get("hardware") or {}).get("keys") or []) if k["id"] == self.selected_key_id), None)
        if hk:
            self._run_bg(
                lambda: self.ctrl.apply_hw_keymap({"layer": "normal", "bindings": {hk["id"]: hk["default_code"]}}),
                lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self.statusBar().showMessage(f"Reset {hk['label']}", 2500)),
            )

    def _create_fn_macro_async(self) -> None:
        if not self.selected_key_id:
            QMessageBox.information(self, "Select a Key", "Click a key on the keyboard diagram first.")
            return
        kid = self.selected_key_id

        def on_done(out: Dict[str, Any]) -> None:
            self.full["hardware"] = out["hardware"]
            self.full["macros"] = out["macros"]
            self._refresh_remap_views()
            self._refresh_macros_list()
            if out.get("macro"):
                self._load_macro_into_editor(out["macro"])
                self.tabs.setCurrentIndex(2)
            self.statusBar().showMessage(f"Linked Fn+{kid.upper()} -> {out['binding']['trigger_key'].upper()} macro!", 3500)

        self._run_bg(lambda: self.ctrl.bind_fn_macro({"key_id": kid, "create_macro": True}), on_done)

    def _bind_layer2_key_async(self, kid: str) -> None:
        self._run_bg(
            lambda: self.ctrl.bind_layer2_key(kid),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self.statusBar().showMessage(f"Layer-2 hold key set to {kid.upper()} (F24)", 3000)),
        )

    def _set_m_keys_async(self, action: str) -> None:
        self._run_bg(
            lambda: self.ctrl.apply_m_keys_action(action),
            lambda h: (self.full.update({"hardware": h}), self._refresh_remap_views(), self.statusBar().showMessage("Updated M1–M4 hardware keys!", 2500)),
        )

    # ------------------------------------------------------------------ Macros Handlers

    def _refresh_macros_list(self) -> None:
        self.tbl_macros.setRowCount(0)
        macros = self.full.get("macros") or []
        for r, m in enumerate(macros):
            self.tbl_macros.insertRow(r)
            it = QTableWidgetItem(m["name"])
            it.setData(Qt.ItemDataRole.UserRole, m["id"])
            mods = m.get("trigger_modifiers") or []
            trig_txt = "+".join([x.upper() for x in mods] + [(m.get("trigger_key") or "").upper()])
            self.tbl_macros.setItem(r, 0, it)
            self.tbl_macros.setItem(r, 1, QTableWidgetItem(trig_txt))
            self.tbl_macros.setItem(r, 2, QTableWidgetItem("Yes" if m.get("enabled") else "No"))
        if self.draft_macro is None and macros:
            self._load_macro_into_editor(macros[0])

    def _on_macro_select(self) -> None:
        items = self.tbl_macros.selectedItems()
        if not items:
            return
        mid = items[0].data(Qt.ItemDataRole.UserRole)
        m = next((x for x in (self.full.get("macros") or []) if x["id"] == mid), None)
        if m:
            self._load_macro_into_editor(m)

    def _load_macro_into_editor(self, m: Dict[str, Any]) -> None:
        self.selected_macro_id = m["id"]
        self.draft_macro = json.loads(json.dumps(m))
        self.ed_m_name.setText(m.get("name", ""))
        self.ed_m_trig.setText(m.get("trigger_key", ""))
        self.cmb_m_mode.setCurrentText(m.get("play_mode", "once"))
        self.sp_m_loops.setValue(int(m.get("loop_count", 1)))
        self.ed_m_app.setText(m.get("app_filter", ""))
        self.chk_m_en.setChecked(bool(m.get("enabled", True)))
        self.chk_m_sup.setChecked(bool(m.get("suppress_trigger", True)))
        mods = set(m.get("trigger_modifiers") or [])
        for k, chk in self.mod_chks.items():
            chk.setChecked(k in mods)
        self._refresh_steps_table()

    def _refresh_steps_table(self) -> None:
        self.tbl_steps.setRowCount(0)
        for idx, s in enumerate((self.draft_macro or {}).get("steps") or []):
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
            self.tbl_steps.insertRow(idx)
            self.tbl_steps.setItem(idx, 0, QTableWidgetItem(str(idx + 1)))
            self.tbl_steps.setItem(idx, 1, QTableWidgetItem(st))
            self.tbl_steps.setItem(idx, 2, QTableWidgetItem(detail))

    def _new_macro_template(self, tpl: str) -> None:
        tpls = {
            "blank": ("New Macro", "once", [{"type": "key_tap", "key": "Ctrl+C"}]),
            "text": ("Quick Text Snippet", "once", [{"type": "text", "text": "Hello from K668!"}, {"type": "key_tap", "key": "enter"}]),
            "combo": ("Quick Hotkey", "once", [{"type": "key_tap", "key": "Ctrl+Shift+T"}]),
            "clicker": ("Rapid Left Clicker", "while_held", [{"type": "mouse_click", "button": "left"}, {"type": "delay", "ms": 40}]),
            "url": ("Launch Website / App", "once", [{"type": "command", "command": "https://github.com"}]),
        }
        name, mode, steps = tpls.get(tpl, tpls["blank"])
        self._load_macro_into_editor({
            "id": f"m_{int(time.time() * 1000) % 10_000_000}",
            "name": name, "enabled": True, "trigger_key": "f13", "trigger_modifiers": [],
            "app_filter": "", "play_mode": mode, "loop_count": 1, "suppress_trigger": True, "steps": steps,
        })

    def _capture_macro_trigger(self) -> None:
        dlg = KeyCaptureDialog(self, "Press Macro Trigger Key / Chord")
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.captured:
            parts = dlg.captured.split("+")
            self.ed_m_trig.setText(parts[-1].lower())
            mset = {p.lower() for p in parts[:-1]}
            for m, chk in self.mod_chks.items():
                chk.setChecked(m in mset)

    def _add_step_dialog(self, stype: str) -> None:
        if self.draft_macro is None:
            self._new_macro_template("blank")
        if stype in ("key_tap", "key_down", "key_up"):
            dlg = KeyCaptureDialog(self, f"Press Key for {stype}")
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.captured:
                val = dlg.captured
            else:
                val, ok = QInputDialog.getText(self, "Key / Combo", "Key or combo (e.g. Ctrl+A, enter):")
                if not ok or not val:
                    return
            self.draft_macro["steps"].append({"type": stype, "key": val})
        elif stype == "delay":
            ms, ok = QInputDialog.getInt(self, "Wait Delay", "Milliseconds:", 50, 0, 60000)
            if not ok:
                return
            self.draft_macro["steps"].append({"type": "delay", "ms": ms})
        elif stype == "text":
            txt, ok = QInputDialog.getText(self, "Type Text", "Text to type:")
            if not ok:
                return
            self.draft_macro["steps"].append({"type": "text", "text": txt})
        elif stype == "command":
            cmd, ok = QInputDialog.getText(self, "Launch App / URL", "URL or executable path:")
            if not ok or not cmd:
                return
            self.draft_macro["steps"].append({"type": "command", "command": cmd})
        elif stype == "mouse_click":
            btn, ok = QInputDialog.getItem(self, "Mouse Click", "Button:", ["left", "right", "middle"], 0, False)
            if not ok:
                return
            self.draft_macro["steps"].append({"type": "mouse_click", "button": btn})
        self._refresh_steps_table()

    def _move_step(self, delta: int) -> None:
        if not self.draft_macro:
            return
        row = self.tbl_steps.currentRow()
        steps = self.draft_macro["steps"]
        nr = row + delta
        if row >= 0 and 0 <= nr < len(steps):
            steps[row], steps[nr] = steps[nr], steps[row]
            self._refresh_steps_table()
            self.tbl_steps.selectRow(nr)

    def _delete_step(self) -> None:
        if not self.draft_macro:
            return
        row = self.tbl_steps.currentRow()
        if 0 <= row < len(self.draft_macro["steps"]):
            del self.draft_macro["steps"][row]
            self._refresh_steps_table()

    def _save_macro_async(self) -> None:
        if self.draft_macro is None:
            return
        m = self.ctrl.macro_engine.upsert_macro({
            "id": self.draft_macro.get("id", ""),
            "name": self.ed_m_name.text(),
            "trigger_key": self.ed_m_trig.text().strip().lower(),
            "trigger_modifiers": [m for m, chk in self.mod_chks.items() if chk.isChecked()],
            "app_filter": self.ed_m_app.text(),
            "play_mode": self.cmb_m_mode.currentText(),
            "loop_count": self.sp_m_loops.value(),
            "enabled": self.chk_m_en.isChecked(),
            "suppress_trigger": self.chk_m_sup.isChecked(),
            "steps": self.draft_macro.get("steps", []),
        })
        self.full["macros"] = self.ctrl.macro_engine.list_macros()
        self._load_macro_into_editor(m.to_dict())
        self._refresh_macros_list()
        self._refresh_remap_views()
        self.statusBar().showMessage(f"Saved macro '{m.name}'!", 2500)

    def _delete_macro_async(self) -> None:
        if self.selected_macro_id:
            self.ctrl.macro_engine.delete_macro(self.selected_macro_id)
            self.full["macros"] = self.ctrl.macro_engine.list_macros()
            self.selected_macro_id = None
            self.draft_macro = None
            self._refresh_macros_list()
            self._refresh_steps_table()
            self._refresh_remap_views()

    def _run_macro_now(self) -> None:
        if self.selected_macro_id:
            self.ctrl.macro_engine.run_macro(self.selected_macro_id)
            self.statusBar().showMessage("Executed macro!", 2000)

    def _panic_stop(self) -> None:
        self.ctrl.macro_engine.stop_all()
        self.statusBar().showMessage("Stopped all active macros.", 2500)

    def _start_recording(self) -> None:
        self.ctrl.macro_engine.start_recording(include_mouse=self.chk_rec_mouse.isChecked(), stop_key="esc")
        self.btn_rec_start.setEnabled(False)
        self.btn_rec_stop.setEnabled(True)
        self.lbl_rec_status.setText("Recording... press Esc to stop.")

    def _stop_recording(self) -> None:
        steps = self.ctrl.macro_engine.stop_recording()
        self._was_recording = False
        self.btn_rec_start.setEnabled(True)
        self.btn_rec_stop.setEnabled(False)
        if self.draft_macro is None:
            self._new_macro_template("blank")
        self.draft_macro["steps"].extend(steps)
        self._refresh_steps_table()
        self.lbl_rec_status.setText(f"Added {len(steps)} steps.")

    # ------------------------------------------------------------------ Shortcut Glow

    def _refresh_rules_table(self) -> None:
        self.tbl_rules.setRowCount(0)
        rules = ((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []
        for idx, r in enumerate(rules):
            self.tbl_rules.insertRow(idx)
            self.tbl_rules.setItem(idx, 0, QTableWidgetItem(r.get("name", "")))
            self.tbl_rules.setItem(idx, 1, QTableWidgetItem(",".join(r.get("modifiers") or [])))
            self.tbl_rules.setItem(idx, 2, QTableWidgetItem(r.get("app_pattern", "")))
            self.tbl_rules.setItem(idx, 3, QTableWidgetItem("Yes" if r.get("enabled", True) else "No"))

    def _on_rule_select(self) -> None:
        row = self.tbl_rules.currentRow()
        rules = ((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []
        if 0 <= row < len(rules):
            self.selected_rule_idx = row
            r = rules[row]
            self.chk_r_en.setChecked(bool(r.get("enabled", True)))
            self.ed_r_name.setText(r.get("name", ""))
            self.ed_r_app.setText(r.get("app_pattern", ""))
            self.ed_r_mods.setText(",".join(r.get("modifiers") or []))
            self.ed_r_keys.setText(",".join(r.get("keys") or []))
            self.rule_color = r.get("color", "#00E5FF")
            self._style_color_btn(self.btn_r_col, self.rule_color)

    def _pick_rule_color(self) -> None:
        c = QColorDialog.getColor(QColor(self.rule_color), self, "Pick Glow Color")
        if c.isValid():
            self.rule_color = c.name().upper()
            self._style_color_btn(self.btn_r_col, self.rule_color)

    def _save_rule(self) -> None:
        rules = list(((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or [])
        item = {
            "id": f"rule_{self.selected_rule_idx if self.selected_rule_idx is not None else len(rules)}",
            "enabled": self.chk_r_en.isChecked(),
            "name": self.ed_r_name.text().strip() or "Rule",
            "app_pattern": self.ed_r_app.text().strip(),
            "modifiers": [s.strip().lower() for s in self.ed_r_mods.text().split(",") if s.strip()],
            "keys": [s.strip().lower() for s in self.ed_r_keys.text().split(",") if s.strip()],
            "color": self.rule_color,
        }
        if self.selected_rule_idx is not None and self.selected_rule_idx < len(rules):
            rules[self.selected_rule_idx] = item
        else:
            rules.append(item)
        self._run_bg(
            lambda: self.ctrl.update_live_config({"shortcut_rules": rules}),
            lambda st: (self.full.update({"live": st}), self._refresh_rules_table(), self.statusBar().showMessage("Rule saved!", 2000)),
        )

    def _new_rule(self) -> None:
        self.selected_rule_idx = None
        self.chk_r_en.setChecked(True)
        self.ed_r_name.setText("New Shortcut Glow Rule")
        self.ed_r_app.clear()
        self.ed_r_mods.setText("ctrl")
        self.ed_r_keys.setText("c,v,x,z")

    def _delete_rule(self) -> None:
        if self.selected_rule_idx is None:
            return
        rules = [r for i, r in enumerate(((self.full.get("live") or {}).get("config") or {}).get("shortcut_rules") or []) if i != self.selected_rule_idx]
        self.selected_rule_idx = None
        self._run_bg(
            lambda: self.ctrl.update_live_config({"shortcut_rules": rules}),
            lambda st: (self.full.update({"live": st}), self._refresh_rules_table()),
        )

    # ------------------------------------------------------------------ Profiles & Backups

    def _refresh_profiles_and_backups(self) -> None:
        self.tbl_profiles.setRowCount(0)
        for r, p in enumerate(self.full.get("profiles") or []):
            self.tbl_profiles.insertRow(r)
            self.tbl_profiles.setItem(r, 0, QTableWidgetItem(p["name"]))
            self.tbl_profiles.setItem(r, 1, QTableWidgetItem(p.get("created_utc", "")))

        self.tbl_backups.setRowCount(0)
        for r, b in enumerate(self.full.get("backups") or []):
            self.tbl_backups.insertRow(r)
            it = QTableWidgetItem(b.get("tag", "backup"))
            it.setData(Qt.ItemDataRole.UserRole, b["path"])
            self.tbl_backups.setItem(r, 0, it)
            self.tbl_backups.setItem(r, 1, QTableWidgetItem(b.get("created_utc", "")))
            self.tbl_backups.setItem(r, 2, QTableWidgetItem(b.get("name", "")))

        auto = self.full.get("autostart") or {}
        if hasattr(self, "chk_autostart"):
            enabled = bool(auto.get("enabled", False))
            self.chk_autostart.blockSignals(True)
            self.chk_autostart.setChecked(enabled)
            self.chk_autostart.setEnabled(bool(auto.get("supported", True)))
            self.chk_autostart.blockSignals(False)
            if self.act_tray_autostart is not None:
                self.act_tray_autostart.blockSignals(True)
                self.act_tray_autostart.setChecked(enabled)
                self.act_tray_autostart.blockSignals(False)
            loc = auto.get("location") or "—"
            cmd = auto.get("command") or "(not registered)"
            self.lbl_autostart_info.setText(f"Startup entry: {loc}  |  Command: {cmd}")

        hw = self.full.get("hardware") or {}
        diag = {
            "platform": sys.platform,
            "device": hw.get("device"),
            "password_hex": hw.get("password_hex"),
            "lighting_active": (hw.get("lighting") or {}).get("active_name"),
            "fn_slots": hw.get("fn_slots"),
            "direct_stats": hw.get("direct_stats"),
            "hooks_running": self.full.get("hooks_running"),
            "autostart": auto,
        }
        self.txt_diag.setPlainText(json.dumps(diag, indent=2))

    def _on_autostart_toggled(self, checked: bool) -> None:
        def apply():
            return self.ctrl.set_autostart(bool(checked), minimized=True)

        def on_done(auto: Dict[str, Any]) -> None:
            self.full["autostart"] = auto
            self._refresh_profiles_and_backups()
            msg = "Enabled boot auto-start (minimized to tray)." if auto.get("enabled") else "Disabled boot auto-start."
            self.statusBar().showMessage(msg, 3000)

        self._run_bg(apply, on_done)

    def _save_profile_async(self) -> None:
        name = self.ed_prof_name.text().strip()
        if not name:
            return
        self._run_bg(
            lambda: self.ctrl.save_profile(name),
            lambda profs: (self.full.update({"profiles": profs}), self.ed_prof_name.clear(), self._refresh_profiles_and_backups(), self.statusBar().showMessage(f"Saved profile '{name}'", 2500)),
        )

    def _apply_profile_async(self) -> None:
        row = self.tbl_profiles.currentRow()
        if row >= 0:
            name = self.tbl_profiles.item(row, 0).text()
            self._run_bg(lambda: self.ctrl.apply_profile(name), self._on_state_loaded)

    def _delete_profile_async(self) -> None:
        row = self.tbl_profiles.currentRow()
        if row >= 0:
            name = self.tbl_profiles.item(row, 0).text()
            self._run_bg(lambda: self.ctrl.delete_profile(name), lambda profs: (self.full.update({"profiles": profs}), self._refresh_profiles_and_backups()))

    def _create_backup_async(self) -> None:
        self._run_bg(
            lambda: (self.ctrl.device.create_backup("manual"), self.ctrl.device.list_backups())[1],
            lambda baks: (self.full.update({"backups": baks}), self._refresh_profiles_and_backups(), self.statusBar().showMessage("Backup snapshot saved!", 2500)),
        )

    def _restore_backup_async(self) -> None:
        row = self.tbl_backups.currentRow()
        if row < 0:
            return
        path = self.tbl_backups.item(row, 0).data(Qt.ItemDataRole.UserRole)
        ans = QMessageBox.question(self, "Restore Backup", "Restore keyboard RGB and keymap flash from this backup?")
        if ans == QMessageBox.StandardButton.Yes:
            self._run_bg(lambda: (self.ctrl.device.restore_backup(path), self.ctrl._refresh_hw_state())[1], lambda _h: self._refresh_state_async())

    # ------------------------------------------------------------------ Tray & Lifecycle

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(build_app_icon(), self)
        self.tray.setToolTip("Redragon K668 Studio")
        menu = QMenu()
        a_open = QAction("Open K668 Studio", self)
        a_open.triggered.connect(self._restore_from_tray)
        a_live = QAction("Toggle Live RGB Stream", self)
        a_live.triggered.connect(lambda: self._run_bg(lambda: self.ctrl.update_live_config({"enabled": not self.ctrl.live_engine.state.enabled}), lambda _s: self._refresh_state_async()))
        self.act_tray_autostart = QAction("Start Minimized on Boot", self)
        self.act_tray_autostart.setCheckable(True)
        self.act_tray_autostart.triggered.connect(self._on_autostart_toggled)
        a_stop = QAction("Stop All Macros", self)
        a_stop.triggered.connect(self._panic_stop)
        a_exit = QAction("Exit Driver", self)
        a_exit.triggered.connect(self.force_quit)
        menu.addAction(a_open)
        menu.setDefaultAction(a_open)
        menu.addAction(a_live)
        menu.addAction(self.act_tray_autostart)
        menu.addAction(a_stop)
        menu.addSeparator()
        menu.addAction(a_exit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._restore_from_tray()
            if reason in (QSystemTrayIcon.ActivationReason.DoubleClick, QSystemTrayIcon.ActivationReason.Trigger)
            else None
        )
        self.tray.show()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def force_quit(self) -> None:
        self._quitting = True
        if self.tray:
            self.tray.hide()
        self.close()
        QApplication.quit()

    def closeEvent(self, event) -> None:
        if self.tray and not self._quitting:
            self.hide()
            self.tray.showMessage("Redragon K668 Studio", "Still running in system tray for macros & live RGB.", QSystemTrayIcon.MessageIcon.Information, 2000)
            event.ignore()
            return
        super().closeEvent(event)


def launch_qt_gui(
    *,
    mock: bool = False,
    enable_hooks: bool = True,
    with_tray: bool = True,
    minimized: bool = False,
) -> None:
    """Launch the self-contained PyQt6 Desktop Studio."""
    effective_tray = bool(with_tray or minimized)
    ctrl = K668Controller(mock=mock, enable_hooks=enable_hooks)
    ctrl.start()
    app = QApplication.instance() or QApplication(sys.argv)
    apply_dark_fusion_palette(app)
    app.setWindowIcon(build_app_icon())
    app.setQuitOnLastWindowClosed(not effective_tray)
    win = K668MainWindow(ctrl, with_tray=effective_tray, minimized=minimized)
    if minimized:
        if win.tray is not None:
            win.hide()
        else:
            win.showMinimized()
    else:
        win.show()
    try:
        app.exec()
    finally:
        ctrl.stop()
