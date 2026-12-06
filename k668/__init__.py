"""
Redragon K668 Trundle Open-Source Cross-Platform Driver Suite.

Supports full hardware RGB lighting modes, 7-color palettes, saved per-key custom flash
profiles (CM1-CM4), real-time 108-key direct RGB streaming, hardware key/Fn-layer
remapping, software macro engine, and foreground-app/modifier shortcut highlighting.
"""

__version__ = "1.0.0"

from .protocol import (
    VID,
    PID,
    USAGE_PAGE,
    USAGE,
    REPORT_CMD,
    REPORT_DATA,
    REPORT_DIRECT,
    CMD_REPORT_LEN,
    DATA_REPORT_LEN,
    DIRECT_REPORT_LEN,
    LED_MODES,
    LED_MODES_BY_HW,
    DEFAULT_PALETTE,
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_MATRIX,
    KEY_BY_LED,
    KEY_BY_VK,
    KEY_BY_HID,
    KEY_BY_LINUX,
    FrameCoalescer,
    GeneralConfig,
    KeyDef,
    KFunc,
    LedMode,
)

__all__ = [
    "__version__",
    "VID",
    "PID",
    "USAGE_PAGE",
    "USAGE",
    "REPORT_CMD",
    "REPORT_DATA",
    "REPORT_DIRECT",
    "CMD_REPORT_LEN",
    "DATA_REPORT_LEN",
    "DIRECT_REPORT_LEN",
    "LED_MODES",
    "LED_MODES_BY_HW",
    "DEFAULT_PALETTE",
    "K668_KEYS",
    "KEY_BY_ID",
    "KEY_BY_MATRIX",
    "KEY_BY_LED",
    "KEY_BY_VK",
    "KEY_BY_HID",
    "KEY_BY_LINUX",
    "FrameCoalescer",
    "GeneralConfig",
    "KeyDef",
    "KFunc",
    "LedMode",
]
