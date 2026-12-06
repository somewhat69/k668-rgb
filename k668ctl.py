#!/usr/bin/env python3
"""CLI entrypoint shim delegating to k668.cli."""

from __future__ import annotations

import sys

from k668.cli import build_parser, main, open_app_window

__all__ = ["build_parser", "main", "open_app_window"]

if __name__ == "__main__":
    sys.exit(main())
