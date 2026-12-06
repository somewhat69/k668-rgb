#!/usr/bin/env python3
"""
Unified single-binary entrypoint for Redragon K668 Driver (PyQt6 Studio + CLI).

- No subcommand (double-click or `--minimized`): launches PyQt6 Desktop Studio.
- CLI subcommand (`status`, `info`, `rgb`, `remap`, `layer2`, `autostart`, ...): runs CLI.
"""

from __future__ import annotations

import sys

from k668.cli import unified_main
import k668.qt_gui  # noqa: F401 - ensure PyInstaller includes PyQt6 UI module


def main(argv=None) -> int:
    return unified_main(argv)


if __name__ == "__main__":
    sys.exit(main())
