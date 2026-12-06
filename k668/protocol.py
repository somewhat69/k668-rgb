"""
Redragon K668 (Sinowealth BYK916 / SH68F90A) HID protocol definitions and codec.

Hardware protocol verified against live K668 (VID=0x258A, PID=0x0049) and cross-checked
against open-source Linux drivers (dragonize, Sinodragon, fizz-rgb, OpenRGB Sinowealth):

Dual Matrix Layout (CRITICAL):
- Matrix grid has 21 columns x 6 rows = 126 slots.
- Key Matrix (0x84/0x04 @ 0xD4) AND Live Direct Stream (0x08, 382B) use COLUMN-MAJOR:
    matrix_idx = col * 6 + row
- Saved Per-Key Custom Lighting Flash (0x89/0x09 @ 0xBC / 0xC0) uses PLANAR BGR
  in ROW-MAJOR order:
    led_idx = row * 21 + col
    planes at payload[offset + 0..126] (B), [+126..252] (G), [+252..378] (R)
- Tail bytes 756..1024 of 0xBC and 0xC0 (especially 0xC0[866..1024]) are preserved
  via read-modify-write so firmware state is never clobbered.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
import threading

# USB / HID Identifiers (Redragon K668 Trundle, Sinowealth)
VID = 0x258A
PID = 0x0049
USAGE_PAGE = 0xFF00
USAGE = 0x0001

# Feature Report IDs and byte lengths (including leading Report ID byte)
REPORT_CMD = 0x05
REPORT_DATA = 0x06
REPORT_DIRECT = 0x08

CMD_REPORT_LEN = 6        # COL05: [0x05, cmd, addr, 0, 0, 0]
DATA_REPORT_LEN = 1032    # COL06: [0x06, cmd, addr, 0, len, 0, 0, 0] + 1024B payload
DATA_HEADER_LEN = 8
DATA_PAYLOAD_LEN = 1024
DIRECT_REPORT_LEN = 382   # COL08: [0x08, 0x0A, 0x7A, 0x01] + 126 * 3 RGB bytes
DIRECT_HEADER = bytes((0x08, 0x0A, 0x7A, 0x01))

# Feature Read/Write Opcodes (COL05 read command -> COL06 readback, or COL06 write)
CMD_PASSWORD_READ = 0x81
CMD_GENERAL_WRITE = 0x03
CMD_GENERAL_READ = 0x83
CMD_KEYMAP_WRITE = 0x04
CMD_KEYMAP_READ = 0x84
CMD_PALETTE_WRITE = 0x08
CMD_PALETTE_READ = 0x88
CMD_CUSTOM_LED_WRITE = 0x09
CMD_CUSTOM_LED_READ = 0x89

ADDR_GENERAL = 0xB6
ADDR_PALETTE = 0xB8
ADDR_CUSTOM_LED_12 = 0xBC
ADDR_CUSTOM_LED_34 = 0xC0
ADDR_KEYMAP = 0xD4

# Matrix dimensions
MATRIX_COLS = 21
MATRIX_ROWS = 6
MATRIX_SLOTS = MATRIX_COLS * MATRIX_ROWS  # 126
MATRIX_ENTRIES = 256                      # 1024 bytes / 4-byte LE u32

# Type-2 Indirection Layer layout in 0xD4
INDIRECTION_SLOT_COUNT = 48
NORMAL_LAYER_BASE = 132   # u32[132 .. 180)
FN_LAYER_BASE = 180       # u32[180 .. 228)

# General Block payload layout (after stripping 8-byte COL06 header)
GENERAL_MAGIC = b"\x5A\xA5"
GENERAL_MAGIC_OFFSET = 6
GENERAL_ACTIVE_LEN = 0xFE  # 254 bytes
GENERAL_CUSTOM_FLAG_OFFSET = 12
GENERAL_MODE_OFFSET = 13
GENERAL_CUSTOM_PRESET_OFFSET = 14
GENERAL_PAIRS_OFFSET = 30
COLORS_PER_MODE = 7
RANDOM_COLOR_VALUE = 7
MAX_SPEED = 4
MAX_BRIGHTNESS = 4

# Custom flash LED block geometry (CM1/CM2 at 0xBC, CM3/CM4 at 0xC0)
CUSTOM_PRESET_STRIDE = 378  # 3 planes * 126 keys

# Standard 7-color Sinowealth palette matching live K668 0xB8 table
DEFAULT_PALETTE: Tuple[int, ...] = (
    0xFF0000,  # 0: Red
    0x00FF00,  # 1: Green
    0x0000FF,  # 2: Blue
    0xFFFF00,  # 3: Yellow
    0xFF00FF,  # 4: Magenta
    0x00FFFF,  # 5: Cyan
    0xFFFFFF,  # 6: White
)

PHOTO_W = 650
PHOTO_H = 192


@dataclass(frozen=True)
class LedMode:
    """Firmware RGB lighting mode descriptor for Redragon K668 (KB95 / 258A:0049)."""

    hw: int
    name: str
    slug: str
    has_speed: bool
    has_brightness: bool
    has_color: bool
    has_random: bool
    pair_index: int  # index into general mode-pairs table at payload[30 + 2 * pair_index]


# Exact 22 firmware modes verified for K668 (258A:0049, KB95)
LED_MODES: Tuple[LedMode, ...] = (
    LedMode(1, "Static", "static", False, True, True, True, 0),
    LedMode(2, "Respire", "respire", True, True, True, True, 1),
    LedMode(3, "Neon", "neon", True, True, False, False, 2),
    LedMode(4, "Reaction - Escape Beam", "escape_beam", True, True, True, True, 3),
    LedMode(5, "Rain Drops", "rain_drops", True, True, True, True, 4),
    LedMode(6, "Rainbow Circle", "rainbow_circle", True, True, True, True, 5),
    LedMode(7, "Reaction - Shockwave", "shockwave", True, True, True, True, 6),
    LedMode(8, "Stars Twinkle", "stars_twinkle", True, True, True, True, 7),
    LedMode(9, "Reaction - Key Off", "key_off", True, True, True, True, 8),
    LedMode(10, "Snake", "snake", True, True, True, True, 9),
    LedMode(11, "Prismo", "prismo", True, True, True, True, 10),
    LedMode(12, "Reaction - Key On", "key_on", True, True, True, True, 11),
    LedMode(13, "Sine Wave", "sine_wave", True, True, True, True, 12),
    LedMode(14, "Scanning", "scanning", True, True, True, True, 13),
    LedMode(15, "Radar", "radar", True, True, False, False, 14),
    LedMode(16, "Soaring Rainbow", "soaring_rainbow", True, True, False, False, 15),
    LedMode(17, "Blooming Flower", "blooming_flower", True, True, False, False, 16),
    LedMode(18, "Swirling Storm", "swirling_storm", True, True, True, True, 17),
    LedMode(19, "Crusher", "crusher", True, True, True, True, 18),
    LedMode(20, "Perfect", "perfect", True, True, True, True, 19),
    LedMode(21, "Custom (Per-Key)", "custom", False, False, False, False, 20),
    LedMode(0, "OFF", "off", False, False, False, False, 21),
)

LED_MODES_BY_HW: Dict[int, LedMode] = {m.hw: m for m in LED_MODES}
LED_MODES_BY_SLUG: Dict[str, LedMode] = {m.slug: m for m in LED_MODES}


def resolve_led_mode(spec: object) -> LedMode:
    """Resolve an LedMode by hw id, slug, or case-insensitive name."""
    if isinstance(spec, LedMode):
        return spec
    if isinstance(spec, int) or (isinstance(spec, str) and spec.strip().isdigit()):
        hw = int(spec)
        if hw in LED_MODES_BY_HW:
            return LED_MODES_BY_HW[hw]
    text = str(spec).strip().lower().replace("-", "_").replace(" ", "_")
    if text in LED_MODES_BY_SLUG:
        return LED_MODES_BY_SLUG[text]
    for mode in LED_MODES:
        if mode.name.lower() == str(spec).strip().lower():
            return mode
    raise ValueError(f"Unknown K668 LED mode: {spec!r}")


@dataclass(frozen=True)
class KeyDef:
    """Physical and logical definition for one K668 key."""

    id: str
    label: str
    x: int
    y: int
    w: int
    h: int
    row: int
    col: int
    matrix_idx: int     # col * 6 + row (used by 0xD4 keymap & 0x08 direct stream)
    led_idx: int        # row * 21 + col (used by 0xBC / 0xC0 saved flash per-key RGB)
    default_code: int   # 32-bit KFunc firmware value or factory default
    hid_usage: int      # Primary USB HID usage (0 if consumer/fn/special)
    vk: int             # Windows Virtual-Key code (0 if none)
    linux_code: int     # Linux evdev KEY_* code (0 if none)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _mk_key(
    key_id: str,
    label: str,
    x: int,
    y: int,
    w: int,
    h: int,
    matrix_idx: int,
    default_code: int,
    hid_usage: int,
    vk: int,
    linux_code: int,
) -> KeyDef:
    col = matrix_idx // MATRIX_ROWS
    row = matrix_idx % MATRIX_ROWS
    led_idx = row * MATRIX_COLS + col
    return KeyDef(
        id=key_id,
        label=label,
        x=x,
        y=y,
        w=w,
        h=h,
        row=row,
        col=col,
        matrix_idx=matrix_idx,
        led_idx=led_idx,
        default_code=default_code,
        hid_usage=hid_usage,
        vk=vk,
        linux_code=linux_code,
    )


# Full 108-key ANSI Redragon K668 physical & matrix geometry (650x192 KB96 layout + live 258A:0049 defaults)
# Note: M1..M4 top-right keys occupy matrices 102, 108, 114, 120.
K668_KEYS: Tuple[KeyDef, ...] = (
    # Row 0 (Function row + PrtSc/ScrLk/Pause + M1..M4)
    _mk_key("esc", "Esc", 15, 11, 21, 22, 0, 0x29000000, 0x29, 0x1B, 1),
    _mk_key("f1", "F1", 70, 11, 21, 22, 12, 0x3A000000, 0x3A, 0x70, 59),
    _mk_key("f2", "F2", 98, 11, 21, 22, 18, 0x3B000000, 0x3B, 0x71, 60),
    _mk_key("f3", "F3", 126, 11, 21, 22, 24, 0x3C000000, 0x3C, 0x72, 61),
    _mk_key("f4", "F4", 154, 11, 21, 22, 30, 0x3D000000, 0x3D, 0x73, 62),
    _mk_key("f5", "F5", 196, 11, 21, 22, 36, 0x3E000000, 0x3E, 0x74, 63),
    _mk_key("f6", "F6", 224, 11, 21, 22, 42, 0x3F000000, 0x3F, 0x75, 64),
    _mk_key("f7", "F7", 251, 11, 21, 22, 48, 0x40000000, 0x40, 0x76, 65),
    _mk_key("f8", "F8", 279, 11, 21, 22, 54, 0x41000000, 0x41, 0x77, 66),
    _mk_key("f9", "F9", 321, 11, 21, 22, 60, 0x42000000, 0x42, 0x78, 67),
    _mk_key("f10", "F10", 349, 11, 21, 22, 66, 0x43000000, 0x43, 0x79, 68),
    _mk_key("f11", "F11", 377, 11, 21, 22, 72, 0x44000000, 0x44, 0x7A, 87),
    _mk_key("f12", "F12", 404, 11, 21, 22, 78, 0x45000000, 0x45, 0x7B, 88),
    _mk_key("prtsc", "PrtSc", 439, 11, 21, 22, 84, 0x46000000, 0x46, 0x2C, 99),
    _mk_key("scrlk", "ScrLk", 467, 11, 21, 22, 90, 0x47000000, 0x47, 0x91, 70),
    _mk_key("pause", "Pause", 495, 11, 21, 22, 96, 0x48000000, 0x48, 0x13, 119),
    _mk_key("m1", "M1", 530, 11, 21, 22, 102, 0xE2000004, 0x00, 0xAD, 113),
    _mk_key("m2", "M2", 558, 11, 21, 22, 108, 0x92010004, 0x00, 0xB7, 140),
    _mk_key("m3", "M3", 586, 11, 21, 22, 114, 0x0F080000, 0x0F, 0x00, 0),
    _mk_key("m4", "M4", 615, 11, 21, 22, 120, 0x07080000, 0x07, 0x00, 0),

    # Row 1 (Number row + Nav top + Numpad top)
    _mk_key("grave", "`", 15, 42, 21, 22, 1, 0x35000000, 0x35, 0xC0, 41),
    _mk_key("1", "1", 43, 42, 21, 22, 7, 0x1E000000, 0x1E, 0x31, 2),
    _mk_key("2", "2", 70, 42, 21, 22, 13, 0x1F000000, 0x1F, 0x32, 3),
    _mk_key("3", "3", 99, 42, 21, 22, 19, 0x20000000, 0x20, 0x33, 4),
    _mk_key("4", "4", 126, 42, 21, 22, 25, 0x21000000, 0x21, 0x34, 5),
    _mk_key("5", "5", 154, 42, 21, 22, 31, 0x22000000, 0x22, 0x35, 6),
    _mk_key("6", "6", 182, 42, 21, 22, 37, 0x23000000, 0x23, 0x36, 7),
    _mk_key("7", "7", 210, 42, 21, 22, 43, 0x24000000, 0x24, 0x37, 8),
    _mk_key("8", "8", 238, 42, 21, 22, 49, 0x25000000, 0x25, 0x38, 9),
    _mk_key("9", "9", 265, 42, 21, 22, 55, 0x26000000, 0x26, 0x39, 10),
    _mk_key("0", "0", 293, 42, 21, 22, 61, 0x27000000, 0x27, 0x30, 11),
    _mk_key("minus", "-", 321, 42, 21, 22, 67, 0x2D000000, 0x2D, 0xBD, 12),
    _mk_key("equal", "=", 349, 42, 21, 22, 73, 0x2E000000, 0x2E, 0xBB, 13),
    _mk_key("backspace", "Bksp", 377, 42, 48, 22, 79, 0x2A000000, 0x2A, 0x08, 14),
    _mk_key("ins", "Ins", 439, 42, 21, 22, 85, 0x49000000, 0x49, 0x2D, 110),
    _mk_key("home", "Home", 467, 42, 21, 22, 91, 0x4A000000, 0x4A, 0x24, 102),
    _mk_key("pgup", "PgUp", 496, 42, 21, 22, 97, 0x4B000000, 0x4B, 0x21, 104),
    _mk_key("numlock", "Num", 530, 43, 21, 22, 103, 0x53000000, 0x53, 0x90, 69),
    _mk_key("kp_div", "Num /", 558, 43, 21, 22, 109, 0x54000000, 0x54, 0x6F, 98),
    _mk_key("kp_mul", "Num *", 586, 43, 21, 22, 115, 0x55000000, 0x55, 0x6A, 55),
    _mk_key("kp_sub", "Num -", 614, 43, 21, 22, 121, 0x56000000, 0x56, 0x6D, 74),

    # Row 2 (QWERTY + Del/End/PgDn + KP 7/8/9/+)
    _mk_key("tab", "Tab", 15, 70, 34, 22, 2, 0x2B000000, 0x2B, 0x09, 15),
    _mk_key("q", "Q", 57, 70, 21, 22, 8, 0x14000000, 0x14, 0x51, 16),
    _mk_key("w", "W", 85, 70, 21, 22, 14, 0x1A000000, 0x1A, 0x57, 17),
    _mk_key("e", "E", 112, 70, 21, 22, 20, 0x08000000, 0x08, 0x45, 18),
    _mk_key("r", "R", 140, 70, 21, 22, 26, 0x15000000, 0x15, 0x52, 19),
    _mk_key("t", "T", 167, 70, 21, 22, 32, 0x17000000, 0x17, 0x54, 20),
    _mk_key("y", "Y", 196, 70, 21, 22, 38, 0x1C000000, 0x1C, 0x59, 21),
    _mk_key("u", "U", 223, 70, 21, 22, 44, 0x18000000, 0x18, 0x55, 22),
    _mk_key("i", "I", 251, 70, 21, 22, 50, 0x0C000000, 0x0C, 0x49, 23),
    _mk_key("o", "O", 279, 70, 21, 22, 56, 0x12000000, 0x12, 0x4F, 24),
    _mk_key("p", "P", 307, 70, 21, 22, 62, 0x13000000, 0x13, 0x50, 25),
    _mk_key("lbracket", "[", 335, 70, 21, 22, 68, 0x2F000000, 0x2F, 0xDB, 26),
    _mk_key("rbracket", "]", 363, 70, 21, 22, 74, 0x30000000, 0x30, 0xDD, 27),
    _mk_key("backslash", "\\", 391, 70, 33, 22, 80, 0x31000000, 0x31, 0xDC, 43),
    _mk_key("del", "Del", 439, 70, 21, 22, 86, 0x4C000000, 0x4C, 0x2E, 111),
    _mk_key("end", "End", 467, 70, 21, 22, 92, 0x4D000000, 0x4D, 0x23, 107),
    _mk_key("pgdn", "PgDn", 495, 70, 21, 22, 98, 0x4E000000, 0x4E, 0x22, 109),
    _mk_key("kp_7", "Num 7", 530, 71, 21, 22, 104, 0x5F000000, 0x5F, 0x67, 71),
    _mk_key("kp_8", "Num 8", 558, 71, 21, 22, 110, 0x60000000, 0x60, 0x68, 72),
    _mk_key("kp_9", "Num 9", 586, 71, 21, 22, 116, 0x61000000, 0x61, 0x69, 73),
    _mk_key("kp_add", "Num +", 614, 71, 21, 49, 122, 0x57000000, 0x57, 0x6B, 78),

    # Row 3 (ASDF + Enter + KP 4/5/6)
    _mk_key("caps", "Caps", 15, 99, 41, 22, 3, 0x39000000, 0x39, 0x14, 58),
    _mk_key("a", "A", 64, 99, 21, 22, 9, 0x04000000, 0x04, 0x41, 30),
    _mk_key("s", "S", 91, 99, 21, 22, 15, 0x16000000, 0x16, 0x53, 31),
    _mk_key("d", "D", 119, 99, 21, 22, 21, 0x07000000, 0x07, 0x44, 32),
    _mk_key("f", "F", 147, 99, 21, 22, 27, 0x09000000, 0x09, 0x46, 33),
    _mk_key("g", "G", 175, 99, 21, 22, 33, 0x0A000000, 0x0A, 0x47, 34),
    _mk_key("h", "H", 203, 99, 21, 22, 39, 0x0B000000, 0x0B, 0x48, 35),
    _mk_key("j", "J", 231, 99, 21, 22, 45, 0x0D000000, 0x0D, 0x4A, 36),
    _mk_key("k", "K", 259, 99, 21, 22, 51, 0x0E000000, 0x0E, 0x4B, 37),
    _mk_key("l", "L", 286, 99, 21, 22, 57, 0x0F000000, 0x0F, 0x4C, 38),
    _mk_key("semicolon", ";", 314, 99, 21, 22, 63, 0x33000000, 0x33, 0xBA, 39),
    _mk_key("apostrophe", "'", 342, 99, 21, 22, 69, 0x34000000, 0x34, 0xDE, 40),
    _mk_key("enter", "Enter", 370, 99, 55, 22, 81, 0x28000000, 0x28, 0x0D, 28),
    _mk_key("kp_4", "Num 4", 530, 99, 21, 22, 105, 0x5C000000, 0x5C, 0x64, 75),
    _mk_key("kp_5", "Num 5", 558, 99, 21, 22, 111, 0x5D000000, 0x5D, 0x65, 76),
    _mk_key("kp_6", "Num 6", 586, 99, 21, 22, 117, 0x5E000000, 0x5E, 0x66, 77),

    # Row 4 (ZXCV + Up + KP 1/2/3/Enter)
    _mk_key("lshift", "LShift", 15, 126, 55, 22, 4, 0xE1000006, 0xE1, 0xA0, 42),
    _mk_key("z", "Z", 78, 126, 21, 22, 10, 0x1D000000, 0x1D, 0x5A, 44),
    _mk_key("x", "X", 105, 126, 21, 22, 16, 0x1B000000, 0x1B, 0x58, 45),
    _mk_key("c", "C", 133, 126, 21, 22, 22, 0x06000000, 0x06, 0x43, 46),
    _mk_key("v", "V", 160, 126, 21, 22, 28, 0x19000000, 0x19, 0x56, 47),
    _mk_key("b", "B", 188, 126, 21, 22, 34, 0x05000000, 0x05, 0x42, 48),
    _mk_key("n", "N", 217, 126, 21, 22, 40, 0x11000000, 0x11, 0x4E, 49),
    _mk_key("m", "M", 244, 126, 21, 22, 46, 0x10000000, 0x10, 0x4D, 50),
    _mk_key("comma", ",", 272, 126, 21, 22, 52, 0x36000000, 0x36, 0xBC, 51),
    _mk_key("period", ".", 300, 126, 21, 22, 58, 0x37000000, 0x37, 0xBE, 52),
    _mk_key("slash", "/", 328, 126, 21, 22, 64, 0x38000000, 0x38, 0xBF, 53),
    _mk_key("rshift", "RShift", 357, 126, 67, 22, 82, 0xE5000006, 0xE5, 0xA1, 54),
    _mk_key("up", "Up", 467, 126, 21, 22, 94, 0x52000000, 0x52, 0x26, 103),
    _mk_key("kp_1", "Num 1", 530, 126, 21, 22, 106, 0x59000000, 0x59, 0x61, 79),
    _mk_key("kp_2", "Num 2", 558, 126, 21, 22, 112, 0x5A000000, 0x5A, 0x62, 80),
    _mk_key("kp_3", "Num 3", 587, 126, 21, 22, 118, 0x5B000000, 0x5B, 0x63, 81),
    _mk_key("kp_enter", "Num Ent", 614, 126, 21, 50, 124, 0x58000000, 0x58, 0x0D, 96),

    # Row 5 (Modifiers, Space, Arrows, KP 0/.)
    _mk_key("lctrl", "LCtrl", 15, 154, 29, 22, 5, 0xE0000006, 0xE0, 0xA2, 29),
    _mk_key("lwin", "LWin", 49, 154, 29, 22, 11, 0xE3000006, 0xE3, 0x5B, 125),
    _mk_key("lalt", "LAlt", 84, 154, 29, 22, 17, 0xE2000006, 0xE2, 0xA4, 56),
    _mk_key("space", "Space", 120, 154, 166, 22, 35, 0x2C000000, 0x2C, 0x20, 57),
    _mk_key("ralt", "RAlt", 292, 154, 29, 22, 53, 0xE6000006, 0xE6, 0xA5, 100),
    _mk_key("fn", "Fn", 327, 154, 29, 22, 59, 0x00000020, 0x00, 0x00, 0),
    _mk_key("menu", "Menu", 361, 154, 29, 22, 65, 0x65000000, 0x65, 0x5D, 127),
    _mk_key("rctrl", "RCtrl", 398, 154, 29, 22, 83, 0xE4000006, 0xE4, 0xA3, 97),
    _mk_key("left", "Left", 439, 154, 21, 22, 89, 0x50000000, 0x50, 0x25, 105),
    _mk_key("down", "Down", 467, 154, 21, 22, 95, 0x51000000, 0x51, 0x28, 108),
    _mk_key("right", "Right", 495, 154, 21, 22, 101, 0x4F000000, 0x4F, 0x27, 106),
    _mk_key("kp_0", "Num 0", 530, 154, 50, 22, 107, 0x62000000, 0x62, 0x60, 82),
    _mk_key("kp_dot", "Num .", 587, 154, 21, 22, 119, 0x63000000, 0x63, 0x6E, 83),
)

KEY_BY_ID: Dict[str, KeyDef] = {k.id: k for k in K668_KEYS}
KEY_BY_MATRIX: Dict[int, KeyDef] = {k.matrix_idx: k for k in K668_KEYS}
KEY_BY_LED: Dict[int, KeyDef] = {k.led_idx: k for k in K668_KEYS}
KEY_BY_HID: Dict[int, KeyDef] = {}
KEY_BY_VK: Dict[int, KeyDef] = {}
KEY_BY_LINUX: Dict[int, KeyDef] = {}

for _k in K668_KEYS:
    if _k.hid_usage and _k.hid_usage not in KEY_BY_HID:
        KEY_BY_HID[_k.hid_usage] = _k
    if _k.vk and _k.vk not in KEY_BY_VK:
        KEY_BY_VK[_k.vk] = _k
    if _k.linux_code and _k.linux_code not in KEY_BY_LINUX:
        KEY_BY_LINUX[_k.linux_code] = _k

# Extended VK mappings where Windows distinguishes Left/Right or generic VKs -> KeyDef
EXTRA_VK_MAP: Dict[int, str] = {
    0x10: "lshift",   # VK_SHIFT
    0x11: "lctrl",    # VK_CONTROL
    0x12: "lalt",     # VK_MENU
    0x5C: "lwin",     # VK_RWIN -> highlight win key
    0x6C: "kp_enter", # VK_SEPARATOR
}

# Full HID usage -> canonical name / VK / Linux evdev map (for remapping & macros including F13..F24)
HID_USAGE_INFO: Dict[int, Tuple[str, int, int]] = {
    k.hid_usage: (k.label, k.vk, k.linux_code)
    for k in K668_KEYS
    if k.hid_usage
}
for _i in range(13, 25):
    _usage = 0x68 + (_i - 13)
    _vk = 0x7C + (_i - 13)
    _linux = 183 + (_i - 13)  # KEY_F13=183 .. KEY_F24=194
    HID_USAGE_INFO[_usage] = (f"F{_i}", _vk, _linux)

HID_USAGE_INFO[0x64] = ("Non-US \\", 0xE2, 86)

NAME_TO_HID_USAGE: Dict[str, int] = {}
for _u, (_lbl, _, _) in HID_USAGE_INFO.items():
    NAME_TO_HID_USAGE[_lbl.upper()] = _u
for _k in K668_KEYS:
    if _k.hid_usage:
        NAME_TO_HID_USAGE[_k.id.upper()] = _k.hid_usage
NAME_TO_HID_USAGE.update({
    "ESCAPE": 0x29, "ENTER": 0x28, "RETURN": 0x28, "SPACE": 0x2C, "SPACEBAR": 0x2C,
    "BACKSPACE": 0x2A, "BKSP": 0x2A, "TAB": 0x2B, "CAPSLOCK": 0x39, "CAPS": 0x39,
    "PRINTSCREEN": 0x46, "PRTSC": 0x46, "SCROLLLOCK": 0x47, "SCRLK": 0x47,
    "PAUSE": 0x48, "INSERT": 0x49, "INS": 0x49, "HOME": 0x4A, "PAGEUP": 0x4B, "PGUP": 0x4B,
    "DELETE": 0x4C, "DEL": 0x4C, "END": 0x4D, "PAGEDOWN": 0x4E, "PGDN": 0x4E,
    "RIGHT": 0x4F, "LEFT": 0x50, "DOWN": 0x51, "UP": 0x52, "NUMLOCK": 0x53,
    "GRAVE": 0x35, "TILDE": 0x35, "MINUS": 0x2D, "EQUAL": 0x2E, "EQUALS": 0x2E,
    "LBRACKET": 0x2F, "RBRACKET": 0x30, "BACKSLASH": 0x31, "SEMICOLON": 0x33,
    "APOSTROPHE": 0x34, "QUOTE": 0x34, "COMMA": 0x36, "PERIOD": 0x37, "DOT": 0x37,
    "SLASH": 0x38, "APPS": 0x65, "MENU": 0x65,
    "CTRL": 0xE0, "LCTRL": 0xE0, "SHIFT": 0xE1, "LSHIFT": 0xE1,
    "ALT": 0xE2, "LALT": 0xE2, "WIN": 0xE3, "LWIN": 0xE3, "SUPER": 0xE3, "META": 0xE3,
    "RCTRL": 0xE4, "RSHIFT": 0xE5, "RALT": 0xE6, "RWIN": 0xE7,
})

MOD_BITS: Dict[str, int] = {
    "LCTRL": 0x01, "CTRL": 0x01,
    "LSHIFT": 0x02, "SHIFT": 0x02,
    "LALT": 0x04, "ALT": 0x04,
    "LWIN": 0x08, "WIN": 0x08, "SUPER": 0x08, "META": 0x08,
    "RCTRL": 0x10,
    "RSHIFT": 0x20,
    "RALT": 0x40,
    "RWIN": 0x80,
}

MOD_LABELS: Tuple[Tuple[int, str], ...] = (
    (0x01, "Ctrl"),
    (0x02, "Shift"),
    (0x04, "Alt"),
    (0x08, "Win"),
    (0x10, "RCtrl"),
    (0x20, "RShift"),
    (0x40, "RAlt"),
    (0x80, "RWin"),
)

CONSUMER_ACTIONS: Dict[int, str] = {
    0x00CD: "Play/Pause",
    0x00B5: "Next Track",
    0x00B6: "Prev Track",
    0x00B7: "Stop",
    0x00E2: "Mute",
    0x00E9: "Vol +",
    0x00EA: "Vol -",
    0x0183: "Media Player",
    0x018A: "Mail",
    0x0192: "Calculator",
    0x0194: "Explorer",
    0x0196: "Browser Home",
    0x0221: "Search",
    0x0223: "Browser Home",
    0x0224: "Browser Back",
    0x0225: "Browser Forward",
    0x006F: "Display Bright +",
    0x0070: "Display Bright -",
}
CONSUMER_BY_NAME: Dict[str, int] = {v.upper(): k for k, v in CONSUMER_ACTIONS.items()}

MOUSE_ACTIONS: Dict[int, str] = {
    0xF0: "Mouse Left",
    0xF1: "Mouse Right",
    0xF2: "Mouse Middle",
    0xF3: "Mouse Back",
    0xF4: "Mouse Forward",
}
MOUSE_BY_NAME: Dict[str, int] = {v.upper(): k for k, v in MOUSE_ACTIONS.items()}

SPECIAL_KFUNC_LABELS: Dict[int, str] = {
    0x00000000: "Disabled",
    0x00000020: "Fn",
    0x0100000E: "Fn: Win Lock",
    0x0001000C: "Fn: Bright +",
    0x0002000C: "Fn: Bright -",
    0x0002000D: "Fn: Speed -",
    0x0001000D: "Fn: Speed +",
    0x0200000C: "Fn: Speed +",
    0x0100000C: "Fn: Speed -",
    0x0200000D: "Fn: Bright +",
    0x0100000D: "Fn: Bright -",
    0x0C00000E: "Fn: LED Control 1",
    0x0D00000E: "Fn: LED Control 2",
    0x0E00000E: "Fn: LED Control 3",
    0x0F00000E: "Fn: LED Control 4",
    0x1100000E: "Fn: LED Control 5",
    0x0200000E: "Fn: RGB Color",
    0x0400000E: "Fn: RGB Mode",
    0x0500000E: "Fn: Factory Reset",
    0x0700000E: "Fn: WASD/Arrows",
    0x0800000E: "Fn: RGB Toggle",
    0x1600000E: "Fn: Backlight Sync",
    0x1700000E: "Fn: RGB Preset 1",
    0x1900000E: "Fn: RGB Preset 2",
    0x2000000B: "Fn: Custom 1",
    0x2100000B: "Fn: Custom 2",
    0x2200000B: "Fn: Custom 3",
    0x2300000B: "Fn: Custom 4",
    0x2400000B: "Fn: Custom 5",
    0x0300000B: "Fn: Custom Rec",
    0x0003000B: "Fn: Custom Mode",
    0x03000012: "Fn: RGB Switch",
    0x00030012: "Fn: RGB Cycle",
}


@dataclass(frozen=True)
class KFunc:
    """Decoded firmware 32-bit KFunc binding."""

    kind: str         # disabled, fn, key, modifier, mouse, media, indirection, special, raw
    code: int
    usage: int = 0
    mods: int = 0
    slot: int = 0
    label: str = ""

    @classmethod
    def decode(cls, code: int) -> "KFunc":
        code = int(code) & 0xFFFFFFFF
        b0 = code & 0xFF
        b1 = (code >> 8) & 0xFF
        b2 = (code >> 16) & 0xFF
        b3 = (code >> 24) & 0xFF

        if code == 0:
            return cls("disabled", code, label="Disabled")
        if code == 0x20:
            return cls("fn", code, label="Fn")
        if code in SPECIAL_KFUNC_LABELS:
            return cls("special", code, label=SPECIAL_KFUNC_LABELS[code])
        if b0 == 2 and b1 == 0 and b2 == 0:
            return cls("indirection", code, slot=b3, label=f"FnSlot({b3})")
        if b0 == 6 and b1 == 0 and b2 == 0 and 0xE0 <= b3 <= 0xE7:
            info = HID_USAGE_INFO.get(b3)
            return cls("modifier", code, usage=b3, label=info[0] if info else f"Mod 0x{b3:02X}")
        if b0 == 7 and b1 == 0 and b2 == 0 and 0xF0 <= b3 <= 0xF4:
            return cls("mouse", code, usage=b3, label=MOUSE_ACTIONS[b3])
        if b0 == 4 and b1 == 0:
            hid_consumer = (b2 << 8) | b3
            return cls(
                "media",
                code,
                usage=hid_consumer,
                label=CONSUMER_ACTIONS.get(hid_consumer, f"Media 0x{hid_consumer:04X}"),
            )
        if b0 == 0 and b1 == 0 and b3 != 0:
            mod_parts = [name for bit, name in MOD_LABELS if b2 & bit]
            base_label = HID_USAGE_INFO.get(b3, (f"HID 0x{b3:02X}", 0, 0))[0]
            lbl = "+".join(mod_parts + [base_label]) if mod_parts else base_label
            return cls("key", code, usage=b3, mods=b2, label=lbl)
        return cls("raw", code, label=f"Raw 0x{code:08X}")

    @staticmethod
    def encode_key(usage: int, mods: int = 0) -> int:
        usage &= 0xFF
        mods &= 0xFF
        if mods == 0 and 0xE0 <= usage <= 0xE7:
            return (usage << 24) | 0x06
        return (usage << 24) | (mods << 16)

    @staticmethod
    def encode_mouse(button_or_code: int) -> int:
        code = button_or_code if button_or_code >= 0xF0 else 0xF0 + (button_or_code & 0x07)
        if not (0xF0 <= code <= 0xF4):
            raise ValueError(f"Unsupported firmware mouse code: 0x{code:02X}")
        return (code << 24) | 0x07

    @staticmethod
    def encode_media(consumer_usage: int) -> int:
        hi = (consumer_usage >> 8) & 0xFF
        lo = consumer_usage & 0xFF
        return (lo << 24) | (hi << 16) | 0x04

    @classmethod
    def parse(cls, spec: object) -> int:
        """
        Parse user binding spec into a firmware uint32 KFunc value.
        Accepts: int, '0x...' raw hex, 'Disabled', 'Fn', 'Ctrl+L', 'F13', 'Mouse Left',
        'Mute', 'Calculator', 'Vol +', etc.
        """
        if isinstance(spec, int):
            return spec & 0xFFFFFFFF
        s = str(spec).strip()
        if not s:
            raise ValueError("Empty key function specification")
        low = s.lower()
        if low.startswith("0x"):
            return int(low, 16) & 0xFFFFFFFF
        if low in ("disabled", "none", "off", "disable"):
            return 0
        if low == "fn":
            return 0x20
        for code, lbl in SPECIAL_KFUNC_LABELS.items():
            if lbl.lower() == low:
                return code
        up = s.upper()
        if up in MOUSE_BY_NAME:
            return cls.encode_mouse(MOUSE_BY_NAME[up])
        if up in CONSUMER_BY_NAME:
            return cls.encode_media(CONSUMER_BY_NAME[up])

        parts = [p.strip() for p in s.split("+") if p.strip()]
        if not parts:
            raise ValueError(f"Invalid key specification: {spec!r}")
        if len(parts) == 1:
            token = parts[0].upper()
            if token in NAME_TO_HID_USAGE:
                return cls.encode_key(NAME_TO_HID_USAGE[token], 0)
            raise ValueError(f"Unknown key name: {spec!r}")

        mods = 0
        for mod_tok in parts[:-1]:
            mu = mod_tok.upper()
            if mu not in MOD_BITS:
                raise ValueError(f"Unknown modifier {mod_tok!r} in {spec!r}")
            mods |= MOD_BITS[mu]
        main = parts[-1].upper()
        if main not in NAME_TO_HID_USAGE:
            raise ValueError(f"Unknown main key {parts[-1]!r} in {spec!r}")
        usage = NAME_TO_HID_USAGE[main]
        if 0xE0 <= usage <= 0xE7 and mods == 0:
            return cls.encode_key(usage, 0)
        return cls.encode_key(usage, mods)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def remap_catalog() -> Dict[str, List[Dict[str, object]]]:
    """Return selectable hardware key/action targets grouped for UI dropdowns."""
    standard = [
        {"label": k.label, "spec": k.id, "code": k.default_code, "hex": f"0x{KFunc.encode_key(k.hid_usage):08X}"}
        for k in K668_KEYS
        if k.hid_usage
    ]
    extended = [
        {"label": f"F{n}", "spec": f"F{n}", "code": KFunc.encode_key(0x68 + n - 13), "hex": f"0x{KFunc.encode_key(0x68 + n - 13):08X}"}
        for n in range(13, 25)
    ]
    media = [
        {"label": name, "spec": name, "code": KFunc.encode_media(usage), "hex": f"0x{KFunc.encode_media(usage):08X}"}
        for usage, name in CONSUMER_ACTIONS.items()
    ]
    mouse = [
        {"label": name, "spec": name, "code": KFunc.encode_mouse(code), "hex": f"0x{KFunc.encode_mouse(code):08X}"}
        for code, name in MOUSE_ACTIONS.items()
    ]
    special = [
        {"label": lbl, "spec": lbl, "code": code, "hex": f"0x{code:08X}"}
        for code, lbl in SPECIAL_KFUNC_LABELS.items()
    ]
    return {
        "standard": standard,
        "f13_f24": extended,
        "media": media,
        "mouse": mouse,
        "special": special,
    }


@dataclass
class GeneralConfig:
    """Decoded view of the 0xB6 general configuration block."""

    active_hw: int
    custom_flag: int
    custom_preset_byte: int
    mode_settings: Dict[int, Dict[str, int]]  # hw -> {color, speed, brightness, rainbow}
    raw_payload: bytes

    def active_mode(self) -> LedMode:
        return LED_MODES_BY_HW.get(self.active_hw, LED_MODES_BY_HW[1])

    def to_dict(self) -> Dict[str, object]:
        m = self.active_mode()
        active_s = self.mode_settings.get(m.hw, {"color": 0, "speed": 2, "brightness": 4, "rainbow": 1})
        return {
            "active_hw": self.active_hw,
            "active_name": m.name,
            "active_slug": m.slug,
            "custom_flag": self.custom_flag,
            "custom_preset_byte": self.custom_preset_byte,
            "active_settings": active_s,
            "modes": {str(hw): vals for hw, vals in self.mode_settings.items()},
        }


def build_cmd_report(cmd: int, addr: int = 0) -> bytes:
    """Build 6-byte COL05 feature command [0x05, cmd, addr, 0, 0, 0]."""
    return bytes((REPORT_CMD, cmd & 0xFF, addr & 0xFF, 0, 0, 0))


def build_data_write_report(cmd: int, addr: int, len_byte: int, payload: bytes) -> bytes:
    """Build 1032-byte COL06 write feature packet."""
    if len(payload) > DATA_PAYLOAD_LEN:
        raise ValueError(f"Payload too large: {len(payload)} > {DATA_PAYLOAD_LEN}")
    padded = payload + b"\x00" * (DATA_PAYLOAD_LEN - len(payload))
    header = bytes((REPORT_DATA, cmd & 0xFF, addr & 0xFF, 0, len_byte & 0xFF, 0, 0, 0))
    return header + padded


def extract_data_payload(raw_report: bytes) -> bytes:
    """Strip 8-byte COL06 header and return 1024-byte payload."""
    if len(raw_report) < DATA_HEADER_LEN:
        raise ValueError(f"Short COL06 report: {len(raw_report)} bytes")
    payload = raw_report[DATA_HEADER_LEN : DATA_HEADER_LEN + DATA_PAYLOAD_LEN]
    if len(payload) < DATA_PAYLOAD_LEN:
        payload = payload + b"\x00" * (DATA_PAYLOAD_LEN - len(payload))
    return payload


def decode_general_block(raw_report: bytes) -> GeneralConfig:
    """Decode a 1032-byte 0x83/0xB6 report (or 1024-byte payload) into GeneralConfig."""
    payload = raw_report if len(raw_report) == DATA_PAYLOAD_LEN else extract_data_payload(raw_report)
    if payload[GENERAL_MAGIC_OFFSET : GENERAL_MAGIC_OFFSET + 2] != GENERAL_MAGIC:
        raise ValueError(
            f"Unexpected general block magic at [6:8]: {payload[GENERAL_MAGIC_OFFSET:GENERAL_MAGIC_OFFSET + 2].hex()}"
        )
    custom_flag = payload[GENERAL_CUSTOM_FLAG_OFFSET]
    active_hw = payload[GENERAL_MODE_OFFSET]
    custom_preset = payload[GENERAL_CUSTOM_PRESET_OFFSET]
    settings: Dict[int, Dict[str, int]] = {}
    for m in LED_MODES:
        idx = GENERAL_PAIRS_OFFSET + 2 * m.pair_index
        a = payload[idx]
        b = payload[idx + 1]
        color_nibble = a & 0x0F
        rainbow = color_nibble == RANDOM_COLOR_VALUE
        color_slot = 0 if rainbow else min(color_nibble, COLORS_PER_MODE - 1)
        speed = min((b >> 4) & 0x0F, MAX_SPEED)
        brightness = min(b & 0x0F, MAX_BRIGHTNESS)
        settings[m.hw] = {
            "color": color_slot,
            "rainbow": int(rainbow),
            "speed": speed,
            "brightness": brightness,
        }
    return GeneralConfig(
        active_hw=active_hw,
        custom_flag=custom_flag,
        custom_preset_byte=custom_preset,
        mode_settings=settings,
        raw_payload=payload,
    )


def encode_general_block(
    existing_payload: bytes,
    hw_mode: int,
    *,
    color: Optional[int] = None,
    rainbow: Optional[bool] = None,
    speed: Optional[int] = None,
    brightness: Optional[int] = None,
    custom_preset_byte: Optional[int] = None,
) -> bytes:
    """
    Read-modify-write the 1024-byte 0xB6 payload, updating active mode and/or that mode's
    pair bytes while preserving all untouched bytes cleanly.
    """
    if len(existing_payload) != DATA_PAYLOAD_LEN:
        if len(existing_payload) == DATA_REPORT_LEN:
            existing_payload = extract_data_payload(existing_payload)
        else:
            raise ValueError(f"Expected 1024B general payload, got {len(existing_payload)}B")

    mode = LED_MODES_BY_HW.get(hw_mode)
    if mode is None:
        raise ValueError(f"Invalid hardware LED mode id: {hw_mode}")

    buf = bytearray(existing_payload)
    buf[GENERAL_CUSTOM_FLAG_OFFSET] = 1 if hw_mode == 21 else 0
    buf[GENERAL_MODE_OFFSET] = hw_mode & 0xFF
    if custom_preset_byte is not None:
        buf[GENERAL_CUSTOM_PRESET_OFFSET] = custom_preset_byte & 0xFF

    idx = GENERAL_PAIRS_OFFSET + 2 * mode.pair_index
    a = buf[idx]
    b = buf[idx + 1]

    cur_nibble = a & 0x0F
    cur_rainbow = cur_nibble == RANDOM_COLOR_VALUE
    cur_color = 0 if cur_rainbow else min(cur_nibble, COLORS_PER_MODE - 1)
    cur_speed = min((b >> 4) & 0x0F, MAX_SPEED)
    cur_bright = min(b & 0x0F, MAX_BRIGHTNESS)

    new_rainbow = cur_rainbow if rainbow is None else bool(rainbow)
    new_color = cur_color if color is None else max(0, min(COLORS_PER_MODE - 1, int(color)))
    new_speed = cur_speed if speed is None else max(0, min(MAX_SPEED, int(speed)))
    new_bright = cur_bright if brightness is None else max(0, min(MAX_BRIGHTNESS, int(brightness)))

    if mode.has_random and new_rainbow:
        c_val = RANDOM_COLOR_VALUE
    else:
        c_val = new_color

    buf[idx] = (a & 0xF0) | (c_val & 0x0F)
    buf[idx + 1] = ((new_speed & 0x0F) << 4) | (new_bright & 0x0F)
    return bytes(buf)


def decode_palette_block(raw_report: bytes) -> Dict[int, List[int]]:
    """
    Decode 0x88/0xB8 color palette table into {hw_mode: [7 RGB ints]}.
    Row mapping: offset = 21 * mode.hw (matches 1-based mode rows M01..M20 while leaving M00 intact).
    """
    payload = raw_report if len(raw_report) == DATA_PAYLOAD_LEN else extract_data_payload(raw_report)
    palettes: Dict[int, List[int]] = {}
    for m in LED_MODES:
        if m.hw in (0, 21):
            continue
        base = 21 * (m.pair_index + 1)
        row: List[int] = []
        for slot in range(COLORS_PER_MODE):
            off = base + slot * 3
            r, g, b = payload[off], payload[off + 1], payload[off + 2]
            row.append((r << 16) | (g << 8) | b)
        palettes[m.hw] = row
    return palettes


def encode_palette_block(
    existing_payload: bytes,
    palettes: Dict[int, Sequence[int]],
) -> bytes:
    """
    Read-modify-write 0xB8 color table preserving M00 and any trailing bytes.
    """
    if len(existing_payload) != DATA_PAYLOAD_LEN:
        existing_payload = extract_data_payload(existing_payload)
    buf = bytearray(existing_payload)
    for hw, colors in palettes.items():
        mode = LED_MODES_BY_HW.get(int(hw))
        if mode is None or mode.hw in (0, 21):
            continue
        base = 21 * (mode.pair_index + 1)
        for slot in range(min(COLORS_PER_MODE, len(colors))):
            rgb = int(colors[slot]) & 0xFFFFFF
            off = base + slot * 3
            buf[off] = (rgb >> 16) & 0xFF
            buf[off + 1] = (rgb >> 8) & 0xFF
            buf[off + 2] = rgb & 0xFF
    return bytes(buf)


def decode_keymap_block(raw_report: bytes) -> List[int]:
    """Decode 0x84/0xD4 1024-byte key matrix into 256 LE uint32 values."""
    payload = raw_report if len(raw_report) == DATA_PAYLOAD_LEN else extract_data_payload(raw_report)
    return [
        int.from_bytes(payload[i * 4 : i * 4 + 4], "little")
        for i in range(MATRIX_ENTRIES)
    ]


def encode_keymap_block(matrix: Sequence[int]) -> bytes:
    """Encode 256 uint32 entries back into 1024-byte LE payload."""
    if len(matrix) != MATRIX_ENTRIES:
        raise ValueError(f"Expected {MATRIX_ENTRIES} matrix entries, got {len(matrix)}")
    out = bytearray(DATA_PAYLOAD_LEN)
    for i, val in enumerate(matrix):
        out[i * 4 : i * 4 + 4] = (int(val) & 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(out)


def extract_indirection_slot(raw: int) -> Optional[int]:
    """Extract Type-2 indirection slot index (0..47) or None if direct entry."""
    b0 = raw & 0xFF
    b1 = (raw >> 8) & 0xFF
    b2 = (raw >> 16) & 0xFF
    slot = (raw >> 24) & 0xFF
    if b0 == 2 and b1 == 0 and b2 == 0 and slot < INDIRECTION_SLOT_COUNT:
        return slot
    return None


def used_indirection_slots(matrix: Sequence[int]) -> Dict[int, int]:
    """Return {slot_index: physical_matrix_idx} for every active Type-2 slot in 0..125."""
    used: Dict[int, int] = {}
    for mtx_idx in range(MATRIX_SLOTS):
        slot = extract_indirection_slot(matrix[mtx_idx])
        if slot is not None and slot not in used:
            used[slot] = mtx_idx
    return used


def free_indirection_slots(matrix: Sequence[int]) -> List[int]:
    """Return all unused hardware Fn-layer indirection slots (0..47)."""
    used = used_indirection_slots(matrix)
    return [slot for slot in range(INDIRECTION_SLOT_COUNT) if slot not in used]


def fn_slot_summary(matrix: Sequence[int]) -> Dict[str, Any]:
    """Summarize firmware 48-slot Fn layer capacity."""
    used = used_indirection_slots(matrix)
    free = [slot for slot in range(INDIRECTION_SLOT_COUNT) if slot not in used]
    return {
        "total": INDIRECTION_SLOT_COUNT,
        "used": len(used),
        "free": len(free),
        "free_slots": free,
    }


def allocate_indirection_slot(matrix: List[int], matrix_idx: int) -> int:
    """
    Ensure `matrix_idx` has a Type-2 indirection slot so it supports both Normal and Fn actions.
    Uses one of the 48 firmware slots in u32[132..179] (Normal) and u32[180..227] (Fn).
    """
    if not (0 <= matrix_idx < MATRIX_SLOTS):
        raise ValueError(f"Invalid matrix index {matrix_idx}")
    existing = extract_indirection_slot(matrix[matrix_idx])
    if existing is not None:
        if matrix[NORMAL_LAYER_BASE + existing] == 0x20:
            raise ValueError("Cannot assign an Fn-layer action onto the Fn key itself.")
        return existing

    cur_normal = matrix[matrix_idx]
    if cur_normal == 0x20:
        raise ValueError("Cannot assign an Fn-layer action onto the Fn key itself.")

    free = free_indirection_slots(matrix)
    if not free:
        raise ValueError(
            f"All {INDIRECTION_SLOT_COUNT} hardware Fn-layer slots are already in use. "
            "Clear an unused Fn key first, or use a Software Macro modifier trigger."
        )
    slot = free[0]
    matrix[NORMAL_LAYER_BASE + slot] = cur_normal
    matrix[FN_LAYER_BASE + slot] = 0
    matrix[matrix_idx] = (slot << 24) | 0x02
    return slot


def release_indirection_slot(matrix: List[int], matrix_idx: int) -> bool:
    """
    Remove Fn-layer indirection from `matrix_idx`, restoring its Normal binding directly
    to `matrix[matrix_idx]` and returning the slot cleanly to the free pool.
    """
    if not (0 <= matrix_idx < MATRIX_SLOTS):
        raise ValueError(f"Invalid matrix index {matrix_idx}")
    slot = extract_indirection_slot(matrix[matrix_idx])
    if slot is None:
        return False
    matrix[matrix_idx] = matrix[NORMAL_LAYER_BASE + slot]
    matrix[FN_LAYER_BASE + slot] = 0
    return True


def read_key_binding(matrix: Sequence[int], matrix_idx: int, layer: str = "normal") -> Tuple[int, Optional[int]]:
    """
    Resolve binding for physical key `matrix_idx` on `layer` ('normal' or 'fn').
    Returns (code_u32, indirection_slot_or_None).
    """
    raw = matrix[matrix_idx]
    slot = extract_indirection_slot(raw)

    if layer == "fn":
        if slot is None:
            return 0, None
        return matrix[FN_LAYER_BASE + slot], slot

    if slot is not None:
        return matrix[NORMAL_LAYER_BASE + slot], slot
    return raw, None


def write_key_binding(
    matrix: List[int],
    matrix_idx: int,
    new_code: int,
    layer: str = "normal",
    *,
    auto_allocate_fn: bool = True,
) -> None:
    """
    Update `matrix` in place for `matrix_idx` on `layer` ('normal' or 'fn').
    - Keys using Type-2 indirection preserve their indirection slot and edit u32[132+slot]
      for Normal layer (unless reassigned to Fn `0x20`), or u32[180+slot] for Fn layer.
    - When `layer == 'fn'` and `auto_allocate_fn` is True, automatically allocates one of
      the 48 firmware Type-2 indirection slots if the key does not have one yet.
    """
    if not (0 <= matrix_idx < MATRIX_SLOTS):
        raise ValueError(f"Invalid matrix index {matrix_idx}")
    new_code = int(new_code) & 0xFFFFFFFF
    slot = extract_indirection_slot(matrix[matrix_idx])

    if layer == "fn":
        if slot is None:
            if new_code == 0:
                return
            if not auto_allocate_fn:
                raise ValueError(
                    f"Key matrix {matrix_idx} has no Fn indirection slot and auto allocation is off."
                )
            slot = allocate_indirection_slot(matrix, matrix_idx)
        elif matrix[NORMAL_LAYER_BASE + slot] == 0x20:
            raise ValueError("Cannot assign an Fn-layer action onto the Fn key itself.")
        matrix[FN_LAYER_BASE + slot] = new_code
        return

    if new_code == 0x20 and slot is not None:
        matrix[FN_LAYER_BASE + slot] = 0
        matrix[matrix_idx] = 0x20
        return

    if slot is not None:
        matrix[NORMAL_LAYER_BASE + slot] = new_code
    else:
        matrix[matrix_idx] = new_code


def decode_custom_led_preset(raw_report: bytes, slot_in_block: int) -> Dict[int, int]:
    """
    Decode one saved per-key flash preset (slot_in_block 0 or 1 inside 0xBC or 0xC0).
    Returns {matrix_idx: 0xRRGGBB} for all 126 slots using row-major led_idx mapping.
    """
    if slot_in_block not in (0, 1):
        raise ValueError("slot_in_block must be 0 or 1")
    payload = raw_report if len(raw_report) == DATA_PAYLOAD_LEN else extract_data_payload(raw_report)
    base = slot_in_block * CUSTOM_PRESET_STRIDE
    colors: Dict[int, int] = {}
    for k in K668_KEYS:
        b = payload[base + k.led_idx]
        g = payload[base + MATRIX_SLOTS + k.led_idx]
        r = payload[base + (2 * MATRIX_SLOTS) + k.led_idx]
        colors[k.matrix_idx] = (r << 16) | (g << 8) | b
    return colors


def encode_custom_led_block(
    existing_payload: bytes,
    slot_in_block: int,
    colors_by_matrix: Dict[int, int],
) -> bytes:
    """
    Read-modify-write one half (0 or 1) of 0xBC (CM1/CM2) or 0xC0 (CM3/CM4),
    converting column-major matrix_idx -> planar [B*126][G*126][R*126] in row-major
    order and strictly preserving bytes 756..1024 (firmware footer/metadata).
    """
    if slot_in_block not in (0, 1):
        raise ValueError("slot_in_block must be 0 or 1")
    if len(existing_payload) != DATA_PAYLOAD_LEN:
        existing_payload = extract_data_payload(existing_payload)

    buf = bytearray(existing_payload)
    base = slot_in_block * CUSTOM_PRESET_STRIDE
    # Clear the 378 bytes of the targeted preset cleanly before painting keys
    for i in range(CUSTOM_PRESET_STRIDE):
        buf[base + i] = 0

    for matrix_idx, rgb in colors_by_matrix.items():
        if not (0 <= matrix_idx < MATRIX_SLOTS):
            continue
        col = matrix_idx // MATRIX_ROWS
        row = matrix_idx % MATRIX_ROWS
        led_idx = row * MATRIX_COLS + col
        rgb = int(rgb) & 0xFFFFFF
        r = (rgb >> 16) & 0xFF
        g = (rgb >> 8) & 0xFF
        b = rgb & 0xFF
        buf[base + led_idx] = b
        buf[base + MATRIX_SLOTS + led_idx] = g
        buf[base + (2 * MATRIX_SLOTS) + led_idx] = r

    return bytes(buf)


def build_direct_frame(colors_by_matrix: Sequence[int] | Dict[int, int], master_brightness: float = 1.0) -> bytes:
    """
    Build the 382-byte live per-key direct frame for Report 0x08 (COL08).
    Format: [0x08, 0x0A, 0x7A, 0x01] + 126 * (R, G, B) in column-major order.
    """
    scale = max(0.0, min(1.0, float(master_brightness)))
    pkt = bytearray(DIRECT_REPORT_LEN)
    pkt[0:4] = DIRECT_HEADER

    if isinstance(colors_by_matrix, dict):
        items: Iterable[Tuple[int, int]] = colors_by_matrix.items()
    else:
        items = enumerate(colors_by_matrix)

    for idx, rgb in items:
        if 0 <= idx < MATRIX_SLOTS:
            rgb = int(rgb) & 0xFFFFFF
            r = int(((rgb >> 16) & 0xFF) * scale)
            g = int(((rgb >> 8) & 0xFF) * scale)
            b = int((rgb & 0xFF) * scale)
            off = 4 + idx * 3
            pkt[off] = r & 0xFF
            pkt[off + 1] = g & 0xFF
            pkt[off + 2] = b & 0xFF
    return bytes(pkt)


def decode_direct_frame(packet: bytes) -> Dict[int, int]:
    """Decode a 382-byte Report 0x08 frame into {matrix_idx: 0xRRGGBB}."""
    if len(packet) != DIRECT_REPORT_LEN:
        raise ValueError(f"Expected {DIRECT_REPORT_LEN}B direct packet, got {len(packet)}")
    out: Dict[int, int] = {}
    for k in K668_KEYS:
        off = 4 + k.matrix_idx * 3
        r, g, b = packet[off], packet[off + 1], packet[off + 2]
        out[k.matrix_idx] = (r << 16) | (g << 8) | b
    return out


class FrameCoalescer:
    """
    Single-slot latest-frame coalescer preventing HID queue buildup & keystroke stutter.

    From fizz-rgb ERR-20260521-1322 findings: pushing unconditional synchronous HID feature
    frames causes keyboard USB stalls. Coalescer skips duplicate frames and ensures at most
    one frame awaits transmission, overwriting stale queued frames cleanly.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Optional[bytes] = None
        self._last_sent: Optional[bytes] = None
        self._in_flight = False
        self.frames_submitted = 0
        self.frames_sent = 0
        self.frames_coalesced = 0
        self.frames_deduped = 0

    def enqueue_and_drain(self, frame: bytes, sender) -> bool:
        """
        Submit a 382-byte frame and send synchronously unless another thread is currently in
        `HidD_SetFeature`, in which case this frame becomes the next coalesced pending frame.
        Returns True if an actual USB write was performed.
        """
        with self._lock:
            self.frames_submitted += 1
            if not self._in_flight and self._pending is None and frame == self._last_sent:
                self.frames_deduped += 1
                return False
            if self._pending is not None:
                self.frames_coalesced += 1
            self._pending = frame
            if self._in_flight:
                return False
            self._in_flight = True

        wrote = False
        try:
            while True:
                with self._lock:
                    next_frame = self._pending
                    self._pending = None
                    if next_frame is None:
                        self._in_flight = False
                        break
                    if next_frame == self._last_sent:
                        self.frames_deduped += 1
                        continue
                sender(next_frame)
                wrote = True
                with self._lock:
                    self._last_sent = next_frame
                    self.frames_sent += 1
        except Exception:
            with self._lock:
                self._in_flight = False
            raise
        return wrote

    def reset(self) -> None:
        with self._lock:
            self._pending = None
            self._last_sent = None
            self._in_flight = False
